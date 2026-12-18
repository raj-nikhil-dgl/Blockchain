"""Tests for wallets, ECDSA transaction signatures, balances, and the mempool."""

from __future__ import annotations

import hashlib
import json

import pytest

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.hashing import canonical_hash
from src.core.pow import mine_block, target_from_difficulty
from src.core.transaction import (
    BLOCK_SUBSIDY,
    COINBASE_SENDER,
    Transaction,
    validate_coinbase_transaction,
    validate_standard_transaction,
)
from src.crypto.wallet import (
    Wallet,
    address_from_public_key,
    is_valid_address,
    public_key_from_private_key,
    sign_message,
    verify_signature,
)

ALICE = Wallet.from_private_key(f"{1:064x}")
BOB = Wallet.from_private_key(f"{2:064x}")
CAROL = Wallet.from_private_key(f"{3:064x}")
MINER = Wallet.from_private_key(f"{4:064x}")


def _mined_block(
    chain: Blockchain,
    regular_txs: list[Transaction] | None = None,
    timestamp: int = 10,
    miner: str = MINER.address,
    coinbase_amount: int | None = None,
) -> Block:
    """Build and mine a block with a coinbase, optionally over/under-paying it."""
    regular = list(regular_txs) if regular_txs is not None else []
    if coinbase_amount is None:
        coinbase_amount = BLOCK_SUBSIDY + sum(tx.fee for tx in regular)
    coinbase = Transaction.coinbase(
        recipient=miner, amount=coinbase_amount, timestamp=timestamp
    )
    block = Block(
        index=chain.tip.index + 1,
        previous_hash=chain.tip.hash,
        timestamp=timestamp,
        transactions=[coinbase, *regular],
        difficulty=chain.next_difficulty,
    )
    return mine_block(block, target_from_difficulty(block.difficulty))


def _funded_chain(*wallets: Wallet) -> Blockchain:
    """Return a chain where each given wallet mined one 50-unit coinbase."""
    chain = Blockchain()
    for timestamp, wallet in enumerate(wallets, start=1):
        chain.add_block(_mined_block(chain, timestamp=timestamp, miner=wallet.address))
    return chain


def _alice_tx(
    recipient: str = BOB.address,
    amount: int = 10,
    fee: int = 1,
    nonce: int = 0,
    timestamp: int = 10,
) -> Transaction:
    return Transaction.create(
        ALICE,
        recipient,
        amount=amount,
        fee=fee,
        nonce=nonce,
        timestamp=timestamp,
    )


# ---------------------------------------------------------------------------
# Wallet and signature helpers
# ---------------------------------------------------------------------------


def test_generated_wallets_are_unique_and_well_formed() -> None:
    wallet_one = Wallet.generate()
    wallet_two = Wallet.generate()

    assert len(wallet_one.private_key_hex) == 64
    assert len(wallet_one.public_key_hex) == 66
    assert wallet_one.public_key_hex[:2] in ("02", "03")
    assert is_valid_address(wallet_one.address)
    assert wallet_one.address == address_from_public_key(wallet_one.public_key_hex)
    assert (
        wallet_one.address
        == hashlib.sha256(bytes.fromhex(wallet_one.public_key_hex)).hexdigest()
    )
    assert wallet_one.private_key_hex != wallet_two.private_key_hex
    assert wallet_one.public_key_hex != wallet_two.public_key_hex
    assert wallet_one.address != wallet_two.address


def test_wallet_from_private_key_round_trip() -> None:
    restored = Wallet.from_private_key(ALICE.private_key_hex)
    assert restored.private_key_hex == ALICE.private_key_hex
    assert restored.public_key_hex == ALICE.public_key_hex
    assert restored.address == ALICE.address
    assert public_key_from_private_key(ALICE.private_key_hex) == ALICE.public_key_hex


def test_private_key_one_matches_known_secp256k1_generator_key() -> None:
    wallet = Wallet.from_private_key(f"{1:064x}")
    # Compressed SECP256k1 generator point G.
    assert (
        wallet.public_key_hex
        == "0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"
    )
    assert (
        wallet.address
        == hashlib.sha256(bytes.fromhex(wallet.public_key_hex)).hexdigest()
    )


