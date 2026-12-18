"""Tests for deterministic hashing, Merkle roots, blocks, and chain links."""

from __future__ import annotations

import hashlib
import json

import pytest

from src.core.block import ZERO_HASH, Block
from src.core.blockchain import (
    GENESIS_NONCE,
    GENESIS_TIMESTAMP,
    Blockchain,
    create_genesis_block,
)
from src.core.hashing import (
    EMPTY_MERKLE_ROOT,
    canonical_hash,
    canonical_json,
    merkle_root,
    sha256_hex,
)
from src.core.pow import INITIAL_DIFFICULTY, mine_block, target_from_difficulty
from src.core.transaction import BLOCK_SUBSIDY, Transaction

_REWARD_ADDRESS = "a" * 64


def _tx(sender: str = "alice", recipient: str = "bob", amount: int = 10) -> Transaction:
    """An unsigned transaction object, enough for block hashing tests."""
    return Transaction(sender=sender, recipient=recipient, amount=amount)


def _mined_child(
    chain: Blockchain,
    timestamp: int = 1_700_000_000,
    coinbase_amount: int = BLOCK_SUBSIDY,
) -> Block:
    """Create a valid, mined block with a coinbase that extends ``chain``."""
    difficulty = chain.next_difficulty
    coinbase = Transaction.coinbase(
        recipient=_REWARD_ADDRESS,
        amount=coinbase_amount,
        timestamp=timestamp,
    )
    block = Block(
        index=chain.tip.index + 1,
        previous_hash=chain.tip.hash,
        timestamp=timestamp,
        transactions=[coinbase],
        difficulty=difficulty,
    )
    return mine_block(block, target_from_difficulty(difficulty))


def _sample_chain() -> Blockchain:
    """Genesis plus three linked blocks, used by tamper tests."""
    chain = Blockchain()
    chain.add_block(_mined_child(chain, timestamp=100))
    chain.add_block(_mined_child(chain, timestamp=101))
    chain.add_block(_mined_child(chain, timestamp=102))
    return chain


# ---------------------------------------------------------------------------
# Hashing primitives
# ---------------------------------------------------------------------------


def test_sha256_hex_matches_known_vector() -> None:
    expected = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert sha256_hex("abc") == expected
    assert sha256_hex(b"abc") == expected


def test_canonical_json_sorts_keys_and_removes_whitespace() -> None:
    data = {"b": 1, "a": {"d": 4, "c": 3}}
    assert canonical_json(data) == '{"a":{"c":3,"d":4},"b":1}'


def test_canonical_hash_ignores_dict_insertion_order() -> None:
    first = {"sender": "alice", "recipient": "bob", "amount": 10}
    second = {"amount": 10, "sender": "alice", "recipient": "bob"}
    assert canonical_json(first) == canonical_json(second)
    assert canonical_hash(first) == canonical_hash(second)
    expected = hashlib.sha256(canonical_json(first).encode("utf-8")).hexdigest()
    assert canonical_hash(first) == expected


# ---------------------------------------------------------------------------
# Merkle root
# ---------------------------------------------------------------------------


def test_empty_merkle_root_is_sha256_of_empty_bytes() -> None:
    assert (
        EMPTY_MERKLE_ROOT
        == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    assert merkle_root([]) == EMPTY_MERKLE_ROOT


def test_single_leaf_merkle_root_is_the_leaf_itself() -> None:
    leaf = hashlib.sha256(b"leaf").hexdigest()
    assert merkle_root([leaf]) == leaf


def test_two_leaf_merkle_root_hashes_concatenated_digests() -> None:
    left = hashlib.sha256(b"left").hexdigest()
    right = hashlib.sha256(b"right").hexdigest()
    expected = hashlib.sha256(bytes.fromhex(left) + bytes.fromhex(right)).hexdigest()
    assert merkle_root([left, right]) == expected


def test_odd_leaf_count_duplicates_the_last_leaf() -> None:
    a, b, c = (hashlib.sha256(bytes([value])).hexdigest() for value in b"abc")
    ab = hashlib.sha256(bytes.fromhex(a) + bytes.fromhex(b)).digest()
    cc = hashlib.sha256(bytes.fromhex(c) + bytes.fromhex(c)).digest()
    expected = hashlib.sha256(ab + cc).hexdigest()
    assert merkle_root([a, b, c]) == expected


def test_merkle_root_is_order_sensitive_and_tamper_evident() -> None:
    a, b, c = (hashlib.sha256(bytes([value])).hexdigest() for value in b"abc")
    tampered = hashlib.sha256(b"tampered").hexdigest()
    assert merkle_root([a, b]) != merkle_root([b, a])
    assert merkle_root([a, b, c]) != merkle_root([a, b, tampered])


@pytest.mark.parametrize(
    "bad_digest",
    [
        "",
        "abc",
        "z" * 64,
        hashlib.sha256(b"x").hexdigest() + "00",
        "aa " * 20 + "aa  ",  # 64 characters, but whitespace leaves only 22 bytes
    ],
)
def test_merkle_root_rejects_invalid_digests(bad_digest: str) -> None:
    with pytest.raises(ValueError):
        merkle_root([bad_digest])


# ---------------------------------------------------------------------------
# Block hashing and serialisation
# ---------------------------------------------------------------------------


def test_block_header_hash_commits_to_every_header_field() -> None:
    tx = _tx()
    block = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=100,
        transactions=[tx],
        nonce=7,
    )
    expected_header = {
        "index": 1,
        "previous_hash": ZERO_HASH,
        "timestamp": 100,
        "merkle_root": block.merkle_root,
        "difficulty": 0,
        "nonce": 7,
    }
    assert block.header() == expected_header
    assert block.hash == canonical_hash(expected_header)
    assert block.hash == block.compute_hash()
    assert block.merkle_root == merkle_root([tx.txid])


