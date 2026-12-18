"""Tests for cumulative-work fork choice and live multi-node P2P consensus."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Iterator

import httpx
import uvicorn
from fastapi.testclient import TestClient

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.pow import mine_block, target_from_difficulty
from src.core.transaction import BLOCK_SUBSIDY, Transaction
from src.crypto.wallet import Wallet
from src.network import sync
from src.network.node import Node, create_app

MINER = Wallet.from_private_key(f"{4:064x}")


def _build_chain(timestamps: list[int]) -> Blockchain:
    """Mine a valid chain of coinbase-only blocks with the given timestamps."""
    chain = Blockchain()
    for timestamp in timestamps:
        coinbase = Transaction.coinbase(
            recipient=MINER.address,
            amount=BLOCK_SUBSIDY,
            timestamp=timestamp,
        )
        block = Block(
            index=chain.tip.index + 1,
            previous_hash=chain.tip.hash,
            timestamp=timestamp,
            transactions=[coinbase],
            difficulty=chain.next_difficulty,
        )
        mine_block(block, target_from_difficulty(block.difficulty))
        chain.add_block(block)
    return chain


def _low_work_long_chain() -> Blockchain:
    """Height 20 but slow timestamps drop difficulty from 4 to 1 at block 10.

    Work: genesis + blocks 1..9 at difficulty 4 (10 * 16 = 160), then
    blocks 10..20 at difficulty 1 (11 * 2 = 22) => 182 total.
    """
    return _build_chain([200 * index for index in range(1, 21)])


def _high_work_short_chain() -> Blockchain:
    """Height 10, with fast timestamps raising difficulty to 7 at block 10.

    Work: genesis + blocks 1..9 at difficulty 4 (10 * 16 = 160), then block
    10 at difficulty 7 (128) => 288 total, despite being half as tall.
    """
    return _build_chain(list(range(1, 11)))


@contextlib.contextmanager
def _live_node(node: Node) -> Iterator[str]:
    """Run ``node`` on a temporary localhost port for real HTTP integration."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    url = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(
        create_app(node),
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run,
        daemon=True,
        name=f"pychain-node-{port}",
    )
    thread.start()

    deadline = time.monotonic() + 5.0
    ready = False
    while time.monotonic() < deadline:
        if not thread.is_alive():
            raise RuntimeError(f"Node server on {url} exited during startup")
        try:
            with httpx.Client(timeout=0.25, trust_env=False) as probe:
                response = probe.get(f"{url}/status")
            if response.status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.02)

    if not ready:
        server.should_exit = True
        thread.join(timeout=5)
        raise TimeoutError(f"Node server on {url} did not become ready")

    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@contextlib.contextmanager
def _live_cluster(nodes: list[Node]) -> Iterator[list[str]]:
    with contextlib.ExitStack() as stack:
        urls = [stack.enter_context(_live_node(node)) for node in nodes]
        yield urls


def test_cumulative_work_prefers_shorter_high_difficulty_chain() -> None:
    low_work_long = _low_work_long_chain()
    high_work_short = _high_work_short_chain()

    assert low_work_long.height == 20
    assert low_work_long.chain[10].difficulty == 1
    assert low_work_long.cumulative_work == 182

    assert high_work_short.height == 10
    assert high_work_short.chain[10].difficulty == 7
    assert high_work_short.cumulative_work == 288
    assert high_work_short.cumulative_work > low_work_long.cumulative_work

    assert sync.select_best_chain(low_work_long, [("high", high_work_short)]) == (
        "high",
        high_work_short,
    )
    assert sync.select_best_chain(high_work_short, [("low", low_work_long)]) is None

    # Equal-work chains must not cause a needless reorg.
    equal_work = _build_chain(list(range(1, 11)))
    assert equal_work.tip.hash == high_work_short.tip.hash
    assert sync.select_best_chain(high_work_short, [("equal", equal_work)]) is None