@pytest.mark.parametrize(
    "bad_private_key",
    [
        "",
        "00" * 32,  # zero is not a valid SECP256k1 scalar
        "zz" * 32,
        "01" * 31,
        "01" * 33,
        " 01" * 32,
    ],
)
def test_wallet_rejects_invalid_private_keys(bad_private_key: str) -> None:
    with pytest.raises(ValueError):
        Wallet.from_private_key(bad_private_key)


def test_sign_and_verify_helpers_round_trip() -> None:
    message = b"pychain transaction payload"
    signature = ALICE.sign(message)

    assert len(signature) == 128
    assert verify_signature(ALICE.public_key_hex, message, signature) is True
    assert ALICE.verify(message, signature) is True
    assert sign_message(ALICE.private_key_hex, message) == signature  # deterministic

    assert verify_signature(BOB.public_key_hex, message, signature) is False
    assert verify_signature(ALICE.public_key_hex, message + b"!", signature) is False
    assert verify_signature(ALICE.public_key_hex, message, "00" * 64) is False
    assert verify_signature(ALICE.public_key_hex, message, signature[:-2]) is False
    assert verify_signature("not-a-key", message, signature) is False
    assert verify_signature(ALICE.public_key_hex, message, "zz" * 64) is False


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("a" * 64, True),
        ("0123456789abcdef" * 4, True),
        ("A" * 64, False),
        ("a" * 63, False),
        ("a" * 65, False),
        ("g" * 64, False),
        ("", False),
        (None, False),
    ],
)
def test_is_valid_address(address: object, expected: bool) -> None:
    assert is_valid_address(address) is expected


# ---------------------------------------------------------------------------
# Transaction model and stateless validation
# ---------------------------------------------------------------------------


def test_transaction_creation_signs_and_validates() -> None:
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=1000)

    assert tx.sender == ALICE.address
    assert tx.recipient == BOB.address
    assert tx.public_key == ALICE.public_key_hex
    assert len(tx.signature) == 128
    assert tx.is_coinbase is False
    validate_standard_transaction(tx)
    assert tx.is_valid() is True

    # RFC6979 deterministic signatures make identical transactions identical.
    tx_again = _alice_tx(amount=10, fee=2, nonce=0, timestamp=1000)
    assert tx_again.signature == tx.signature
    assert tx_again.txid == tx.txid
    assert len(tx.txid) == 64


def test_transaction_dict_round_trip_and_tamper_detection() -> None:
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=1000)
    data = json.loads(json.dumps(tx.to_dict()))
    restored = Transaction.from_dict(data)

    assert restored == tx
    assert tx.txid == canonical_hash(tx.to_dict())

    # Changing a signed field changes the txid and breaks the signature.
    tx.amount += 1
    assert tx.txid != restored.txid
    assert tx.is_valid() is False


@pytest.mark.parametrize(
    "field",
    ["sender", "recipient", "amount", "fee", "nonce", "timestamp", "public_key"],
)
def test_signature_covers_every_signed_field(field: str) -> None:
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=1000)
    tampered = Transaction.from_dict(tx.to_dict())

    if field == "sender":
        tampered.sender = BOB.address
    elif field == "recipient":
        tampered.recipient = CAROL.address
    elif field == "amount":
        tampered.amount += 1
    elif field == "fee":
        tampered.fee += 1
    elif field == "nonce":
        tampered.nonce += 1
    elif field == "timestamp":
        tampered.timestamp += 1
    elif field == "public_key":
        tampered.public_key = BOB.public_key_hex

    with pytest.raises(ValueError):
        validate_standard_transaction(tampered)


@pytest.mark.parametrize("amount", [0, -1, -100])
def test_standard_transaction_rejects_zero_or_negative_amount(amount: int) -> None:
    tx = _alice_tx(amount=amount)
    with pytest.raises(ValueError, match="positive"):
        validate_standard_transaction(tx)


@pytest.mark.parametrize("amount", [1.5, "10", True, None])
def test_standard_transaction_rejects_non_integer_amount(amount: object) -> None:
    tx = Transaction.create(ALICE, BOB.address, amount=amount, timestamp=10)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="integer"):
        validate_standard_transaction(tx)


def test_standard_transaction_rejects_negative_fee_nonce_and_timestamp() -> None:
    with pytest.raises(ValueError, match="fee"):
        validate_standard_transaction(_alice_tx(fee=-1))
    with pytest.raises(ValueError, match="nonce"):
        validate_standard_transaction(_alice_tx(nonce=-1))
    with pytest.raises(ValueError, match="timestamp"):
        validate_standard_transaction(_alice_tx(timestamp=-1))


