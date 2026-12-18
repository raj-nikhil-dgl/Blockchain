"""Block model and deterministic block-header hashing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from src.core.hashing import canonical_hash, merkle_root
from src.core.transaction import Transaction

ZERO_HASH = "0" * 64


@dataclass
class Block:
    """A single block in the chain.

    ``merkle_root`` and ``hash`` are derived when the block is created;
    editing any field afterwards without recomputing them makes validation
    fail.
    """

    index: int
    previous_hash: str
    timestamp: int
    transactions: list[Transaction] = field(default_factory=list)
    difficulty: int = 0
    nonce: int = 0
    merkle_root: str = ""
    hash: str = ""

    def __post_init__(self) -> None:
        if not self.merkle_root:
            self.merkle_root = self.compute_merkle_root()
        if not self.hash:
            self.hash = self.compute_hash()

    def compute_merkle_root(self) -> str:
        """Return the Merkle root committing to the current transactions.

        Each signed transaction's ``txid`` is already a deterministic hash of
        its full payload, so it serves as the Merkle leaf.
        """
        leaf_hashes = [tx.txid for tx in self.transactions]
        return merkle_root(leaf_hashes)

    def header(self) -> dict[str, Any]:
        """Return the fields that are hashed to produce the block hash.

        Why only the Merkle root and not the full transaction list: the
        header stays small and fixed-size, yet still commits to every
        transaction through that root.
        """
        return {
            "index": self.index,
            "previous_hash": self.previous_hash,
            "timestamp": self.timestamp,
            "merkle_root": self.merkle_root,
            "difficulty": self.difficulty,
            "nonce": self.nonce,
        }

    def compute_hash(self) -> str:
        """Hash the block header deterministically."""
        return canonical_hash(self.header())

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation of the full block."""
        return {
            "index": self.index,
            "previous_hash": self.previous_hash,
            "timestamp": self.timestamp,
            "transactions": [tx.to_dict() for tx in self.transactions],
            "difficulty": self.difficulty,
            "nonce": self.nonce,
            "merkle_root": self.merkle_root,
            "hash": self.hash,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Block":
        """Rebuild a block while preserving its stored ``merkle_root`` and ``hash``.

        Why not recompute them here: a tampered block received from a peer
        must fail validation, not be silently repaired during deserialisation.
        """
        return cls(
            index=data["index"],
            previous_hash=data["previous_hash"],
            timestamp=data["timestamp"],
            transactions=[Transaction.from_dict(tx) for tx in data["transactions"]],
            difficulty=data["difficulty"],
            nonce=data["nonce"],
            merkle_root=data["merkle_root"],
            hash=data["hash"],
        )
