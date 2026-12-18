"""Chain state, genesis creation, and structural + Proof-of-Work validation."""

from __future__ import annotations

from typing import Sequence

from src.core.block import ZERO_HASH, Block
from src.core.pow import (
    INITIAL_DIFFICULTY,
    calculate_next_difficulty,
    cumulative_work,
    is_valid_pow,
)

# Fixed values make genesis deterministic: every node must start from the
# exact same first block or peers could never agree on a shared history.
GENESIS_TIMESTAMP = 0
GENESIS_NONCE = 0
GENESIS_DIFFICULTY = INITIAL_DIFFICULTY


def create_genesis_block() -> Block:
    """Return the deterministic first block shared by every node.

    The genesis block is a fixed protocol trust anchor: nodes verify it by
    exact equality with this canonical block rather than by Proof-of-Work,
    because every node must begin from the same history.
    """
    return Block(
        index=0,
        previous_hash=ZERO_HASH,
        timestamp=GENESIS_TIMESTAMP,
        transactions=[],
        difficulty=GENESIS_DIFFICULTY,
        nonce=GENESIS_NONCE,
    )


class Blockchain:
    """An ordered list of blocks starting from the canonical genesis block."""

    def __init__(self, chain: Sequence[Block] | None = None) -> None:
        if chain is None:
            self.chain: list[Block] = [create_genesis_block()]
        else:
            self.chain = list(chain)
            if not self.is_chain_valid():
                raise ValueError("Cannot initialise a Blockchain with an invalid chain")

    @property
    def tip(self) -> Block:
        """The most recently added block."""
        return self.chain[-1]

    @property
    def height(self) -> int:
        """Number of blocks above genesis (genesis has height 0)."""
        return len(self.chain) - 1

    @property
    def next_difficulty(self) -> int:
        """Difficulty the next block must declare and satisfy."""
        return calculate_next_difficulty(self.chain)

    @property
    def cumulative_work(self) -> int:
        """Total expected Proof-of-Work accumulated by this chain."""
        return cumulative_work(self.chain)

    def add_block(self, block: Block) -> None:
        """Append a block that validly extends the current tip.

        Structural checks come first (index, link, Merkle root, header hash),
        then consensus rules: the declared difficulty must match the
        protocol's expected difficulty and the hash must meet that target.
        """
        if block.index != self.tip.index + 1:
            raise ValueError(
                f"Block index {block.index} does not follow tip index {self.tip.index}"
            )
        if block.previous_hash != self.tip.hash:
            raise ValueError("Block previous_hash does not match the current tip hash")
        if block.merkle_root != block.compute_merkle_root():
            raise ValueError("Block merkle_root does not match its transactions")
        if block.hash != block.compute_hash():
            raise ValueError("Block hash does not match its header")

        required_difficulty = self.next_difficulty
        if block.difficulty != required_difficulty:
            raise ValueError(
                f"Block difficulty {block.difficulty} does not match required "
                f"difficulty {required_difficulty}"
            )
        if not is_valid_pow(block):
            raise ValueError("Block does not satisfy its Proof-of-Work target")

        self.chain.append(block)

    def is_chain_valid(self) -> bool:
        """Return True when every block is intact, linked, and validly mined.

        Why all checks together: the hash link commits to the past, the
        Merkle root commits to transactions, and the numeric target +
        expected-difficulty check prevent a miner from bypassing work by
        claiming an easier difficulty.
        """
        if not self.chain:
            return False

        # All nodes must share the exact same genesis block.
        if self.chain[0] != create_genesis_block():
            return False

        for position in range(1, len(self.chain)):
            previous = self.chain[position - 1]
            current = self.chain[position]
            if current.index != previous.index + 1:
                return False
            if current.previous_hash != previous.hash:
                return False
            if current.merkle_root != current.compute_merkle_root():
                return False
            if current.difficulty != calculate_next_difficulty(
                self.chain[:position]
            ):
                return False
            if not is_valid_pow(current):
                return False
        return True