def test_standard_transaction_rejects_invalid_addresses() -> None:
    with pytest.raises(ValueError, match="sender"):
        validate_standard_transaction(_alice_tx_with_sender("not-an-address"))
    with pytest.raises(ValueError, match="recipient"):
        validate_standard_transaction(_alice_tx(recipient="not-an-address"))


def _alice_tx_with_sender(sender: str) -> Transaction:
    tx = _alice_tx()
    tx.sender = sender
    return tx


def test_standard_transaction_rejects_signature_and_key_problems() -> None:
    tx = _alice_tx()

    missing_sig = Transaction.from_dict(tx.to_dict())
    missing_sig.signature = ""
    with pytest.raises(ValueError, match="signature"):
        validate_standard_transaction(missing_sig)

    bad_sig = Transaction.from_dict(tx.to_dict())
    bad_sig.signature = "00" * 64
    with pytest.raises(ValueError, match="signature"):
        validate_standard_transaction(bad_sig)

    wrong_key = Transaction.from_dict(tx.to_dict())
    wrong_key.public_key = BOB.public_key_hex
    with pytest.raises(ValueError, match="does not match public key"):
        validate_standard_transaction(wrong_key)

    malformed_key = Transaction.from_dict(tx.to_dict())
    malformed_key.public_key = "00" * 33
    with pytest.raises(ValueError, match="public key"):
        validate_standard_transaction(malformed_key)


def test_coinbase_creation_and_validation() -> None:
    coinbase = Transaction.coinbase(
        recipient=ALICE.address, amount=BLOCK_SUBSIDY, timestamp=100
    )
    validate_coinbase_transaction(coinbase)
    assert coinbase.is_valid() is True
    assert coinbase.is_coinbase is True
    assert coinbase.sender == COINBASE_SENDER
    assert coinbase.fee == 0
    assert coinbase.signature == ""
    assert coinbase.public_key == ""
    assert len(coinbase.txid) == 64

    with pytest.raises(ValueError, match="standard"):
        validate_standard_transaction(coinbase)


def test_coinbase_rejects_invalid_fields() -> None:
    base = Transaction.coinbase(ALICE.address, BLOCK_SUBSIDY, timestamp=100)

    def mutated(**changes: object) -> Transaction:
        tx = Transaction.from_dict(base.to_dict())
        for key, value in changes.items():
            setattr(tx, key, value)
        return tx

    bad_cases = [
        (mutated(amount=0), "positive"),
        (mutated(amount=-5), "positive"),
        (mutated(fee=1), "fee"),
        (mutated(nonce=-1), "nonce"),
        (mutated(timestamp=-1), "timestamp"),
        (mutated(signature="ab" * 64), "signature"),
        (mutated(public_key=ALICE.public_key_hex), "public key"),
        (mutated(sender=ALICE.address), "sender"),
        (mutated(recipient="not-an-address"), "recipient"),
    ]
    for bad_tx, match in bad_cases:
        with pytest.raises(ValueError, match=match):
            validate_coinbase_transaction(bad_tx)

    not_coinbase = mutated(is_coinbase=False)
    with pytest.raises(ValueError, match="coinbase"):
        validate_coinbase_transaction(not_coinbase)


# ---------------------------------------------------------------------------
# Balances and block state validation
# ---------------------------------------------------------------------------


def test_coinbase_credits_miner_and_balance_queries() -> None:
    chain = Blockchain()
    assert chain.balance(ALICE.address) == 0
    assert chain.get_nonce(ALICE.address) == 0

    chain.add_block(_mined_block(chain, timestamp=1, miner=ALICE.address))

    assert chain.balance(ALICE.address) == BLOCK_SUBSIDY
    assert chain.balance(BOB.address) == 0
    assert chain.get_nonce(ALICE.address) == 0
    assert chain.is_chain_valid()

    with pytest.raises(ValueError, match="address"):
        chain.balance("not-an-address")
    with pytest.raises(ValueError, match="address"):
        chain.get_nonce("not-an-address")


