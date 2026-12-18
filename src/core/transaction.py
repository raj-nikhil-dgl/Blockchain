"""Transaction model: signed standard transfers and coinbase rewards."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping

from src.core.hashing import canonical_hash, canonical_json
from src.core.wallet import (
    Wallet,
    address_from_public_key,
    is_valid_address,
    verify_signature,
)

COINBASE_SENDER = "COINBASE"
BLOCK_SUBSIDY = 50  # integer coin units awarded per mined block


def _is_plain_int(value: object) -> bool:
    """True for real ints, excluding bool (since bool subclasses int)."""
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass
class Transaction:
    """A standard signed transfer or a coinbase reward transaction.

    ``nonce`` is the sender's account nonce: each confirmed transaction from
    an address increments it, so an old signed transaction cannot be
    replayed and two competing transactions cannot share the same nonce.
    """

    sender: str
    recipient: str
    amount: int
    fee: int = 0
    nonce: int = 0
    timestamp: int = 0
    public_key: str = ""
    signature: str = ""
    is_coinbase: bool = False

    def signing_payload(self) -> dict[str, Any]:
        """Fields covered by the sender's signature (everything but signature).

        Including the sender, public key, amounts, fee, nonce, and timestamp
        means changing any of them after signing invalidates the signature.
        """
        if self.is_coinbase:
            raise ValueError("Coinbase transactions are not signed")
        return {
            "sender": self.sender,
            "recipient": self.recipient,
            "amount": self.amount,
            "fee": self.fee,
            "nonce": self.nonce,
            "timestamp": self.timestamp,
            "public_key": self.public_key,
        }

    def signing_bytes(self) -> bytes:
        """Canonical bytes that the sender signs."""
        return canonical_json(self.signing_payload()).encode("utf-8")

    @property
    def txid(self) -> str:
        """Deterministic hash identifying this exact transaction payload."""
        return canonical_hash(self.to_dict())

    @property
    def tx_id(self) -> str:
        """Alias for ``txid`` using the field spelling in transaction APIs."""
        return self.txid

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable representation of the transaction."""
        return {
            "sender": self.sender,
            "recipient": self.recipient,
            "amount": self.amount,
            "fee": self.fee,
            "nonce": self.nonce,
            "timestamp": self.timestamp,
            "public_key": self.public_key,
            "signature": self.signature,
            "is_coinbase": self.is_coinbase,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Transaction":
        """Rebuild a transaction exactly as received, without re-signing it."""
        return cls(
            sender=data["sender"],
            recipient=data["recipient"],
            amount=data["amount"],
            fee=data["fee"],
            nonce=data["nonce"],
            timestamp=data["timestamp"],
            public_key=data["public_key"],
            signature=data["signature"],
            is_coinbase=data["is_coinbase"],
        )

    @classmethod
    def coinbase(
        cls,
        recipient: str,
        amount: int,
        timestamp: int = 0,
        nonce: int = 0,
    ) -> "Transaction":
        """Create an unsigned coinbase transaction paying ``recipient``."""
        return cls(
            sender=COINBASE_SENDER,
            recipient=recipient,
            amount=amount,
            fee=0,
            nonce=nonce,
            timestamp=timestamp,
            public_key="",
            signature="",
            is_coinbase=True,
        )

    @classmethod
    def create(
        cls,
        wallet: Wallet,
        recipient: str,
        amount: int,
        fee: int = 0,
        nonce: int = 0,
        timestamp: int | None = None,
    ) -> "Transaction":
        """Build and sign a standard transfer from ``wallet``."""
        if timestamp is None:
            timestamp = int(time.time())
        transaction = cls(
            sender=wallet.address,
            recipient=recipient,
            amount=amount,
            fee=fee,
            nonce=nonce,
            timestamp=timestamp,
            public_key=wallet.public_key_hex,
        )
        transaction.sign(wallet)
        return transaction

    def sign(self, wallet: Wallet) -> None:
        """Attach ``wallet``'s public key and signature to this transaction."""
        if self.is_coinbase:
            raise ValueError("Coinbase transactions cannot be signed")
        if self.sender != wallet.address:
            raise ValueError("Wallet address does not match transaction sender")
        if self.public_key and self.public_key != wallet.public_key_hex:
            raise ValueError("Transaction public_key does not match wallet")
        self.public_key = wallet.public_key_hex
        self.signature = wallet.sign(self.signing_bytes())

    def is_valid(self) -> bool:
        """Return True when this transaction passes stateless validation."""
        try:
            if self.is_coinbase:
                validate_coinbase_transaction(self)
            else:
                validate_standard_transaction(self)
            return True
        except (ValueError, TypeError):
            return False


def validate_standard_transaction(tx: Transaction) -> None:
    """Validate a standard (non-coinbase) transaction; raise ValueError if bad.

    Checks are stateless: field types/ranges, address format, key-to-address
    binding, and the ECDSA signature. Balance, nonce ordering, and double
    spends require chain state and are enforced by the blockchain.
    """
    if not isinstance(tx, Transaction):
        raise ValueError("Expected a Transaction")
    if tx.is_coinbase is not False:
        raise ValueError("Coinbase transaction is not a standard transaction")

    if not is_valid_address(tx.sender):
        raise ValueError("Invalid sender address")
    if not is_valid_address(tx.recipient):
        raise ValueError("Invalid recipient address")

    if not _is_plain_int(tx.amount):
        raise ValueError("Transaction amount must be an integer")
    if tx.amount <= 0:
        raise ValueError("Transaction amount must be positive")

    if not _is_plain_int(tx.fee):
        raise ValueError("Transaction fee must be an integer")
    if tx.fee < 0:
        raise ValueError("Transaction fee must not be negative")

    if not _is_plain_int(tx.nonce):
        raise ValueError("Transaction nonce must be an integer")
    if tx.nonce < 0:
        raise ValueError("Transaction nonce must not be negative")

    if not _is_plain_int(tx.timestamp):
        raise ValueError("Transaction timestamp must be an integer")
    if tx.timestamp < 0:
        raise ValueError("Transaction timestamp must not be negative")

    if not isinstance(tx.public_key, str):
        raise ValueError("Transaction public_key must be a string")
    try:
        derived_sender = address_from_public_key(tx.public_key)
    except ValueError as exc:
        raise ValueError("Invalid sender public key") from exc
    if derived_sender != tx.sender:
        raise ValueError("Transaction sender does not match public key")

    if not isinstance(tx.signature, str) or not tx.signature:
        raise ValueError("Transaction signature is missing")
    if not verify_signature(tx.public_key, tx.signing_bytes(), tx.signature):
        raise ValueError("Transaction signature is invalid")


def validate_coinbase_transaction(tx: Transaction) -> None:
    """Validate the stateless shape of a coinbase transaction.

    Why coinbase fields are strict: coinbase is the only transaction allowed
    to create new coins, so it must never carry a fee, a signature, or a
    negative amount. The reward cap against subsidy + fees is checked by the
    blockchain once all included transactions are known.
    """
    if not isinstance(tx, Transaction):
        raise ValueError("Expected a Transaction")
    if tx.is_coinbase is not True:
        raise ValueError("Expected a coinbase transaction")
    if tx.sender != COINBASE_SENDER:
        raise ValueError(f"Coinbase sender must be {COINBASE_SENDER!r}")
    if not is_valid_address(tx.recipient):
        raise ValueError("Invalid coinbase recipient address")

    if not _is_plain_int(tx.amount):
        raise ValueError("Coinbase amount must be an integer")
    if tx.amount <= 0:
        raise ValueError("Coinbase amount must be positive")

    if not _is_plain_int(tx.fee) or tx.fee != 0:
        raise ValueError("Coinbase fee must be zero")
    if not _is_plain_int(tx.nonce) or tx.nonce < 0:
        raise ValueError("Coinbase nonce must be a non-negative integer")
    if not _is_plain_int(tx.timestamp) or tx.timestamp < 0:
        raise ValueError("Coinbase timestamp must be a non-negative integer")
    if tx.signature != "":
        raise ValueError("Coinbase transaction must not have a signature")
    if tx.public_key != "":
        raise ValueError("Coinbase transaction must not have a public key")
