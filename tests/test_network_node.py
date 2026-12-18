"""Unit tests for the FastAPI node API, peer registry, and broadcast helpers."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.pow import is_valid_pow, mine_block, target_from_difficulty
from src.core.transaction import BLOCK_SUBSIDY, Transaction
from src.crypto.wallet import Wallet
from src.network.node import Node, create_app
from src.network.sync import normalize_peer_url

ALICE = Wallet.from_private_key(f"{1:064x}")
BOB = Wallet.from_private_key(f"{2:064x}")
MINER = Wallet.from_private_key(f"{4:064x}")


def _mine(client: TestClient, miner_address: str, timestamp: int) -> dict:
    response = client.post(
        "/mine",
        json={"miner_address": miner_address, "timestamp": timestamp},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://localhost:8002", "http://localhost:8002"),
        ("http://localhost:8002/", "http://localhost:8002"),
        ("https://node.example:8443/base/", "https://node.example:8443/base"),
        ("  http://127.0.0.1:9000  ", "http://127.0.0.1:9000"),
    ],
)
def test_normalize_peer_url_accepts_valid_http_urls(raw: str, expected: str) -> None:
    assert normalize_peer_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "localhost:8002",
        "ftp://localhost:8002",
        "http://",
        "http://localhost:notaport",
        "http://localhost:8002/?x=1",
        "http://localhost:8002/#frag",
        "http://user:pass@localhost:8002",
        "http://localhost:8002/has space",
        None,
        123,
    ],
)
def test_normalize_peer_url_rejects_malformed_urls(raw: object) -> None:
    with pytest.raises(ValueError):
        normalize_peer_url(raw)


def test_status_chain_and_mempool_report_genesis_state() -> None:
    node = Node()
    genesis = node.blockchain.tip
    with TestClient(create_app(node)) as client:
        status = client.get("/status")
        assert status.status_code == 200
        assert status.json() == {
            "height": 0,
            "difficulty": 4,
            "next_difficulty": 4,
            "mempool_size": 0,
            "peers": [],
            "tip_hash": genesis.hash,
            "cumulative_work": 16,
        }

        chain = client.get("/chain").json()
        assert list(chain) == ["chain"]
        assert len(chain["chain"]) == 1
        assert chain["chain"][0]["hash"] == genesis.hash
        assert chain["chain"][0]["transactions"] == []

        mempool = client.get("/mempool").json()
        assert mempool == {"transactions": [], "size": 0}


def test_mine_funds_wallet_and_signed_transaction_flow() -> None:
    node = Node()
    with TestClient(create_app(node)) as client:
        first = _mine(client, ALICE.address, 100)
        assert first["status"] == "mined"
        assert first["height"] == 1
        assert first["block"]["index"] == 1
        assert first["block"]["transactions"][0]["recipient"] == ALICE.address
        assert first["block"]["transactions"][0]["amount"] == BLOCK_SUBSIDY

        balance = client.get(f"/balance/{ALICE.address}").json()
        assert balance == {"address": ALICE.address, "balance": 50, "nonce": 0}

        tx = Transaction.create(
            ALICE,
            BOB.address,
            amount=10,
            fee=2,
            nonce=0,
            timestamp=101,
        )
        submitted = client.post("/transactions", json=tx.to_dict())
        assert submitted.status_code == 200, submitted.text
        assert submitted.json() == {"status": "accepted", "txid": tx.txid}

        mempool = client.get("/mempool").json()
        assert mempool["size"] == 1
        assert mempool["transactions"][0]["signature"] == tx.signature
        assert client.get("/status").json()["mempool_size"] == 1

        second = _mine(client, MINER.address, 102)
        assert second["height"] == 2
        block = second["block"]
        assert len(block["transactions"]) == 2
        assert block["transactions"][0]["amount"] == BLOCK_SUBSIDY + 2
        assert block["transactions"][0]["recipient"] == MINER.address
        assert block["transactions"][1]["sender"] == ALICE.address
        assert block["transactions"][1]["signature"] == tx.signature

        assert client.get("/mempool").json() == {"transactions": [], "size": 0}
        assert client.get(f"/balance/{ALICE.address}").json() == {
            "address": ALICE.address,
            "balance": 38,
            "nonce": 1,
        }
        assert client.get(f"/balance/{BOB.address}").json()["balance"] == 10
        assert client.get(f"/balance/{MINER.address}").json()["balance"] == 52
        assert len(client.get("/chain").json()["chain"]) == 3
        assert node.blockchain.is_chain_valid()


def test_transaction_endpoint_rejects_invalid_transactions() -> None:
    node = Node()
    with TestClient(create_app(node)) as client:
        _mine(client, ALICE.address, 100)
        tx = Transaction.create(
            ALICE,
            BOB.address,
            amount=10,
            fee=2,
            nonce=0,
            timestamp=101,
        )

        tampered = Transaction.from_dict(tx.to_dict())
        tampered.amount += 1
        rejected_sig = client.post("/transactions", json=tampered.to_dict())
        assert rejected_sig.status_code == 400
        assert "signature" in rejected_sig.json()["detail"].lower()

        too_large = Transaction.create(
            ALICE,
            BOB.address,
            amount=100,
            fee=0,
            nonce=0,
            timestamp=102,
        )
        rejected_funds = client.post("/transactions", json=too_large.to_dict())
        assert rejected_funds.status_code == 400
        assert "insufficient balance" in rejected_funds.json()["detail"].lower()

        coinbase = Transaction.coinbase(ALICE.address, BLOCK_SUBSIDY, timestamp=103)
        rejected_coinbase = client.post("/transactions", json=coinbase.to_dict())
        assert rejected_coinbase.status_code == 400
        assert "mempool" in rejected_coinbase.json()["detail"].lower()

        bad_schema = tx.to_dict()
        bad_schema["amount"] = "10"  # strict schema refuses numeric strings
        assert client.post("/transactions", json=bad_schema).status_code == 422

        assert client.get("/mempool").json()["size"] == 0


def test_balance_endpoint_rejects_invalid_address() -> None:
    with TestClient(create_app(Node())) as client:
        response = client.get("/balance/not-an-address")
        assert response.status_code == 400
        assert "address" in response.json()["detail"].lower()


def test_peer_registration_is_normalized_idempotent_and_validated() -> None:
    node = Node()
    with TestClient(create_app(node)) as client:
        first = client.post(
            "/peers/register", json={"url": "http://127.0.0.1:9001/"}
        )
        assert first.status_code == 200
        assert first.json() == {
            "peers": ["http://127.0.0.1:9001"],
            "added": True,
        }

        duplicate = client.post(
            "/peers/register", json={"url": "http://127.0.0.1:9001"}
        )
        assert duplicate.status_code == 200
        assert duplicate.json() == {
            "peers": ["http://127.0.0.1:9001"],
            "added": False,
        }

        bad = client.post("/peers/register", json={"url": "not-a-url"})
        assert bad.status_code == 400
        assert client.get("/status").json()["peers"] == ["http://127.0.0.1:9001"]


def test_transaction_and_block_broadcasts_use_injected_http_client() -> None:
    recorded: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(
            (
                request.method,
                str(request.url),
                json.loads(request.content),
            )
        )
        return httpx.Response(200, json={"status": "accepted"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as peer_client:
        node = Node(
            peers=["http://peer-a.test/", "http://peer-b.test"],
            http_client=peer_client,
        )
        with TestClient(create_app(node)) as client:
            first = _mine(client, ALICE.address, 100)
            assert [method for method, _, _ in recorded] == ["POST", "POST"]
            assert [url for _, url, _ in recorded] == [
                "http://peer-a.test/blocks",
                "http://peer-b.test/blocks",
            ]
            assert all(
                payload["hash"] == first["block"]["hash"]
                for _, _, payload in recorded
            )
            recorded.clear()

            tx = Transaction.create(
                ALICE,
                BOB.address,
                amount=10,
                fee=1,
                nonce=0,
                timestamp=101,
            )
            assert client.post("/transactions", json=tx.to_dict()).status_code == 200
            assert [url for _, url, _ in recorded] == [
                "http://peer-a.test/transactions",
                "http://peer-b.test/transactions",
            ]
            assert all(
                payload["signature"] == tx.signature
                for _, _, payload in recorded
            )
            recorded.clear()

            second = _mine(client, MINER.address, 102)
            assert [url for _, url, _ in recorded] == [
                "http://peer-a.test/blocks",
                "http://peer-b.test/blocks",
            ]
            assert all(
                payload["hash"] == second["block"]["hash"]
                for _, _, payload in recorded
            )


def test_offline_peer_does_not_break_local_operations_or_consensus() -> None:
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("peer offline", request=request)

    with httpx.Client(transport=httpx.MockTransport(offline_handler)) as peer_client:
        node = Node(
            peers=["http://offline-peer.test"],
            http_timeout=0.05,
            http_client=peer_client,
        )
        with TestClient(create_app(node)) as client:
            mined = _mine(client, ALICE.address, 100)
            assert mined["height"] == 1

            tx = Transaction.create(
                ALICE,
                BOB.address,
                amount=10,
                fee=1,
                nonce=0,
                timestamp=101,
            )
            accepted = client.post("/transactions", json=tx.to_dict())
            assert accepted.status_code == 200
            assert client.get("/status").json()["mempool_size"] == 1

            resolved = client.post("/consensus/resolve")
            assert resolved.status_code == 200
            assert resolved.json() == {
                "replaced": False,
                "height": 1,
                "cumulative_work": 32,
                "best_peer": None,
                "peers_checked": 1,
            }


def test_invalid_blocks_are_rejected_without_changing_chain() -> None:
    node = Node()
    with TestClient(create_app(node)) as client:
        mined = _mine(client, ALICE.address, 100)
        tip = node.blockchain.tip
        assert tip.index == 1
        expected_height = 1

        # Valid PoW, but the coinbase claims more than subsidy + fees.
        inflated_coinbase = Transaction.coinbase(
            recipient=MINER.address,
            amount=BLOCK_SUBSIDY + 1,
            timestamp=101,
        )
        inflated = Block(
            index=tip.index + 1,
            previous_hash=tip.hash,
            timestamp=101,
            transactions=[inflated_coinbase],
            difficulty=node.blockchain.next_difficulty,
        )
        mine_block(inflated, target_from_difficulty(inflated.difficulty))
        rejected_reward = client.post("/blocks", json=inflated.to_dict())
        assert rejected_reward.status_code == 400
        assert "coinbase reward" in rejected_reward.json()["detail"].lower()
        assert node.blockchain.height == expected_height

        # Valid-looking block, but the transaction was changed after mining,
        # so its Merkle root no longer matches the stored header commitment.
        good_coinbase = Transaction.coinbase(
            recipient=MINER.address,
            amount=BLOCK_SUBSIDY,
            timestamp=102,
        )
        valid_candidate = Block(
            index=tip.index + 1,
            previous_hash=tip.hash,
            timestamp=102,
            transactions=[good_coinbase],
            difficulty=node.blockchain.next_difficulty,
        )
        mine_block(valid_candidate, target_from_difficulty(valid_candidate.difficulty))
        tampered = valid_candidate.to_dict()
        tampered["transactions"][0]["amount"] = BLOCK_SUBSIDY + 10
        rejected_merkle = client.post("/blocks", json=tampered)
        assert rejected_merkle.status_code == 400
        assert "merkle_root" in rejected_merkle.json()["detail"].lower()
        assert node.blockchain.height == expected_height

        # Correct header and Merkle root, but the hash does not meet the target.
        bad_pow = Block(
            index=tip.index + 1,
            previous_hash=tip.hash,
            timestamp=103,
            transactions=[
                Transaction.coinbase(
                    recipient=MINER.address,
                    amount=BLOCK_SUBSIDY,
                    timestamp=103,
                )
            ],
            difficulty=node.blockchain.next_difficulty,
        )
        while is_valid_pow(bad_pow):
            bad_pow.nonce += 1
            bad_pow.hash = bad_pow.compute_hash()
        rejected_pow = client.post("/blocks", json=bad_pow.to_dict())
        assert rejected_pow.status_code == 400
        assert "proof-of-work" in rejected_pow.json()["detail"].lower()

        assert node.blockchain.height == expected_height
        assert client.get("/chain").json()["chain"][-1]["hash"] == mined["block"]["hash"]


def test_consensus_keeps_genesis_chain_when_no_peers_are_registered() -> None:
    node = Node()
    with TestClient(create_app(node)) as client:
        response = client.post("/consensus/resolve")
        assert response.status_code == 200
        assert response.json() == {
            "replaced": False,
            "height": 0,
            "cumulative_work": 16,
            "best_peer": None,
            "peers_checked": 0,
        }


def test_node_can_be_constructed_with_preloaded_chain_and_peers() -> None:
    chain = Blockchain()
    node = Node(blockchain=chain, peers=["http://peer-a.test/"])
    assert node.blockchain is chain
    assert node.peers == ["http://peer-a.test"]
    assert node.http_timeout > 0

    with pytest.raises(ValueError):
        Node(http_timeout=0)


def test_create_app_seeds_peers_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "PYCHAIN_PEERS",
        "http://node2:8002, http://node3:8003/",
    )
    app = create_app()
    assert app.state.node.peers == ["http://node2:8002", "http://node3:8003"]