def test_signed_transfer_updates_balances_nonce_and_mempool() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=10)

    txid = chain.submit_transaction(tx)
    assert txid == tx.txid
    assert chain.mempool == [tx]

    # Pending transactions do not change confirmed balances yet.
    assert chain.balance(ALICE.address) == 50
    assert chain.balance(BOB.address) == 0

    chain.add_block(_mined_block(chain, [tx], timestamp=20, miner=CAROL.address))

    assert chain.balance(ALICE.address) == 50 - 10 - 2
    assert chain.balance(BOB.address) == 10
    assert chain.balance(CAROL.address) == BLOCK_SUBSIDY + 2
    assert chain.get_nonce(ALICE.address) == 1
    assert chain.mempool == []
    assert chain.is_chain_valid()


def test_mempool_rejects_coinbase_and_unsigned_transactions() -> None:
    chain = _funded_chain(ALICE)
    coinbase = Transaction.coinbase(ALICE.address, BLOCK_SUBSIDY, timestamp=1)
    with pytest.raises(ValueError, match="mempool"):
        chain.submit_transaction(coinbase)

    unsigned = Transaction(
        sender=ALICE.address,
        recipient=BOB.address,
        amount=10,
        fee=1,
        nonce=0,
        timestamp=10,
        public_key=ALICE.public_key_hex,
    )
    with pytest.raises(ValueError, match="signature"):
        chain.submit_transaction(unsigned)
    assert chain.mempool == []


def test_mempool_rejects_invalid_signature() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx()
    tx.amount = 999  # signed payload is now stale
    with pytest.raises(ValueError, match="signature"):
        chain.submit_transaction(tx)
    assert chain.mempool == []


def test_mempool_rejects_insufficient_balance() -> None:
    chain = _funded_chain(ALICE)

    too_much = _alice_tx(amount=40, fee=20)  # needs 60, has 50
    with pytest.raises(ValueError, match="Insufficient balance"):
        chain.submit_transaction(too_much)

    from_unfunded = Transaction.create(
        BOB, CAROL.address, amount=1, fee=0, nonce=0, timestamp=10
    )
    with pytest.raises(ValueError, match="Insufficient balance"):
        chain.submit_transaction(from_unfunded)

    assert chain.mempool == []


def test_mempool_rejects_double_spend_with_same_nonce() -> None:
    chain = _funded_chain(ALICE)
    first = _alice_tx(recipient=BOB.address, amount=10, fee=1, nonce=0, timestamp=10)
    competing = _alice_tx(
        recipient=CAROL.address, amount=20, fee=2, nonce=0, timestamp=11
    )

    chain.submit_transaction(first)
    with pytest.raises(ValueError, match="nonce"):
        chain.submit_transaction(competing)

    assert [tx.txid for tx in chain.mempool] == [first.txid]


def test_mempool_rejects_overspending_across_pending_transactions() -> None:
    chain = _funded_chain(ALICE)
    first = _alice_tx(amount=30, fee=5, nonce=0, timestamp=10)
    overspend = _alice_tx(amount=20, fee=0, nonce=1, timestamp=11)

    chain.submit_transaction(first)
    with pytest.raises(ValueError, match="Insufficient balance"):
        chain.submit_transaction(overspend)

    # Exactly the remaining 15 units is allowed with the next nonce.
    exact = _alice_tx(amount=15, fee=0, nonce=1, timestamp=12)
    chain.submit_transaction(exact)
    assert [tx.txid for tx in chain.mempool] == [first.txid, exact.txid]


def test_mempool_rejects_replayed_transactions() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=1, nonce=0, timestamp=10)

    chain.submit_transaction(tx)
    with pytest.raises(ValueError, match="replay"):
        chain.submit_transaction(tx)  # duplicate while still pending

    chain.add_block(_mined_block(chain, [tx], timestamp=20))
    with pytest.raises(ValueError, match="replay"):
        chain.submit_transaction(tx)  # replay after confirmation

    # A fresh, validly signed transaction reusing a confirmed nonce also fails.
    old_nonce = _alice_tx(amount=5, fee=1, nonce=0, timestamp=11)
    with pytest.raises(ValueError, match="nonce"):
        chain.submit_transaction(old_nonce)


def test_mempool_accepts_sequential_nonces_from_one_sender() -> None:
    chain = _funded_chain(ALICE)
    tx0 = _alice_tx(amount=10, fee=2, nonce=0, timestamp=10)
    tx1 = _alice_tx(amount=5, fee=1, nonce=1, timestamp=11)

    chain.submit_transaction(tx0)
    chain.submit_transaction(tx1)

    gap = _alice_tx(amount=5, fee=0, nonce=3, timestamp=12)
    with pytest.raises(ValueError, match="nonce"):
        chain.submit_transaction(gap)

    assert [tx.txid for tx in chain.mempool] == [tx0.txid, tx1.txid]