def test_consensus_endpoint_adopts_valid_heavier_peer_chain() -> None:
    local_chain = _low_work_long_chain()
    peer_chain = _high_work_short_chain()
    local_tx = Transaction.create(
        MINER,
        Wallet.from_private_key(f"{2:064x}").address,
        amount=5,
        fee=1,
        nonce=0,
        timestamp=50,
    )
    node = Node(local_chain)
    node.submit_transaction(local_tx)  # still valid after reorg, must survive it

    peer_payload = {"chain": [block.to_dict() for block in peer_chain.chain]}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "http://heavy-peer.test/chain"
        return httpx.Response(200, json=peer_payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as peer_client:
        node.http_client = peer_client
        node.add_peer("http://heavy-peer.test")
        with TestClient(create_app(node)) as client:
            response = client.post("/consensus/resolve")
            assert response.status_code == 200
            assert response.json() == {
                "replaced": True,
                "height": 10,
                "cumulative_work": 288,
                "best_peer": "http://heavy-peer.test",
                "peers_checked": 1,
            }

            status = client.get("/status").json()
            assert status["height"] == 10
            assert status["tip_hash"] == peer_chain.tip.hash
            assert status["cumulative_work"] == 288
            assert client.get("/chain").json()["chain"] == peer_payload["chain"]
            assert [tx["signature"] for tx in client.get("/mempool").json()["transactions"]] == [
                local_tx.signature
            ]


def test_consensus_endpoint_keeps_local_chain_against_lighter_peer() -> None:
    local_chain = _high_work_short_chain()
    peer_chain = _low_work_long_chain()
    peer_payload = {"chain": [block.to_dict() for block in peer_chain.chain]}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=peer_payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as peer_client:
        node = Node(
            blockchain=local_chain,
            peers=["http://light-peer.test"],
            http_client=peer_client,
        )
        with TestClient(create_app(node)) as client:
            response = client.post("/consensus/resolve")
            assert response.status_code == 200
            assert response.json() == {
                "replaced": False,
                "height": 10,
                "cumulative_work": 288,
                "best_peer": None,
                "peers_checked": 1,
            }
            assert client.get("/status").json()["tip_hash"] == local_chain.tip.hash


def test_consensus_endpoint_ignores_invalid_peer_chain() -> None:
    invalid_chain = [block.to_dict() for block in _high_work_short_chain().chain]
    # Tamper with a transaction without recomputing the Merkle root or hash.
    invalid_chain[1]["transactions"][0]["amount"] += 1

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"chain": invalid_chain})

    with httpx.Client(transport=httpx.MockTransport(handler)) as peer_client:
        node = Node(
            peers=["http://malformed-peer.test"],
            http_client=peer_client,
        )
        with TestClient(create_app(node)) as client:
            response = client.post("/consensus/resolve")
            assert response.status_code == 200
            assert response.json() == {
                "replaced": False,
                "height": 0,
                "cumulative_work": 16,
                "best_peer": None,
                "peers_checked": 1,
            }
            assert client.get("/status").json()["height"] == 0


