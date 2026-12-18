"""Focused tests for core wallet exports and the standalone mempool."""

from __future__ import annotations

import pytest

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.mempool import Mempool
from src.core.pow import mine_block, target_from_difficulty
from src.core.transaction import BLOCK_SUBSIDY, Transaction
from src.core.wallet import Wallet, verify_signature

SENDER = Wallet.from_private_key(f"{1:064x}")
RECIPIENT = Wallet.from_private_key(f"{2:064x}")
MINER = Wallet.from_private_key(f"{3:064x}")


def _transaction(
    *,
    recipient: str = RECIPIENT.address,
    amount: int = 10,
    fee: int = 1,
    nonce: int = 0,
    timestamp: int = 100,
) -> Transaction:
    return Transaction.create(
        SENDER,
        recipient,
        amount=amount,
        fee=fee,
        nonce=nonce,
        timestamp=timestamp,
    )


def _funded_chain() -> Blockchain:
    chain = Blockchain()
    reward = Transaction.coinbase(
        recipient=SENDER.address,
        amount=BLOCK_SUBSIDY,
        timestamp=1,
    )
    block = Block(
        index=1,
        previous_hash=chain.tip.hash,
        timestamp=1,
        transactions=[reward],
        difficulty=chain.next_difficulty,
    )
    mine_block(block, target_from_difficulty(block.difficulty))
    chain.add_block(block)
    return chain


def test_core_wallet_signs_and_verifies_messages() -> None:
    message = b"authorized transfer"
    signature = SENDER.sign(message)

    assert verify_signature(SENDER.public_key_hex, message, signature)
    assert not verify_signature(RECIPIENT.public_key_hex, message, signature)
    assert not verify_signature(SENDER.public_key_hex, message + b"!", signature)


def test_transaction_id_alias_and_signed_field_tampering() -> None:
    tx = _transaction()
    original_txid = tx.tx_id
    assert tx.tx_id == tx.txid
    assert tx.is_valid()

    tx.amount += 1

    assert tx.tx_id != original_txid
    assert not tx.is_valid()


def test_mempool_validates_duplicate_and_double_spend_entries() -> None:
    pool = Mempool()
    first = _transaction(amount=10, nonce=0)
    pool.add_transaction(
        first,
        balances={SENDER.address: 50},
        nonces={SENDER.address: 0},
    )

    with pytest.raises(ValueError, match="already exists"):
        pool.add_transaction(
            first,
            balances={SENDER.address: 50},
            nonces={SENDER.address: 0},
        )

    competing = _transaction(
        recipient=MINER.address,
        amount=20,
        nonce=0,
        timestamp=101,
    )
    with pytest.raises(ValueError, match="nonce"):
        pool.add_transaction(
            competing,
            balances={SENDER.address: 50},
            nonces={SENDER.address: 0},
        )
    assert [tx.txid for tx in pool.transactions] == [first.txid]


def test_mempool_rejects_insufficient_confirmed_and_pending_balance() -> None:
    pool = Mempool()
    too_large = _transaction(amount=50, fee=1)
    with pytest.raises(ValueError, match="Insufficient balance"):
        pool.add_transaction(
            too_large,
            balances={SENDER.address: 50},
            nonces={SENDER.address: 0},
        )

    first = _transaction(amount=40, fee=5, nonce=0)
    pool.add_transaction(
        first,
        balances={SENDER.address: 50},
        nonces={SENDER.address: 0},
    )
    second = _transaction(amount=5, fee=1, nonce=1, timestamp=101)
    with pytest.raises(ValueError, match="Insufficient balance"):
        pool.add_transaction(
            second,
            balances={SENDER.address: 50},
            nonces={SENDER.address: 0},
        )


def test_blockchain_delegates_to_mempool_and_confirms_balance_updates() -> None:
    chain = _funded_chain()
    tx = _transaction(amount=10, fee=2)

    chain.submit_transaction(tx)
    assert chain.balance(SENDER.address) == BLOCK_SUBSIDY
    assert chain.mempool == [tx]

    candidate = chain.create_candidate_block(MINER.address, timestamp=2)
    mine_block(candidate, target_from_difficulty(candidate.difficulty))
    chain.add_block(candidate)

    assert chain.balance(SENDER.address) == BLOCK_SUBSIDY - 12
    assert chain.balance(RECIPIENT.address) == 10
    assert chain.balance(MINER.address) == BLOCK_SUBSIDY + 2
    assert chain.mempool == []