def test_block_with_inflated_coinbase_reward_is_rejected() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=10)

    # Allowed reward is 50 + 2 = 52; claim 53.
    inflated = _mined_block(
        chain,
        [tx],
        timestamp=20,
        coinbase_amount=BLOCK_SUBSIDY + 3,
    )
    with pytest.raises(ValueError, match="Coinbase reward"):
        chain.add_block(inflated)

    assert chain.height == 1
    assert chain.balance(ALICE.address) == 50
    assert chain.balance(BOB.address) == 0


def test_block_missing_coinbase_or_with_extra_coinbase_is_rejected() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=1, nonce=0, timestamp=10)

    missing_coinbase = Block(
        index=chain.tip.index + 1,
        previous_hash=chain.tip.hash,
        timestamp=20,
        transactions=[tx],
        difficulty=chain.next_difficulty,
    )
    mine_block(missing_coinbase, target_from_difficulty(missing_coinbase.difficulty))
    with pytest.raises(ValueError, match="coinbase"):
        chain.add_block(missing_coinbase)

    first_coinbase = Transaction.coinbase(MINER.address, BLOCK_SUBSIDY, timestamp=20)
    second_coinbase = Transaction.coinbase(BOB.address, BLOCK_SUBSIDY, timestamp=21)
    extra_coinbase = Block(
        index=chain.tip.index + 1,
        previous_hash=chain.tip.hash,
        timestamp=20,
        transactions=[first_coinbase, second_coinbase],
        difficulty=chain.next_difficulty,
    )
    mine_block(extra_coinbase, target_from_difficulty(extra_coinbase.difficulty))
    with pytest.raises(ValueError, match="coinbase"):
        chain.add_block(extra_coinbase)

    assert chain.height == 1


def test_block_with_invalid_transaction_signature_is_rejected() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=1, nonce=0, timestamp=10)
    tx.amount = 20  # signature no longer matches

    block = _mined_block(chain, [tx], timestamp=20)
    with pytest.raises(ValueError, match="signature"):
        chain.add_block(block)
    assert chain.height == 1


def test_block_with_insufficient_sender_balance_is_rejected() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=100, fee=0, nonce=0, timestamp=10)  # has only 50

    block = _mined_block(chain, [tx], timestamp=20)
    with pytest.raises(ValueError, match="Insufficient balance"):
        chain.add_block(block)
    assert chain.height == 1


def test_block_with_stale_nonce_is_rejected() -> None:
    chain = _funded_chain(ALICE)
    first = _alice_tx(amount=10, fee=1, nonce=0, timestamp=10)
    chain.add_block(_mined_block(chain, [first], timestamp=20))

    # Same nonce again (valid signature, sufficient balance) = replay/double-spend.
    replay = _alice_tx(recipient=CAROL.address, amount=10, fee=1, nonce=0, timestamp=21)
    block = _mined_block(chain, [replay], timestamp=30)
    with pytest.raises(ValueError, match="nonce"):
        chain.add_block(block)
    assert chain.height == 2


# ---------------------------------------------------------------------------
# Fee prioritisation and candidate blocks
# ---------------------------------------------------------------------------


def test_mempool_selection_prefers_higher_fees() -> None:
    chain = _funded_chain(ALICE, BOB, CAROL)
    low = Transaction.create(ALICE, CAROL.address, 5, fee=1, nonce=0, timestamp=10)
    high = Transaction.create(BOB, CAROL.address, 5, fee=5, nonce=0, timestamp=11)
    medium = Transaction.create(CAROL, ALICE.address, 5, fee=3, nonce=0, timestamp=12)
    for tx in (low, high, medium):
        chain.submit_transaction(tx)

    assert [tx.txid for tx in chain.select_mempool_transactions()] == [
        high.txid,
        medium.txid,
        low.txid,
    ]
    assert [
        tx.txid for tx in chain.select_mempool_transactions(max_transactions=2)
    ] == [high.txid, medium.txid]
    assert chain.select_mempool_transactions(max_transactions=0) == []


