"""Chain state, genesis creation, and basic structural validation."""

from __future__ import annotations

from typing import Sequence

from src.core.block import ZERO_HASH, Block

# Fixed values make genesis deterministic: every node must start from the
# exact same first block or peers could never agree on a shared history.
GENESIS_TIMESTAMP = 0
GENESIS_NONCE = 0


def create_genesis_block() -> Block:
    """Return the deterministic first block shared by every node."""
    return Block(
        index=0,
        previous_hash=ZERO_HASH,
        timestamp=GENESIS_TIMESTAMP,
        transactions=[],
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

    def add_block(self, block: Block) -> None:
        """Append a block that correctly extends the current tip.

        This checks structure and hash links only. Proof-of-Work and
        transaction rules are enforced in later phases.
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
        self.chain.append(block)

    def is_chain_valid(self) -> bool:
        """Return True when every block is intact and linked to its predecessor.

        Why: each block's hash commits to its predecessor's hash, so changing
        a past block breaks the link held by the block that follows it.
        """
        if not self.chain:
            return False

        # All nodes must share the exact same genesis block.
        if self.chain[0] != create_genesis_block():
            return False

        for previous, current in zip(self.chain, self.chain[1:]):
            if current.index != previous.index + 1:
                return False
            if current.previous_hash != previous.hash:
                return False
            if current.merkle_root != current.compute_merkle_root():
                return False
            if current.hash != current.compute_hash():
                return False
        return True
