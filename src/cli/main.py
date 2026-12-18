"""Command-line client for a pychain-pow node."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import httpx

from src.core.transaction import Transaction
from src.crypto.wallet import Wallet

DEFAULT_NODE_URL = "http://127.0.0.1:8001"


class CLIError(Exception):
    """User-facing error printed without a traceback."""


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def _add_node_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--node",
        default=DEFAULT_NODE_URL,
        help=f"Node base URL (default: {DEFAULT_NODE_URL})",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pychain-pow",
        description="Interact with a pychain-pow FastAPI node.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    wallet = commands.add_parser("wallet", help="Wallet operations")
    wallet_commands = wallet.add_subparsers(dest="wallet_command", required=True)
    wallet_commands.add_parser(
        "new",
        help="Generate a new SECP256k1 wallet and print its keys as JSON",
    )

    balance = commands.add_parser("balance", help="Show confirmed balance and nonce")
    balance.add_argument("address", help="Wallet address")
    _add_node_argument(balance)

    send = commands.add_parser("send", help="Sign and submit a transfer")
    send.add_argument("recipient", help="Recipient address")
    send.add_argument("amount", type=int, help="Amount to transfer")
    send.add_argument(
        "--private-key",
        required=True,
        help="Sender's 64-character hex private key (use test keys only)",
    )
    send.add_argument("--fee", type=int, default=0, help="Transaction fee")
    send.add_argument("--nonce", type=int, default=0, help="Sender account nonce")
    send.add_argument(
        "--timestamp",
        type=int,
        default=None,
        help="Optional timestamp (defaults to current time)",
    )
    _add_node_argument(send)

    mine = commands.add_parser("mine", help="Mine a candidate block")
    mine.add_argument("miner_address", help="Address that receives the block reward")
    mine.add_argument(
        "--max-transactions",
        type=int,
        default=None,
        help="Maximum pending transactions to include",
    )
    mine.add_argument(
        "--timestamp",
        type=int,
        default=None,
        help="Optional block timestamp (defaults to current time)",
    )
    _add_node_argument(mine)

    status = commands.add_parser("status", help="Show node status")
    _add_node_argument(status)

    sync = commands.add_parser("sync", help="Resolve consensus against peers")
    _add_node_argument(sync)
    return parser


def _request_json(
    client: httpx.Client,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    try:
        if payload is None:
            response = client.request(method, url)
        else:
            response = client.request(method, url, json=payload)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        try:
            body = exc.response.json()
            detail = body.get("detail", exc.response.text)
        except ValueError:
            detail = exc.response.text
        raise CLIError(f"HTTP {exc.response.status_code}: {detail}") from exc
    except httpx.HTTPError as exc:
        raise CLIError(f"Network error: {exc}") from exc


def _run_remote(args: argparse.Namespace, client: httpx.Client) -> int:
    node = args.node.rstrip("/")
    if args.command == "balance":
        data = _request_json(client, "GET", f"{node}/balance/{args.address}")
    elif args.command == "send":
        wallet = Wallet.from_private_key(args.private_key)
        transaction = Transaction.create(
            wallet,
            args.recipient,
            amount=args.amount,
            fee=args.fee,
            nonce=args.nonce,
            timestamp=args.timestamp,
        )
        data = _request_json(
            client,
            "POST",
            f"{node}/transactions",
            transaction.to_dict(),
        )
    elif args.command == "mine":
        payload: dict[str, Any] = {"miner_address": args.miner_address}
        if args.max_transactions is not None:
            payload["max_transactions"] = args.max_transactions
        if args.timestamp is not None:
            payload["timestamp"] = args.timestamp
        data = _request_json(client, "POST", f"{node}/mine", payload)
    elif args.command == "status":
        data = _request_json(client, "GET", f"{node}/status")
    elif args.command == "sync":
        data = _request_json(client, "POST", f"{node}/consensus/resolve")
    else:  # pragma: no cover - argparse prevents unknown commands
        raise CLIError(f"Unknown command: {args.command}")
    _print_json(data)
    return 0


def main(
    argv: list[str] | None = None,
    *,
    client: httpx.Client | None = None,
) -> int:
    """Run the CLI and return a process exit code."""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "wallet":
            wallet = Wallet.generate()
            _print_json(
                {
                    "address": wallet.address,
                    "public_key": wallet.public_key_hex,
                    "private_key": wallet.private_key_hex,
                }
            )
            return 0
        if client is not None:
            return _run_remote(args, client)
        with httpx.Client(timeout=10.0, trust_env=False) as owned_client:
            return _run_remote(args, owned_client)
    except (CLIError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