def test_mempool_selection_preserves_nonce_order_within_a_sender() -> None:
    chain = _funded_chain(ALICE)
    tx0 = _alice_tx(amount=5, fee=1, nonce=0, timestamp=10)
    tx1 = _alice_tx(amount=5, fee=20, nonce=1, timestamp=11)
    chain.submit_transaction(tx0)
    chain.submit_transaction(tx1)

    # Nonce 1 cannot be included before nonce 0, even though its fee is higher.
    assert [tx.txid for tx in chain.select_mempool_transactions()] == [
        tx0.txid,
        tx1.txid,
    ]
    assert [
        tx.txid for tx in chain.select_mempool_transactions(max_transactions=1)
    ] == [tx0.txid]


@pytest.mark.parametrize("bad_limit", [-1, 1.5, "1", True])
def test_mempool_selection_rejects_invalid_limit(bad_limit: object) -> None:
    chain = _funded_chain(ALICE)
    with pytest.raises(ValueError):
        chain.select_mempool_transactions(max_transactions=bad_limit)  # type: ignore[arg-type]


def test_create_candidate_block_uses_coinbase_and_highest_fee_transactions() -> None:
    chain = _funded_chain(ALICE, BOB, CAROL)
    low = Transaction.create(ALICE, CAROL.address, 5, fee=1, nonce=0, timestamp=10)
    high = Transaction.create(BOB, CAROL.address, 6, fee=5, nonce=0, timestamp=11)
    medium = Transaction.create(CAROL, ALICE.address, 7, fee=3, nonce=0, timestamp=12)
    for tx in (low, high, medium):
        chain.submit_transaction(tx)

    candidate = chain.create_candidate_block(
        MINER.address, timestamp=100, max_transactions=2
    )

    assert candidate.index == chain.tip.index + 1
    assert candidate.previous_hash == chain.tip.hash
    assert candidate.timestamp == 100
    assert candidate.difficulty == chain.next_difficulty
    assert len(candidate.transactions) == 3

    coinbase = candidate.transactions[0]
    assert coinbase.is_coinbase is True
    assert coinbase.recipient == MINER.address
    assert coinbase.amount == BLOCK_SUBSIDY + 5 + 3  # subsidy + high fee + medium fee
    assert coinbase.timestamp == 100
    assert [tx.txid for tx in candidate.transactions[1:]] == [high.txid, medium.txid]

    mine_block(candidate, target_from_difficulty(candidate.difficulty))
    chain.add_block(candidate)

    assert chain.is_chain_valid()
    assert [tx.txid for tx in chain.mempool] == [low.txid]
    assert chain.balance(ALICE.address) == 57  # 50 + 7 received; low still pending
    assert chain.balance(BOB.address) == 39  # 50 - 6 - 5 fee
    assert chain.balance(CAROL.address) == 46  # 50 + 6 - 7 - 3 fee
    assert chain.balance(MINER.address) == 58  # 50 subsidy + 8 fees
    assert chain.get_nonce(ALICE.address) == 0
    assert chain.get_nonce(BOB.address) == 1
    assert chain.get_nonce(CAROL.address) == 1


def test_create_candidate_block_validates_inputs_and_exposes_reward() -> None:
    chain = _funded_chain(ALICE)

    with pytest.raises(ValueError, match="miner"):
        chain.create_candidate_block("not-an-address")
    with pytest.raises(ValueError, match="timestamp"):
        chain.create_candidate_block(MINER.address, timestamp=-1)

    empty_candidate = chain.create_candidate_block(MINER.address, timestamp=50)
    assert len(empty_candidate.transactions) == 1
    assert empty_candidate.transactions[0].amount == BLOCK_SUBSIDY


def test_is_chain_valid_rejects_remined_tip_with_unaffordable_transaction() -> None:
    chain = _funded_chain(ALICE)
    tx = _alice_tx(amount=10, fee=2, nonce=0, timestamp=10)
    chain.add_block(_mined_block(chain, [tx], timestamp=20))
    assert chain.is_chain_valid()

    # Replace the transfer at the tip with a correctly signed transaction that
    # the sender cannot afford, then recompute everything and re-mine.
    tip = chain.chain[-1]
    unaffordable = _alice_tx(amount=100, fee=2, nonce=0, timestamp=10)
    tip.transactions[1] = unaffordable
    tip.merkle_root = tip.compute_merkle_root()
    tip.hash = tip.compute_hash()
    mine_block(tip, target_from_difficulty(tip.difficulty))

    assert chain.is_chain_valid() is False
