"""Tests for Proof-of-Work targets, mining, difficulty adjustment, and work."""

from __future__ import annotations

import pytest

from src.core.block import ZERO_HASH, Block
from src.core.blockchain import Blockchain
from src.core.pow import (
    DIFFICULTY_ADJUSTMENT_INTERVAL,
    INITIAL_DIFFICULTY,
    MAX_DIFFICULTY,
    MAX_TARGET,
    MIN_DIFFICULTY,
    TARGET_BLOCK_INTERVAL,
    block_work,
    calculate_next_difficulty,
    cumulative_work,
    hash_meets_target,
    is_valid_pow,
    is_valid_target,
    mine_block,
    target_from_difficulty,
)
from src.core.transaction import BLOCK_SUBSIDY, Transaction

_REWARD_ADDRESS = "a" * 64


def _candidate_block(
    difficulty: int = INITIAL_DIFFICULTY,
    nonce: int = 0,
    timestamp: int = 1_700_000_000,
) -> Block:
    return Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=timestamp,
        transactions=[
            Transaction.coinbase(
                recipient=_REWARD_ADDRESS, amount=BLOCK_SUBSIDY, timestamp=timestamp
            )
        ],
        difficulty=difficulty,
        nonce=nonce,
    )


def _blocks_with_timestamps(
    timestamps: list[int],
    difficulty: int = INITIAL_DIFFICULTY,
    last_difficulty: int | None = None,
) -> list[Block]:
    """Build linked blocks (unmined) for testing retarget arithmetic."""
    blocks: list[Block] = []
    previous_hash = ZERO_HASH
    last_position = len(timestamps) - 1
    for index, timestamp in enumerate(timestamps):
        block_difficulty = (
            last_difficulty
            if last_difficulty is not None and index == last_position
            else difficulty
        )
        block = Block(
            index=index,
            previous_hash=previous_hash,
            timestamp=timestamp,
            transactions=[],
            difficulty=block_difficulty,
        )
        blocks.append(block)
        previous_hash = block.hash
    return blocks


def _mined_next(
    chain: Blockchain,
    timestamp: int,
    transactions: list[Transaction] | None = None,
) -> Block:
    """Build and mine a block with a coinbase that validly extends ``chain``."""
    difficulty = chain.next_difficulty
    regular = transactions if transactions is not None else []
    coinbase = Transaction.coinbase(
        recipient=_REWARD_ADDRESS,
        amount=BLOCK_SUBSIDY + sum(tx.fee for tx in regular),
        timestamp=timestamp,
    )
    block = Block(
        index=chain.tip.index + 1,
        previous_hash=chain.tip.hash,
        timestamp=timestamp,
        transactions=[coinbase, *regular],
        difficulty=difficulty,
    )
    return mine_block(block, target_from_difficulty(difficulty))


def _unmined_child(chain: Blockchain) -> Block:
    """Return a well-formed candidate that does NOT meet its PoW target."""
    difficulty = chain.next_difficulty
    timestamp = 1_000_000
    while True:
        coinbase = Transaction.coinbase(
            recipient=_REWARD_ADDRESS, amount=BLOCK_SUBSIDY, timestamp=timestamp
        )
        block = Block(
            index=chain.tip.index + 1,
            previous_hash=chain.tip.hash,
            timestamp=timestamp,
            transactions=[coinbase],
            difficulty=difficulty,
        )
        if not is_valid_pow(block):
            return block
        timestamp += 1


# ---------------------------------------------------------------------------
# Numeric targets
# ---------------------------------------------------------------------------


def test_target_from_difficulty_boundaries() -> None:
    assert MAX_TARGET == (1 << 256) - 1
    assert target_from_difficulty(0) == MAX_TARGET
    assert target_from_difficulty(1) == (1 << 255) - 1
    assert target_from_difficulty(8) == (1 << 248) - 1
    assert target_from_difficulty(256) == 0
    for difficulty in range(0, 257):
        assert target_from_difficulty(difficulty).bit_length() == 256 - difficulty


@pytest.mark.parametrize("difficulty", [-1, 257, 1000])
def test_target_from_difficulty_rejects_out_of_range(difficulty: int) -> None:
    with pytest.raises(ValueError):
        target_from_difficulty(difficulty)


@pytest.mark.parametrize("difficulty", [1.5, "4", None, True])
def test_target_from_difficulty_rejects_non_integers(difficulty: object) -> None:
    with pytest.raises(TypeError):
        target_from_difficulty(difficulty)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (0, True),
        (1, True),
        (MAX_TARGET, True),
        (-1, False),
        (MAX_TARGET + 1, False),
        (2**256, False),
        (1.5, False),
        ("0", False),
        (True, False),
        (None, False),
    ],
)
def test_is_valid_target(target: object, expected: bool) -> None:
    assert is_valid_target(target) is expected


