"""Peer-to-peer HTTP broadcasting and cumulative-work chain selection.

Network calls use short timeouts and convert transport failures into result
records instead of raising. An offline or slow peer must never prevent a node
from accepting a valid local transaction or block.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlparse

import httpx

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.transaction import Transaction

DEFAULT_HTTP_TIMEOUT = 1.0

TRANSACTIONS_PATH = "/transactions"
BLOCKS_PATH = "/blocks"
CHAIN_PATH = "/chain"


@dataclass(frozen=True)
class BroadcastResult:
    """Outcome of one best-effort HTTP delivery to a peer."""

    peer: str
    ok: bool
    error: str = ""


def normalize_peer_url(url: object) -> str:
    """Validate and canonicalise a peer base URL.

    Peers are stored without a trailing slash so endpoint paths can be joined
    deterministically. Validating here keeps malformed URLs out of the peer
    list before any broadcast attempts to use them.
    """
    if not isinstance(url, str):
        raise ValueError("Peer URL must be a string")
    candidate = url.strip()
    if not candidate or any(char.isspace() for char in candidate):
        raise ValueError("Peer URL must be a non-empty URL without whitespace")

    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Peer URL must be an absolute http(s) URL")
    if parsed.query or parsed.fragment:
        raise ValueError("Peer URL must not contain a query or fragment")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Peer URL must not contain credentials")
    try:
        parsed.port  # Accessing port validates malformed numeric ports.
    except ValueError as exc:
        raise ValueError("Peer URL contains an invalid port") from exc

    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _deliver(
    client: httpx.Client,
    peers: Sequence[str],
    path: str,
    payload: Mapping[str, Any],
) -> list[BroadcastResult]:
    results: list[BroadcastResult] = []
    seen: set[str] = set()
    for raw_peer in peers:
        try:
            peer = normalize_peer_url(raw_peer)
        except ValueError as exc:
            results.append(BroadcastResult(raw_peer, False, str(exc)))
            continue
        if peer in seen:
            continue
        seen.add(peer)
        try:
            response = client.post(f"{peer}{path}", json=payload)
            if 200 <= response.status_code < 300:
                results.append(BroadcastResult(peer, True))
            else:
                results.append(
                    BroadcastResult(peer, False, f"HTTP {response.status_code}")
                )
        except httpx.HTTPError as exc:
            results.append(BroadcastResult(peer, False, str(exc)))
    return results


def _broadcast(
    peers: Sequence[str],
    path: str,
    payload: Mapping[str, Any],
    timeout: float,
    client: httpx.Client | None,
) -> list[BroadcastResult]:
    if not peers:
        return []
    if client is not None:
        return _deliver(client, peers, path, payload)
    with httpx.Client(timeout=timeout, trust_env=False) as owned_client:
        return _deliver(owned_client, peers, path, payload)


def broadcast_transaction(
    peers: Sequence[str],
    tx: Transaction,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    client: httpx.Client | None = None,
) -> list[BroadcastResult]:
    """Best-effort POST of a signed transaction to every known peer."""
    return _broadcast(peers, TRANSACTIONS_PATH, tx.to_dict(), timeout, client)


def broadcast_block(
    peers: Sequence[str],
    block: Block,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    client: httpx.Client | None = None,
) -> list[BroadcastResult]:
    """Best-effort POST of a mined block to every known peer."""
    return _broadcast(peers, BLOCKS_PATH, block.to_dict(), timeout, client)


def fetch_chain(
    peer: str,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    client: httpx.Client | None = None,
) -> Any:
    """Fetch a peer's full chain JSON; transport/HTTP errors propagate.

    The caller catches those failures per peer so one unreachable peer does
    not abort consensus resolution across the rest of the network.
    """
    normalized = normalize_peer_url(peer)
    if client is not None:
        response = client.get(f"{normalized}{CHAIN_PATH}")
        response.raise_for_status()
        return response.json()
    with httpx.Client(timeout=timeout, trust_env=False) as owned_client:
        response = owned_client.get(f"{normalized}{CHAIN_PATH}")
        response.raise_for_status()
        return response.json()


def select_best_chain(
    local: Blockchain,
    candidates: Iterable[tuple[str, Blockchain]],
) -> tuple[str, Blockchain] | None:
    """Pick the valid candidate with strictly more cumulative Proof-of-Work.

    Why cumulative work rather than height: an attacker can cheaply append many
    low-difficulty blocks, but cannot fake the expected work ``2**difficulty``
    each block represents. Ties keep the local chain, avoiding needless swaps
    between equally heavy forks. Every candidate must already have passed full
    ``Blockchain`` validation before being passed here.
    """
    best_peer: str | None = None
    best_chain = local
    for peer, candidate in candidates:
        if candidate.cumulative_work > best_chain.cumulative_work:
            best_peer = peer
            best_chain = candidate
    if best_peer is None:
        return None
    return best_peer, best_chain
