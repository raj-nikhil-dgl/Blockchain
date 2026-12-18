"""Unit tests for the argparse CLI client."""

from __future__ import annotations

import json

import httpx
import pytest

from src.cli.main import main
from src.core.transaction import Transaction
from src.crypto.wallet import Wallet, is_valid_address

SENDER_KEY = f"{1:064x}"
SENDER = Wallet.from_private_key(SENDER_KEY)
RECIPIENT = Wallet.from_private_key(f"{2:064x}")


def test_cli_wallet_new_prints_a_usable_wallet(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["wallet", "new"])
    assert exit_code == 0

    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"address", "public_key", "private_key"}
    assert is_valid_address(data["address"])

    restored = Wallet.from_private_key(data["private_key"])
    assert restored.address == data["address"]
    assert restored.public_key_hex == data["public_key"]


def test_cli_send_signs_posts_a_transaction_and_prints_response(
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorded: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        payload = json.loads(request.content)
        tx = Transaction.from_dict(payload)
        return httpx.Response(200, json={"status": "accepted", "txid": tx.txid})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        exit_code = main(
            [
                "send",
                RECIPIENT.address,
                "10",
                "--private-key",
                SENDER_KEY,
                "--fee",
                "1",
                "--nonce",
                "2",
                "--timestamp",
                "123",
                "--node",
                "http://node.test/",
            ],
            client=client,
        )

    assert exit_code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "accepted"

    assert len(recorded) == 1
    request = recorded[0]
    assert request.method == "POST"
    assert str(request.url) == "http://node.test/transactions"

    tx = Transaction.from_dict(json.loads(request.content))
    assert tx.is_valid()
    assert tx.sender == SENDER.address
    assert tx.recipient == RECIPIENT.address
    assert tx.amount == 10
    assert tx.fee == 1
    assert tx.nonce == 2
    assert tx.timestamp == 123
    assert output["txid"] == tx.txid


def test_cli_reports_http_errors_without_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"detail": "Invalid nonce (replay/double-spend rejected)"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        exit_code = main(
            [
                "send",
                RECIPIENT.address,
                "10",
                "--private-key",
                SENDER_KEY,
                "--node",
                "http://node.test",
            ],
            client=client,
        )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "HTTP 400" in captured.err
    assert "double-spend" in captured.err


@pytest.mark.parametrize(
    ("argv", "method", "expected_url", "response"),
    [
        (
            ["status", "--node", "http://node.test"],
            "GET",
            "http://node.test/status",
            {"height": 0},
        ),
        (
            ["balance", RECIPIENT.address, "--node", "http://node.test"],
            "GET",
            f"http://node.test/balance/{RECIPIENT.address}",
            {"address": RECIPIENT.address, "balance": 0, "nonce": 0},
        ),
        (
            [
                "mine",
                RECIPIENT.address,
                "--max-transactions",
                "3",
                "--timestamp",
                "50",
                "--node",
                "http://node.test",
            ],
            "POST",
            "http://node.test/mine",
            {"status": "mined", "height": 1},
        ),
        (
            ["sync", "--node", "http://node.test"],
            "POST",
            "http://node.test/consensus/resolve",
            {"replaced": False},
        ),
    ],
)
def test_cli_remote_commands_target_expected_routes(
    argv: list[str],
    method: str,
    expected_url: str,
    response: dict,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorded: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert main(argv, client=client) == 0

    assert len(recorded) == 1
    assert recorded[0].method == method
    assert str(recorded[0].url) == expected_url
    assert json.loads(capsys.readouterr().out) == response