def test_live_three_nodes_register_broadcast_and_reject_invalid_blocks() -> None:
    sender = Wallet.from_private_key(f"{1:064x}")
    recipient = Wallet.from_private_key(f"{2:064x}")
    miner = Wallet.from_private_key(f"{3:064x}")
    nodes = [Node(http_timeout=2.0) for _ in range(3)]

    with _live_cluster(nodes) as (url_a, url_b, url_c):
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            # Topology A <-> B <-> C, so broadcasts must cross multiple hops.
            for target, peer in [
                (url_a, url_b),
                (url_b, url_a),
                (url_b, url_c),
                (url_c, url_b),
            ]:
                response = client.post(
                    f"{target}/peers/register", json={"url": peer}
                )
                assert response.status_code == 200, response.text
                assert response.json()["added"] is True

            duplicate = client.post(
                f"{url_a}/peers/register", json={"url": url_b + "/"}
            )
            assert duplicate.status_code == 200
            assert duplicate.json() == {"peers": [url_b], "added": False}

            assert client.get(f"{url_a}/status").json()["peers"] == [url_b]
            assert client.get(f"{url_b}/status").json()["peers"] == [url_a, url_c]
            assert client.get(f"{url_c}/status").json()["peers"] == [url_b]

            # Mine on A; the block must propagate to B and then to C.
            mined_one = client.post(
                f"{url_a}/mine",
                json={"miner_address": sender.address, "timestamp": 1},
            )
            assert mined_one.status_code == 200, mined_one.text
            tip_one = mined_one.json()["block"]["hash"]

            for url in (url_a, url_b, url_c):
                status = client.get(f"{url}/status").json()
                assert status["height"] == 1
                assert status["tip_hash"] == tip_one
                balance = client.get(f"{url}/balance/{sender.address}").json()
                assert balance["balance"] == BLOCK_SUBSIDY

            # A block with valid PoW but an inflated coinbase must be rejected
            # and must not propagate to the rest of the network.
            bad_coinbase = Transaction.coinbase(
                recipient=miner.address,
                amount=BLOCK_SUBSIDY + 1,
                timestamp=2,
            )
            invalid_block = Block(
                index=2,
                previous_hash=tip_one,
                timestamp=2,
                transactions=[bad_coinbase],
                difficulty=nodes[1].blockchain.next_difficulty,
            )
            mine_block(
                invalid_block,
                target_from_difficulty(invalid_block.difficulty),
            )
            rejected = client.post(
                f"{url_b}/blocks", json=invalid_block.to_dict()
            )
            assert rejected.status_code == 400
            assert "coinbase" in rejected.json()["detail"].lower()
            for url in (url_a, url_b, url_c):
                assert client.get(f"{url}/status").json()["height"] == 1

            # Submit a signed transfer to A; it should reach both peers.
            tx = Transaction.create(
                sender,
                recipient.address,
                amount=10,
                fee=2,
                nonce=0,
                timestamp=3,
            )
            submitted = client.post(
                f"{url_a}/transactions", json=tx.to_dict()
            )
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["txid"] == tx.txid

            for url in (url_a, url_b, url_c):
                mempool = client.get(f"{url}/mempool").json()
                assert mempool["size"] == 1
                assert mempool["transactions"][0]["signature"] == tx.signature
                assert client.get(f"{url}/status").json()["mempool_size"] == 1

            # Mine the pending transaction on C; the new block propagates
            # back through B to A and updates balances everywhere.
            mined_two = client.post(
                f"{url_c}/mine",
                json={"miner_address": miner.address, "timestamp": 4},
            )
            assert mined_two.status_code == 200, mined_two.text
            block_two = mined_two.json()["block"]
            assert block_two["transactions"][0]["amount"] == BLOCK_SUBSIDY + 2
            assert block_two["transactions"][1]["signature"] == tx.signature
            tip_two = block_two["hash"]

            for url in (url_a, url_b, url_c):
                status = client.get(f"{url}/status").json()
                assert status["height"] == 2
                assert status["tip_hash"] == tip_two
                assert status["mempool_size"] == 0
                assert (
                    client.get(f"{url}/balance/{sender.address}").json()["balance"]
                    == BLOCK_SUBSIDY - 10 - 2
                )
                assert (
                    client.get(f"{url}/balance/{recipient.address}").json()["balance"]
                    == 10
                )
                assert (
                    client.get(f"{url}/balance/{miner.address}").json()["balance"]
                    == BLOCK_SUBSIDY + 2
                )


def test_live_two_nodes_resolve_fork_by_greatest_cumulative_work() -> None:
    low_node = Node(blockchain=_low_work_long_chain(), http_timeout=2.0)
    high_node = Node(blockchain=_high_work_short_chain(), http_timeout=2.0)

    with _live_cluster([low_node, high_node]) as (low_url, high_url):
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            for target, peer in [(low_url, high_url), (high_url, low_url)]:
                response = client.post(
                    f"{target}/peers/register", json={"url": peer}
                )
                assert response.status_code == 200

            # The heavier node is asked to sync from the longer, lighter chain:
            # it must keep its own chain.
            high_result = client.post(f"{high_url}/consensus/resolve")
            assert high_result.status_code == 200
            assert high_result.json() == {
                "replaced": False,
                "height": 10,
                "cumulative_work": 288,
                "best_peer": None,
                "peers_checked": 1,
            }

            # The longer, lighter node syncs from the heavier chain and must
            # adopt it even though the adopted chain has fewer blocks.
            low_result = client.post(f"{low_url}/consensus/resolve")
            assert low_result.status_code == 200
            assert low_result.json() == {
                "replaced": True,
                "height": 10,
                "cumulative_work": 288,
                "best_peer": high_url,
                "peers_checked": 1,
            }

            low_chain = client.get(f"{low_url}/chain").json()
            high_chain = client.get(f"{high_url}/chain").json()
            assert low_chain == high_chain
            low_status = client.get(f"{low_url}/status").json()
            assert low_status["height"] == 10
            assert low_status["cumulative_work"] == 288
