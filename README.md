# Proof-of-Work Blockchain

A small educational blockchain implemented in Python to make the core data
structures and validation rules easy to inspect. The project currently covers
the chain and Proof-of-Work foundations, signed transactions and a
balance-aware mempool, plus an HTTP peer-to-peer node with cumulative-work
consensus.

> This is a learning project, not production-ready financial software. Do not
> use real funds or store valuable private keys in it.

## Implemented

- Deterministic JSON serialization, SHA-256 hashing, and transaction Merkle
  roots.
- A canonical genesis block, linked block headers, and chain integrity checks.
- Numeric Proof-of-Work targets, nonce mining, periodic difficulty adjustment,
  and cumulative-work calculation.
- SECP256k1 wallet keys, SHA-256-derived addresses, and deterministic ECDSA
  message signatures.
- Signed transactions with fees, timestamps, account nonces, and tamper
  detection.
- Coinbase rewards capped at the block subsidy plus included transaction fees.
- Confirmed balances and a mempool that rejects invalid signatures, replays,
  duplicate entries, nonce conflicts, and overspending.
- Fee-prioritized transaction selection while preserving each sender's nonce
  order.
- FastAPI node endpoints for status, balances, chain and mempool inspection,
  signed transaction submission, mining, peer registration, block receipt,
  and consensus resolution.
- Best-effort HTTP gossip of transactions and blocks across registered peers
  with short timeouts so offline peers do not stop local operations.
- Fully validated fork resolution choosing the chain with the greatest
  cumulative Proof-of-Work, not merely the most blocks.

## Architecture

```mermaid
flowchart LR
    Wallet[SECP256k1 wallet] -->|signs| Transaction[Signed transaction]
    Transaction -->|validated against balance and nonce| Mempool[Pending transaction pool]
    Mempool -->|fee-prioritized selection| Block[Block and Merkle root]
    Block -->|numeric Proof-of-Work| Chain[Validated blockchain]
    Chain -->|confirmed balances and nonces| Mempool
```

The wallet implementation lives in `src/crypto/wallet.py`; `src/core/wallet.py`
provides a core-package import path for the same wallet API.

## Requirements and tests

Use Python 3.11 or newer. From the repository root:

```powershell
python -m pip install -r requirements.txt
pytest -v
```

The tests cover deterministic hashing and blocks, numeric PoW and difficulty
adjustment, signatures and tampering, balances, coinbase validation, mempool
behavior, node API endpoints, peer registration, gossip broadcasting, and
fork resolution across both mocked and live multi-node test servers.

## Example: sign and validate a transaction

```python
from src.core.transaction import Transaction, validate_standard_transaction
from src.core.wallet import Wallet

sender = Wallet.generate()
recipient = Wallet.generate()

transaction = Transaction.create(
    sender,
    recipient.address,
    amount=5,
    fee=1,
    nonce=0,
)

validate_standard_transaction(transaction)
print(transaction.tx_id)
```

Submitting a transaction to `Blockchain` also checks its confirmed balance and
next account nonce. A chain starts with no spendable funds; a wallet must first
receive a valid coinbase reward before it can submit a transfer.

## Current scope

Persistent node storage, a CLI, and Docker multi-node setup are not implemented
yet. See [AGENTS.md](./AGENTS.md) for the phase-by-phase project scope.
