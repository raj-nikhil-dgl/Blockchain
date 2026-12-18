"""Deterministic hashing primitives shared across the blockchain.

Every hash in the system must be reproducible across processes and machines.
That is why structured data is always serialised as canonical JSON first:
the same values always produce the same bytes, regardless of dict insertion
order, before SHA-256 is applied.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

EMPTY_MERKLE_ROOT: str = hashlib.sha256(b"").hexdigest()


def canonical_json(data: Any) -> str:
    """Return the canonical JSON representation used for all hashing.

    Sorted keys and compact separators remove representational differences
    (key order, extra whitespace) so identical data always hashes identically.
    """
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes | str) -> str:
    """Return the lowercase hex SHA-256 digest of ``data``."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_hash(data: Any) -> str:
    """Hash structured data deterministically via canonical JSON + SHA-256."""
    return sha256_hex(canonical_json(data))


def _digest_bytes(value: str) -> bytes:
    """Validate and decode a 64-character hex SHA-256 digest."""
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"Expected a 64-character hex digest, got: {value!r}")
    try:
        raw = bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError(f"Digest is not valid hexadecimal: {value!r}") from exc
    if len(raw) != 32:
        raise ValueError(f"Digest must encode exactly 32 bytes: {value!r}")
    return raw


def merkle_root(leaf_hashes: Sequence[str]) -> str:
    """Compute the Merkle root of already-hashed leaves.

    Why: a single 32-byte root commits to every transaction in a block, so
    changing any transaction changes the root and invalidates the block
    header's hash.

    Pairwise nodes hash the concatenated raw digests. When a level has an
    odd number of nodes, the last node is duplicated so the tree shape is
    deterministic. An empty list returns SHA-256 of the empty byte string.
    """
    if not leaf_hashes:
        return EMPTY_MERKLE_ROOT

    level = [_digest_bytes(leaf) for leaf in leaf_hashes]
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [
            hashlib.sha256(level[i] + level[i + 1]).digest()
            for i in range(0, len(level), 2)
        ]
    return level[0].hex()
