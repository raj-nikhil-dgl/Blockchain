"""SECP256k1 wallets, address derivation, and ECDSA sign/verify helpers.

An address is the SHA-256 digest of the wallet's compressed public key. A
standard transaction carries its sender's public key so any node can verify
the signature and confirm that the key hashes to the claimed sender address.
"""

from __future__ import annotations

import hashlib

from ecdsa import BadSignatureError, SECP256k1, SigningKey, VerifyingKey
from ecdsa.errors import MalformedPointError
from ecdsa.util import sigdecode_string, sigencode_string

from src.core.hashing import sha256_hex

PRIVATE_KEY_BYTES = 32
PUBLIC_KEY_BYTES = 33  # compressed SECP256k1 point
SIGNATURE_BYTES = 64  # raw r || s

_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_LOWER_HEX = frozenset("0123456789abcdef")


def _decode_hex_exact(value: object, length: int, field_name: str) -> bytes:
    """Decode a hex string that must be exactly ``length`` bytes long."""
    if (
        not isinstance(value, str)
        or len(value) != length * 2
        or any(char not in _HEX_CHARS for char in value)
    ):
        raise ValueError(f"{field_name} must be {length * 2} hex characters")
    return bytes.fromhex(value)


def is_valid_address(address: object) -> bool:
    """Return True for a 64-character lowercase hex address."""
    return (
        isinstance(address, str)
        and len(address) == 64
        and all(char in _LOWER_HEX for char in address)
    )


def _signing_key_from_hex(private_key_hex: str) -> SigningKey:
    raw = _decode_hex_exact(private_key_hex, PRIVATE_KEY_BYTES, "private key")
    try:
        return SigningKey.from_string(raw, curve=SECP256k1, hashfunc=hashlib.sha256)
    except (ValueError, MalformedPointError) as exc:
        raise ValueError("Invalid SECP256k1 private key") from exc


def _verifying_key_from_hex(public_key_hex: str) -> VerifyingKey:
    raw = _decode_hex_exact(public_key_hex, PUBLIC_KEY_BYTES, "public key")
    if raw[0] not in (2, 3):
        raise ValueError("public key must be compressed (prefix 02 or 03)")
    try:
        return VerifyingKey.from_string(
            raw, curve=SECP256k1, hashfunc=hashlib.sha256
        )
    except (ValueError, MalformedPointError) as exc:
        raise ValueError("Invalid SECP256k1 public key") from exc


def public_key_from_private_key(private_key_hex: str) -> str:
    """Derive the compressed hex public key for a private key."""
    signing_key = _signing_key_from_hex(private_key_hex)
    return signing_key.verifying_key.to_string("compressed").hex()


def address_from_public_key(public_key_hex: str) -> str:
    """Return the hex address: SHA-256 of the compressed public key bytes."""
    # Validate that the bytes decode to a real point on SECP256k1.
    _verifying_key_from_hex(public_key_hex)
    return sha256_hex(bytes.fromhex(public_key_hex))


def sign_message(private_key_hex: str, message: bytes) -> str:
    """Sign ``message`` with RFC6979 deterministic ECDSA; return hex signature."""
    if not isinstance(message, (bytes, bytearray)):
        raise TypeError("message must be bytes")
    signing_key = _signing_key_from_hex(private_key_hex)
    signature = signing_key.sign_deterministic(
        bytes(message), hashfunc=hashlib.sha256, sigencode=sigencode_string
    )
    return signature.hex()


def verify_signature(public_key_hex: str, message: bytes, signature_hex: str) -> bool:
    """Return True only when ``signature_hex`` is valid for key and message.

    Malformed keys, signatures, or field types return False instead of
    raising, so peer-supplied data can never crash validation.
    """
    if not isinstance(message, (bytes, bytearray)):
        return False
    try:
        verifying_key = _verifying_key_from_hex(public_key_hex)
        signature = _decode_hex_exact(signature_hex, SIGNATURE_BYTES, "signature")
        return bool(
            verifying_key.verify(
                signature,
                bytes(message),
                hashfunc=hashlib.sha256,
                sigdecode=sigdecode_string,
            )
        )
    except (ValueError, TypeError, BadSignatureError, MalformedPointError):
        return False


class Wallet:
    """An SECP256k1 keypair and the address derived from its public key."""

    def __init__(self, signing_key: SigningKey) -> None:
        if not isinstance(signing_key, SigningKey):
            raise TypeError("Wallet requires an ecdsa SigningKey")
        self._signing_key = signing_key

    @classmethod
    def generate(cls) -> "Wallet":
        """Create a wallet with a fresh cryptographically random private key."""
        return cls(SigningKey.generate(curve=SECP256k1))

    @classmethod
    def from_private_key(cls, private_key_hex: str) -> "Wallet":
        """Restore a wallet from its 32-byte hex private key."""
        return cls(_signing_key_from_hex(private_key_hex))

    @property
    def private_key_hex(self) -> str:
        return self._signing_key.to_string().hex()

    @property
    def public_key_hex(self) -> str:
        """Compressed (33-byte) SECP256k1 public key as hex."""
        return self._signing_key.verifying_key.to_string("compressed").hex()

    @property
    def address(self) -> str:
        """Hex address derived as SHA-256 of the compressed public key."""
        return address_from_public_key(self.public_key_hex)

    def sign(self, message: bytes) -> str:
        """Sign ``message`` and return the hex-encoded signature."""
        if not isinstance(message, (bytes, bytearray)):
            raise TypeError("message must be bytes")
        signature = self._signing_key.sign_deterministic(
            bytes(message), hashfunc=hashlib.sha256, sigencode=sigencode_string
        )
        return signature.hex()

    def verify(self, message: bytes, signature_hex: str) -> bool:
        """Verify a signature against this wallet's public key."""
        return verify_signature(self.public_key_hex, message, signature_hex)

    def __repr__(self) -> str:
        # Never include private key material in string representations.
        return f"Wallet(address={self.address})"