def test_changing_any_header_field_changes_the_block_hash() -> None:
    base = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=100,
        transactions=[_tx()],
        nonce=7,
    )
    variants = [
        Block(
            index=2,
            previous_hash=ZERO_HASH,
            timestamp=100,
            transactions=[_tx()],
            nonce=7,
        ),
        Block(
            index=1,
            previous_hash="a" * 64,
            timestamp=100,
            transactions=[_tx()],
            nonce=7,
        ),
        Block(
            index=1,
            previous_hash=ZERO_HASH,
            timestamp=101,
            transactions=[_tx()],
            nonce=7,
        ),
        Block(
            index=1,
            previous_hash=ZERO_HASH,
            timestamp=100,
            transactions=[_tx(amount=11)],
            nonce=7,
        ),
        Block(
            index=1,
            previous_hash=ZERO_HASH,
            timestamp=100,
            transactions=[_tx()],
            nonce=8,
        ),
        Block(
            index=1,
            previous_hash=ZERO_HASH,
            timestamp=100,
            transactions=[_tx()],
            difficulty=1,
        ),
    ]
    assert all(variant.hash != base.hash for variant in variants)


def test_block_hash_depends_on_transaction_order() -> None:
    tx_a = _tx(amount=1)
    tx_b = _tx(amount=2)
    block_ab = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=100,
        transactions=[tx_a, tx_b],
    )
    block_ba = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=100,
        transactions=[tx_b, tx_a],
    )
    assert block_ab.merkle_root != block_ba.merkle_root
    assert block_ab.hash != block_ba.hash


def test_identical_transactions_produce_identical_block_hashes() -> None:
    tx_one = _tx(amount=5)
    tx_two = _tx(amount=5)
    block_one = Block(
        index=1, previous_hash=ZERO_HASH, timestamp=100, transactions=[tx_one]
    )
    block_two = Block(
        index=1, previous_hash=ZERO_HASH, timestamp=100, transactions=[tx_two]
    )
    assert block_one.merkle_root == block_two.merkle_root
    assert block_one.hash == block_two.hash


def test_block_round_trips_through_dict() -> None:
    block = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=123,
        transactions=[_tx()],
        difficulty=2,
        nonce=4,
    )
    serialised = json.loads(json.dumps(block.to_dict()))
    assert serialised["difficulty"] == 2
    restored = Block.from_dict(serialised)
    assert restored == block


def test_from_dict_does_not_silently_repair_a_tampered_block() -> None:
    block = Block(
        index=1,
        previous_hash=ZERO_HASH,
        timestamp=123,
        transactions=[_tx(amount=10)],
        nonce=4,
    )
    data = json.loads(json.dumps(block.to_dict()))
    data["transactions"][0]["amount"] = 999_999
    restored = Block.from_dict(data)

    # Stored values are preserved exactly as received, so validation catches it:
    # the header still hashes consistently, but the Merkle root no longer
    # matches the transactions it claims to commit to.
    assert restored.merkle_root == block.merkle_root
    assert restored.hash == block.hash
    assert restored.hash == restored.compute_hash()
    assert restored.merkle_root != restored.compute_merkle_root()