def test_hash_meets_target_uses_numeric_threshold_not_text_prefix() -> None:
    target = target_from_difficulty(4)
    boundary = f"{target:064x}"
    just_above = f"{target + 1:064x}"

    assert boundary == "0" + "f" * 63
    assert just_above == "1" + "0" * 63
    assert hash_meets_target(boundary, target) is True
    assert hash_meets_target(just_above, target) is False

    # Only one leading zero hex character, yet it is below a 4-bit target.
    # A textual "must start with 0000" check would wrongly reject this hash.
    assert hash_meets_target("0" + "f" * 63, target) is True


def test_hash_meets_target_edges() -> None:
    zero_hash = "0" * 64
    max_hash = "f" * 64
    assert hash_meets_target(zero_hash, 0) is True
    assert hash_meets_target("0" * 63 + "1", 0) is False
    assert hash_meets_target(max_hash, MAX_TARGET) is True
    assert hash_meets_target(zero_hash, MAX_TARGET) is True


@pytest.mark.parametrize(
    "bad_hash",
    [
        "",
        "abc",
        "g" * 64,
        "A" * 64,
        "0" * 63,
        "0" * 65,
        "0x" + "0" * 62,
        " " * 64,
    ],
)
def test_hash_meets_target_rejects_malformed_hashes(bad_hash: str) -> None:
    assert hash_meets_target(bad_hash, MAX_TARGET) is False


@pytest.mark.parametrize("bad_target", [-1, MAX_TARGET + 1, 1.5, "0", None, True])
def test_hash_meets_target_rejects_invalid_targets(bad_target: object) -> None:
    assert hash_meets_target("0" * 64, bad_target) is False  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Mining and Proof-of-Work validation
# ---------------------------------------------------------------------------


def test_mine_block_iterates_nonce_until_hash_meets_target() -> None:
    block = _candidate_block(difficulty=4)
    target = target_from_difficulty(4)

    result = mine_block(block, target)

    assert result is block
    assert int(block.hash, 16) <= target
    assert block.hash == block.compute_hash()
    assert is_valid_pow(block)

    # Mining starts at the current nonce (0) and counts upward, so every
    # smaller nonce must have failed for this fixed header.
    for nonce in range(block.nonce):
        earlier = Block(
            index=block.index,
            previous_hash=block.previous_hash,
            timestamp=block.timestamp,
            transactions=block.transactions,
            difficulty=block.difficulty,
            nonce=nonce,
        )
        assert int(earlier.hash, 16) > target


def test_mine_block_keeps_nonce_when_it_already_meets_target() -> None:
    block = _candidate_block(difficulty=0, nonce=123)
    mine_block(block, target_from_difficulty(0))
    assert block.nonce == 123
    assert block.hash == block.compute_hash()


@pytest.mark.parametrize("bad_target", [-1, MAX_TARGET + 1, 1.5, "0", None, True])
def test_mine_block_rejects_invalid_target(bad_target: object) -> None:
    with pytest.raises(ValueError):
        mine_block(_candidate_block(), bad_target)  # type: ignore[arg-type]


def test_is_valid_pow_accepts_mined_block_and_rejects_unmined_one() -> None:
    chain = Blockchain()
    valid_block = _mined_next(chain, timestamp=10)
    assert is_valid_pow(valid_block) is True

    unmined = _unmined_child(chain)
    assert unmined.hash == unmined.compute_hash()  # well-formed header ...
    assert (
        hash_meets_target(unmined.hash, target_from_difficulty(unmined.difficulty))
        is False
    )
    assert is_valid_pow(unmined) is False


def test_is_valid_pow_rejects_changed_nonce() -> None:
    block = _mined_next(Blockchain(), timestamp=10)
    block.nonce += 1  # stored hash no longer matches the header
    assert is_valid_pow(block) is False


def test_is_valid_pow_rejects_out_of_range_difficulty() -> None:
    block = _mined_next(Blockchain(), timestamp=10)
    for bad_difficulty in (-1, MAX_DIFFICULTY + 1):
        block.difficulty = bad_difficulty
        block.hash = block.compute_hash()
        assert is_valid_pow(block) is False


# ---------------------------------------------------------------------------
# Difficulty adjustment
# ---------------------------------------------------------------------------


def test_difficulty_is_unchanged_before_the_first_adjustment() -> None:
    # Next index is 9, which is not a multiple of the adjustment interval.
    fast_blocks = _blocks_with_timestamps(list(range(9)))
    assert calculate_next_difficulty(fast_blocks) == INITIAL_DIFFICULTY


