"""Proof-of-Work: numeric targets, mining, difficulty adjustment, and work.

Difficulty is expressed as the number of leading zero *bits* required in a
block hash. A difficulty of ``d`` maps to the numeric target
``2**(256 - d) - 1``; roughly ``2**d`` hash attempts are needed on average to
find a valid hash.
"""

from __future__ import annotations

from typing import Sequence

from src.core.block import Block

HASH_BITS = 256
MAX_TARGET = (1 << HASH_BITS) - 1

INITIAL_DIFFICULTY = 4
MIN_DIFFICULTY = 1
MAX_DIFFICULTY = HASH_BITS

TARGET_BLOCK_INTERVAL = 10  # desired seconds between blocks
DIFFICULTY_ADJUSTMENT_INTERVAL = 10  # blocks between difficulty retargets

_LOWER_HEX = frozenset("0123456789abcdef")


def target_from_difficulty(difficulty: int) -> int:
    """Convert leading-zero-bit difficulty into the highest acceptable hash.

    Why numeric: validating ``int(block_hash, 16) <= target`` accepts exactly
    the hash space below the threshold, unlike checking leading-zero text
    prefixes, which is fragile and can miscount valid values.
    """
    if isinstance(difficulty, bool) or not isinstance(difficulty, int):
        raise TypeError("difficulty must be an integer number of bits")
    if not 0 <= difficulty <= MAX_DIFFICULTY:
        raise ValueError(
            f"difficulty must be between 0 and {MAX_DIFFICULTY}, got {difficulty}"
        )
    return (1 << (HASH_BITS - difficulty)) - 1


def is_valid_target(target: object) -> bool:
    """Return True when ``target`` is a 256-bit unsigned integer bound."""
    return (
        isinstance(target, int)
        and not isinstance(target, bool)
        and 0 <= target <= MAX_TARGET
    )


def _is_hash_hex(value: object) -> bool:
    """Return True for a canonical 64-character lowercase hex digest."""
    return (
        isinstance(value, str)
        and len(value) == HASH_BITS // 4
        and all(char in _LOWER_HEX for char in value)
    )


def hash_meets_target(block_hash: str, target: int) -> bool:
    """Return True when ``int(block_hash, 16) <= target``.

    Malformed hashes or out-of-range targets simply fail the check, so this
    is safe to call on untrusted peer data.
    """
    if not is_valid_target(target) or not _is_hash_hex(block_hash):
        return False
    return int(block_hash, 16) <= target


def is_valid_pow(block: Block) -> bool:
    """Check that a block's stored hash matches its header and meets its target.

    The difficulty is committed to by the header hash, so a miner cannot
    claim a lower difficulty after finding a valid nonce without changing
    the block hash itself.
    """
    if block.hash != block.compute_hash():
        return False
    try:
        target = target_from_difficulty(block.difficulty)
    except (TypeError, ValueError):
        return False
    return hash_meets_target(block.hash, target)


def mine_block(block: Block, target: int) -> Block:
    """Iterate ``block.nonce`` until the header hash is at most ``target``.

    Mutates and returns ``block`` for convenient chaining. There is no
    shortcut: Proof-of-Work security relies on this being a probabilistic
    search requiring about ``2**difficulty`` attempts on average.
    """
    if not is_valid_target(target):
        raise ValueError(f"target must be an integer between 0 and {MAX_TARGET}")
    while True:
        block.hash = block.compute_hash()
        if int(block.hash, 16) <= target:
            return block
        block.nonce += 1


def calculate_next_difficulty(chain: Sequence[Block]) -> int:
    """Return the difficulty required for the block that extends ``chain``.

    Every ``DIFFICULTY_ADJUSTMENT_INTERVAL`` blocks, elapsed time across the
    last interval's window is compared with the target time. Each doubling
    of mining speed adds one leading-zero bit (harder); each halving removes
    one (easier), clamped to ``[MIN_DIFFICULTY, MAX_DIFFICULTY]``.

    The window contains the last ``DIFFICULTY_ADJUSTMENT_INTERVAL`` blocks,
    so its first-to-last timestamp spans ``INTERVAL - 1`` block gaps.
    """
    if not chain:
        raise ValueError("chain must contain at least the genesis block")

    parent = chain[-1]
    next_index = len(chain)
    if (
        next_index < DIFFICULTY_ADJUSTMENT_INTERVAL
        or next_index % DIFFICULTY_ADJUSTMENT_INTERVAL != 0
    ):
        return parent.difficulty

    window = chain[-DIFFICULTY_ADJUSTMENT_INTERVAL:]
    actual = window[-1].timestamp - window[0].timestamp
    expected = (DIFFICULTY_ADJUSTMENT_INTERVAL - 1) * TARGET_BLOCK_INTERVAL

    # Timestamps that do not advance cannot signal easier mining; treat them
    # as the fastest possible window so difficulty moves up and stays bounded.
    if actual <= 0:
        actual = 1

    if actual < expected:
        steps = (expected // actual).bit_length() - 1
        new_difficulty = parent.difficulty + steps
    elif actual > expected:
        steps = (actual // expected).bit_length() - 1
        new_difficulty = parent.difficulty - steps
    else:
        new_difficulty = parent.difficulty

    return max(MIN_DIFFICULTY, min(MAX_DIFFICULTY, new_difficulty))


def block_work(difficulty: int) -> int:
    """Return the expected work represented by one block at ``difficulty``.

    ``2**256 // (target + 1)`` equals ``2**difficulty`` for our bit-based
    target, giving a consistent integer metric for comparing forks.
    """
    target = target_from_difficulty(difficulty)
    return (1 << HASH_BITS) // (target + 1)


def cumulative_work(chain: Sequence[Block]) -> int:
    """Return the total expected work of every block in ``chain``.

    Why: chain selection must prefer the most accumulated work, not simply
    the most blocks, so an attacker cannot outrun the network with many
    low-difficulty blocks. Every node shares the same genesis, so including
    it adds the same constant to all competing chains.
    """
    return sum(block_work(block.difficulty) for block in chain)