# ---------------------------------------------------------------------------
# Genesis block and chain validation
# ---------------------------------------------------------------------------


def test_genesis_block_is_deterministic_and_well_formed() -> None:
    first = create_genesis_block()
    second = create_genesis_block()
    assert first == second
    assert first.index == 0
    assert first.previous_hash == ZERO_HASH
    assert first.timestamp == GENESIS_TIMESTAMP
    assert first.difficulty == INITIAL_DIFFICULTY
    assert first.nonce == GENESIS_NONCE
    assert first.transactions == []
    assert first.merkle_root == EMPTY_MERKLE_ROOT
    assert first.hash == first.compute_hash()


def test_new_blockchain_contains_only_genesis() -> None:
    chain = Blockchain()
    assert len(chain.chain) == 1
    assert chain.tip == create_genesis_block()
    assert chain.height == 0
    assert chain.is_chain_valid()


def test_add_block_extends_chain_with_valid_links() -> None:
    chain = Blockchain()
    block_one = _mined_child(chain, timestamp=100)
    chain.add_block(block_one)
    block_two = _mined_child(chain, timestamp=101)
    chain.add_block(block_two)

    assert chain.height == 2
    assert chain.tip is block_two
    assert chain.chain[1].previous_hash == chain.chain[0].hash
    assert chain.chain[2].previous_hash == chain.chain[1].hash
    assert chain.is_chain_valid()


def test_add_block_rejects_wrong_index() -> None:
    chain = Blockchain()
    bad_block = Block(
        index=2,
        previous_hash=chain.tip.hash,
        timestamp=100,
        transactions=[],
    )
    with pytest.raises(ValueError, match="index"):
        chain.add_block(bad_block)
    assert len(chain.chain) == 1


def test_add_block_rejects_wrong_previous_hash() -> None:
    chain = Blockchain()
    bad_block = Block(
        index=1,
        previous_hash="f" * 64,
        timestamp=100,
        transactions=[],
    )
    with pytest.raises(ValueError, match="previous_hash"):
        chain.add_block(bad_block)
    assert len(chain.chain) == 1


def test_add_block_rejects_mismatched_merkle_root() -> None:
    chain = Blockchain()
    block = _mined_child(chain, timestamp=100)
    block.merkle_root = "a" * 64
    with pytest.raises(ValueError, match="merkle_root"):
        chain.add_block(block)
    assert len(chain.chain) == 1


def test_add_block_rejects_mismatched_hash() -> None:
    chain = Blockchain()
    block = _mined_child(chain, timestamp=100)
    block.hash = "b" * 64
    with pytest.raises(ValueError, match="hash"):
        chain.add_block(block)
    assert len(chain.chain) == 1


def test_tampering_with_a_past_transaction_breaks_validation() -> None:
    chain = _sample_chain()
    assert chain.is_chain_valid()

    chain.chain[1].transactions[0].amount = 1_000_000
    assert not chain.is_chain_valid()


def test_rehashing_a_tampered_past_block_still_breaks_the_next_link() -> None:
    chain = _sample_chain()
    tampered = chain.chain[1]
    tampered.transactions[0].amount = 1_000_000
    tampered.merkle_root = tampered.compute_merkle_root()
    tampered.hash = tampered.compute_hash()

    # The tampered block is self-consistent, but block 2 still links to the
    # original hash, so the chain as a whole is rejected.
    assert tampered.hash == tampered.compute_hash()
    assert chain.chain[2].previous_hash != tampered.hash
    assert not chain.is_chain_valid()


def test_tampering_with_a_header_field_breaks_validation() -> None:
    chain = _sample_chain()
    chain.chain[1].timestamp += 1
    assert not chain.is_chain_valid()


def test_tampering_with_the_stored_hash_breaks_validation() -> None:
    chain = _sample_chain()
    chain.chain[-1].hash = "c" * 64
    assert not chain.is_chain_valid()


def test_tampering_with_genesis_breaks_validation() -> None:
    chain = _sample_chain()
    chain.chain[0].timestamp += 1
    assert not chain.is_chain_valid()


def test_empty_chain_is_invalid() -> None:
    chain = Blockchain()
    chain.chain.clear()
    assert not chain.is_chain_valid()


def test_constructor_rejects_an_invalid_chain() -> None:
    chain = _sample_chain()
    chain.chain[1].transactions[0].amount = 1_000_000
    with pytest.raises(ValueError, match="invalid chain"):
        Blockchain(chain.chain)