def test_difficulty_adjusts_only_at_interval_multiples() -> None:
    # Next index is 11, so even instant blocks leave the parent difficulty.
    timestamps = [index * 2 for index in range(11)]
    blocks = _blocks_with_timestamps(timestamps, last_difficulty=7)
    assert calculate_next_difficulty(blocks) == 7


def test_difficulty_unchanged_when_blocks_match_target_interval() -> None:
    timestamps = [
        index * TARGET_BLOCK_INTERVAL
        for index in range(DIFFICULTY_ADJUSTMENT_INTERVAL)
    ]  # 0, 10, ..., 90 -> actual 90s, expected 9 gaps * 10s = 90s
    blocks = _blocks_with_timestamps(timestamps)
    assert calculate_next_difficulty(blocks) == INITIAL_DIFFICULTY


def test_difficulty_rises_one_bit_when_blocks_are_twice_as_fast() -> None:
    timestamps = [
        index * (TARGET_BLOCK_INTERVAL // 2)
        for index in range(DIFFICULTY_ADJUSTMENT_INTERVAL)
    ]  # 0, 5, ..., 45 -> actual 45s vs expected 90s
    blocks = _blocks_with_timestamps(timestamps, last_difficulty=8)
    assert calculate_next_difficulty(blocks) == 9


def test_difficulty_rises_two_bits_when_blocks_are_four_times_as_fast() -> None:
    timestamps = [0, 3, 5, 8, 10, 13, 15, 18, 20, 22]  # 22s vs expected 90s
    blocks = _blocks_with_timestamps(timestamps, last_difficulty=4)
    assert calculate_next_difficulty(blocks) == 6


def test_difficulty_drops_one_bit_when_blocks_are_twice_as_slow() -> None:
    timestamps = [
        index * (TARGET_BLOCK_INTERVAL * 2)
        for index in range(DIFFICULTY_ADJUSTMENT_INTERVAL)
    ]  # 0, 20, ..., 180 -> actual 180s vs expected 90s
    blocks = _blocks_with_timestamps(timestamps, last_difficulty=8)
    assert calculate_next_difficulty(blocks) == 7


def test_difficulty_drops_two_bits_when_blocks_are_four_times_as_slow() -> None:
    timestamps = [
        index * (TARGET_BLOCK_INTERVAL * 4)
        for index in range(DIFFICULTY_ADJUSTMENT_INTERVAL)
    ]  # 0, 40, ..., 360 -> actual 360s vs expected 90s
    blocks = _blocks_with_timestamps(timestamps, last_difficulty=8)
    assert calculate_next_difficulty(blocks) == 6


def test_difficulty_is_clamped_to_minimum() -> None:
    timestamps = [index * 1000 for index in range(DIFFICULTY_ADJUSTMENT_INTERVAL)]
    blocks = _blocks_with_timestamps(timestamps, difficulty=1, last_difficulty=1)
    assert calculate_next_difficulty(blocks) == MIN_DIFFICULTY


def test_difficulty_is_clamped_to_maximum() -> None:
    timestamps = list(range(DIFFICULTY_ADJUSTMENT_INTERVAL))
    blocks = _blocks_with_timestamps(
        timestamps,
        difficulty=MAX_DIFFICULTY,
        last_difficulty=MAX_DIFFICULTY,
    )
    assert calculate_next_difficulty(blocks) == MAX_DIFFICULTY


def test_non_increasing_timestamps_increase_difficulty() -> None:
    # actual = 0 is treated as 1 second: expected 90 // 1 = 90 -> 6 bits up.
    blocks = _blocks_with_timestamps([0] * DIFFICULTY_ADJUSTMENT_INTERVAL)
    assert calculate_next_difficulty(blocks) == INITIAL_DIFFICULTY + 6


def test_calculate_next_difficulty_rejects_empty_chain() -> None:
    with pytest.raises(ValueError):
        calculate_next_difficulty([])


# ---------------------------------------------------------------------------
# Cumulative work
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("difficulty", [0, 1, 4, 10, 64, 256])
def test_block_work_matches_formula(difficulty: int) -> None:
    target = target_from_difficulty(difficulty)
    assert block_work(difficulty) == (1 << 256) // (target + 1) == 1 << difficulty


@pytest.mark.parametrize("difficulty", [-1, 257])
def test_block_work_rejects_invalid_difficulty(difficulty: int) -> None:
    with pytest.raises(ValueError):
        block_work(difficulty)


def test_cumulative_work_prefers_more_work_over_more_blocks() -> None:
    low_difficulty = [
        Block(
            index=index,
            previous_hash=ZERO_HASH,
            timestamp=index,
            difficulty=4,
        )
        for index in range(3)
    ]  # 3 blocks * 2**4 = 48 work
    high_difficulty = [
        Block(
            index=index,
            previous_hash=ZERO_HASH,
            timestamp=index,
            difficulty=5,
        )
        for index in range(2)
    ]  # 2 blocks * 2**5 = 64 work

    assert len(low_difficulty) > len(high_difficulty)
    assert cumulative_work(low_difficulty) == 3 * 16 == 48
    assert cumulative_work(high_difficulty) == 2 * 32 == 64
    assert cumulative_work(high_difficulty) > cumulative_work(low_difficulty)
    assert cumulative_work([]) == 0


# ---------------------------------------------------------------------------
# Blockchain integration
# ---------------------------------------------------------------------------


def test_new_blockchain_exposes_initial_difficulty_and_work() -> None:
    chain = Blockchain()
    assert chain.next_difficulty == INITIAL_DIFFICULTY
    assert chain.tip.difficulty == INITIAL_DIFFICULTY
    assert chain.cumulative_work == block_work(INITIAL_DIFFICULTY)
    assert chain.cumulative_work == 1 << INITIAL_DIFFICULTY


def test_add_block_accepts_valid_pow_and_tracks_cumulative_work() -> None:
    chain = Blockchain()
    work_before = chain.cumulative_work
    block = _mined_next(chain, timestamp=10)

    chain.add_block(block)

    assert chain.height == 1
    assert chain.is_chain_valid()
    assert chain.cumulative_work == work_before + (1 << block.difficulty)


def test_add_block_rejects_block_that_fails_its_pow_target() -> None:
    chain = Blockchain()
    block = _unmined_child(chain)
    with pytest.raises(ValueError, match="Proof-of-Work"):
        chain.add_block(block)
    assert chain.height == 0


def test_add_block_rejects_a_lower_difficulty_claim() -> None:
    chain = Blockchain()
    # Difficulty 0 accepts any hash, but the protocol requires INITIAL_DIFFICULTY.
    block = Block(
        index=1,
        previous_hash=chain.tip.hash,
        timestamp=10,
        transactions=[],
        difficulty=0,
    )
    with pytest.raises(ValueError, match="difficulty"):
        chain.add_block(block)
    assert chain.height == 0


def test_add_block_rejects_downgraded_difficulty_even_after_rehash() -> None:
    chain = Blockchain()
    mined = _mined_next(chain, timestamp=10)
    mined.difficulty = 0
    mined.hash = mined.compute_hash()  # now satisfies the easier target

    with pytest.raises(ValueError, match="difficulty"):
        chain.add_block(mined)
    assert chain.height == 0


def test_chain_validation_rejects_downgraded_difficulty_on_tip() -> None:
    chain = Blockchain()
    chain.add_block(_mined_next(chain, timestamp=10))
    assert chain.is_chain_valid()

    tip = chain.tip
    tip.difficulty = 0
    tip.hash = tip.compute_hash()

    # The hash passes the easier target, yet the chain is invalid because the
    # difficulty does not follow the protocol's retarget rules.
    assert hash_meets_target(tip.hash, target_from_difficulty(0)) is True
    assert chain.is_chain_valid() is False


def test_chain_validation_rejects_tampered_nonce() -> None:
    chain = Blockchain()
    chain.add_block(_mined_next(chain, timestamp=10))
    chain.tip.nonce += 1
    assert chain.is_chain_valid() is False


def test_fast_blocks_raise_next_difficulty_and_block_must_match_it() -> None:
    chain = Blockchain()
    # Blocks 1..9 arrive one second apart: window elapsed = 9s vs 90s expected.
    for timestamp in range(1, DIFFICULTY_ADJUSTMENT_INTERVAL):
        chain.add_block(_mined_next(chain, timestamp=timestamp))

    # expected // actual = 90 // 9 = 10 -> floor(log2(10)) = 3 extra bits.
    expected_difficulty = INITIAL_DIFFICULTY + 3
    assert chain.next_difficulty == expected_difficulty

    # A block that is not mined for the new difficulty is rejected.
    with pytest.raises(ValueError, match="Proof-of-Work"):
        chain.add_block(_unmined_child(chain))

    # Block 10 mined at the new difficulty is accepted and stays valid.
    block_ten = _mined_next(chain, timestamp=10)
    assert block_ten.difficulty == expected_difficulty
    chain.add_block(block_ten)
    assert chain.is_chain_valid()

    # Block 11 inherits the new difficulty until the next adjustment window.
    assert chain.next_difficulty == expected_difficulty
