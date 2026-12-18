# Proof-of-Work Blockchain

A small educational blockchain implemented in Python to make the core data
structures, validation rules, and peer-to-peer consensus easy to inspect. It
uses real SECP256k1/ECDSA signatures and SHA-256 Proof-of-Work without relying
on any blockchain SDK.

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
- An `argparse` CLI client and a three-node Docker Compose network.

## Architecture

```mermaid
flowchart LR
    subgraph Client["Client"]
        CLI["src/cli/main.py<br/>argparse CLI"]
        CURL["curl / HTTP client"]
    end

    subgraph Network["src/network"]
        API["node.py<br/>FastAPI routes + Node state"]
        SYNC["sync.py<br/>httpx gossip + chain fetch"]
        CONSENSUS["select_best_chain()<br/>greatest cumulative work"]
        PEERS["Registered peer nodes"]
    end

    subgraph Core["src/core"]
        CHAIN["blockchain.py<br/>chain state + validation"]
        MEMPOOL["mempool.py<br/>pending transactions"]
        BLOCK["block.py<br/>header + Merkle root"]
        POW["pow.py<br/>targets + difficulty + work"]
        TX["transaction.py<br/>signed transfers + coinbase"]
        HASH["hashing.py<br/>canonical JSON + SHA-256"]
    end

    subgraph Crypto["src/crypto"]
        WALLET["wallet.py<br/>SECP256k1 + ECDSA"]
    end

    CLI -->|"HTTP JSON"| API
    CURL -->|"HTTP JSON"| API
    API --> CHAIN
    API --> MEMPOOL
    API --> CONSENSUS
    API --> SYNC
    CONSENSUS --> SYNC
    SYNC <-->|"POST /transactions, /blocks<br/>GET /chain"| PEERS
    CHAIN --> BLOCK
    CHAIN --> POW
    CHAIN --> MEMPOOL
    CHAIN --> TX
    BLOCK --> HASH
    POW --> BLOCK
    TX --> HASH
    TX --> WALLET
```

### Module overview

- **`src/core/`** — protocol primitives and state:
  - `hashing.py`: canonical JSON, SHA-256, and Merkle roots.
  - `block.py`: block headers, deterministic hashing, JSON round-trips.
  - `pow.py`: numeric targets, mining, difficulty adjustment, cumulative work.
  - `transaction.py`: signed standard transactions and coinbase transactions.
  - `mempool.py`: pending transactions and unconfirmed spending state.
  - `blockchain.py`: genesis, chain validation, balances/nonces, candidate
    blocks, and mempool integration.
  - `wallet.py`: re-export facade for the wallet API; the implementation lives
    in `src/crypto/wallet.py`.
- **`src/crypto/wallet.py`** — SECP256k1 keypair generation, compressed public
  keys, SHA-256 addresses, deterministic RFC6979 ECDSA signing, and verification.
- **`src/network/`** — the P2P node:
  - `node.py`: FastAPI app, thread-safe `Node`, peer registry, mining, gossip
    triggers, and consensus resolution.
  - `sync.py`: peer URL validation, best-effort HTTP broadcasts, chain fetching,
    and cumulative-work chain selection.
- **`src/cli/main.py`** — CLI commands that call the node API:
  - `wallet new`, `balance <address>`, `send <recipient> <amount>`,
    `mine <miner_address>`, `status`, `sync`.
- **`tests/`** — unit tests plus live multi-node integration tests running real
  localhost Uvicorn servers.

## FastAPI endpoints

Request payloads are strict Pydantic models (`extra="forbid"`, `strict=True`),
so schema/type errors return `422` and domain validation errors return `400`.

| Method | Path | Request | Purpose / response |
|---|---|---|---|
| `GET` | `/status` | — | Node summary: `height`, `difficulty`, `next_difficulty`, `mempool_size`, `peers`, `tip_hash`, `cumulative_work`. |
| `GET` | `/balance/{address}` | Path: wallet address | Confirmed balance and next account nonce: `{"address", "balance", "nonce"}`. |
| `GET` | `/chain` | — | Full blockchain JSON: `{"chain": [BlockPayload, ...]}`. |
| `GET` | `/mempool` | — | Pending transactions: `{"transactions": [TransactionPayload, ...], "size": N}`. |
| `POST` | `/transactions` | Body: `TransactionPayload` | Validate and add a signed transaction to the mempool, then gossip it to peers. Returns `{"status": "accepted", "txid"}`. |
| `POST` | `/blocks` | Body: `BlockPayload` | Fully validate a received block, append it if it extends the local tip, then rebroadcast it. Returns `{"status", "height", "block_hash"}`. |
| `POST` | `/mine` | Body: `{"miner_address", "max_transactions"?, "timestamp"?}` | Build a candidate block from fee-prioritized mempool transactions plus coinbase, mine it, append it, and broadcast it. Returns `{"status": "mined", "height", "block"}`. |
| `POST` | `/peers/register` | Body: `{"url": "http://host:port"}` | Validate/normalise and add a peer URL. Returns `{"peers": [...], "added": bool}`. |
| `POST` | `/consensus/resolve` | — | Fetch and fully validate all peer chains; adopt the valid chain only if it has strictly greater cumulative Proof-of-Work. Returns `{"replaced", "height", "cumulative_work", "best_peer", "peers_checked"}`. |

`TransactionPayload` fields: `sender`, `recipient`, `amount`, `fee`, `nonce`,
`timestamp`, `public_key`, `signature`, `is_coinbase`. `BlockPayload` fields:
`index`, `previous_hash`, `timestamp`, `transactions`, `difficulty`, `nonce`,
`merkle_root`, `hash`.

Peers can also be pre-seeded with the comma-separated `PYCHAIN_PEERS`
environment variable when the app starts.

## Requirements and tests

Use Python 3.11 or newer. From the repository root:

```powershell
python -m pip install -r requirements.txt
python -m pytest -v
```

Current result: **213 passed** (2 dependency deprecation warnings from the
`anyio` pytest plugin and Starlette's `TestClient`/`httpx` bridge).

The tests cover deterministic hashing and blocks, numeric PoW and difficulty
adjustment, signatures and tampering, balances, coinbase validation, mempool
behavior, node API endpoints, peer registration, gossip broadcasting, CLI
commands, and fork resolution across mocked and live multi-node test servers.

## Docker multi-node quickstart

Requires Docker Engine or Docker Desktop with Compose v2 (`docker compose`).

```powershell
docker compose up --build -d
docker compose ps
curl http://localhost:8001/status
```

Compose starts three nodes on a bridge network, each mapped to its node port
on the host:

| Service | Host URL | Internal peer URL |
|---|---|---|
| `node1` | `http://localhost:8001` | `http://node1:8001` |
| `node2` | `http://localhost:8002` | `http://node2:8002` |
| `node3` | `http://localhost:8003` | `http://node3:8003` |

`PYCHAIN_PEERS` is set on each service so the three nodes are pre-connected at
startup: `node1` knows `node2` and `node3`, and so on. You can inspect the
configuration with `docker compose config`, view logs with
`docker compose logs -f`, and stop the network with:

```powershell
docker compose down
```

For a single local Python node without Docker:

```powershell
uvicorn src.network.node:app --host 127.0.0.1 --port 8001
```

## Example workflow: CLI + curl

The examples below use bash variable syntax (`$VAR`) because the CLI and curl
are both easy to copy into macOS/Linux/WSL terminals. In PowerShell, set the
variables with `$env:SENDER_ADDRESS = "..."`, `$env:SENDER_PRIVATE_KEY = "..."`,
and `$env:RECIPIENT_ADDRESS = "..."`.

The workflow assumes the Docker nodes from the quickstart are running.

### 1. Create sender and recipient wallets

```bash
python -m src.cli.main wallet new   # run twice; save the second address as recipient
export SENDER_ADDRESS="<address printed for the sender>"
export SENDER_PRIVATE_KEY="<private_key printed for the sender>"
export RECIPIENT_ADDRESS="<address printed for the recipient>"
```

`wallet new` prints JSON with `address`, `public_key`, and `private_key`.
Private keys are only used locally by `send`; the node receives signed
transactions, never the private key.

### 2. Fund the sender and inspect status/balance

Mine a block paying the subsidy to the sender on `node1`:

```bash
curl -s -X POST http://localhost:8001/mine \
  -H "Content-Type: application/json" \
  -d "{\"miner_address\":\"$SENDER_ADDRESS\",\"timestamp\":1}"
```

The block broadcasts to the other nodes, so the balance appears everywhere:

```bash
curl -s http://localhost:8001/status
curl -s http://localhost:8002/balance/$SENDER_ADDRESS
python -m src.cli.main balance "$SENDER_ADDRESS" --node http://localhost:8003
```

### 3. Send a signed transaction and observe gossip

```bash
python -m src.cli.main send "$RECIPIENT_ADDRESS" 10 \
  --fee 1 --nonce 0 --private-key "$SENDER_PRIVATE_KEY" \
  --node http://localhost:8001
```

Check that the transaction reached the other nodes' mempools:

```bash
curl -s http://localhost:8002/mempool
curl -s http://localhost:8003/status
```

Submitting a competing transfer with the same `--nonce 0` is rejected with
`HTTP 400: Invalid nonce ... (replay/double-spend rejected)`:

```bash
python -m src.cli.main send "$RECIPIENT_ADDRESS" 5 \
  --fee 1 --nonce 0 --private-key "$SENDER_PRIVATE_KEY" \
  --node http://localhost:8001
```

### 4. Mine the pending transaction and verify balances

Mine on `node2` (its mempool contains the gossiped transaction):

```bash
curl -s -X POST http://localhost:8002/mine \
  -H "Content-Type: application/json" \
  -d "{\"miner_address\":\"$RECIPIENT_ADDRESS\",\"timestamp\":2}"
```

The new block broadcasts back through the network. Verify final state:

```bash
curl -s http://localhost:8001/status
curl -s http://localhost:8001/chain
python -m src.cli.main balance "$SENDER_ADDRESS" --node http://localhost:8003
python -m src.cli.main balance "$RECIPIENT_ADDRESS" --node http://localhost:8001
```

The sender should have `50 - 10 - 1 = 39`, and the recipient should have the
10-unit transfer plus the block reward (`50` subsidy + `1` fee = `61` total).

### 5. Peer registration and consensus resolution

Compose already pre-registers the peers. To register or re-check a peer
manually from a host machine against a local node, use its host URL; inside
the Docker network, peers address each other by service name:

```bash
curl -s -X POST http://localhost:8001/peers/register \
  -H "Content-Type: application/json" \
  -d '{"url":"http://node2:8002"}'
```

Trigger fork resolution against registered peers:

```bash
curl -s -X POST http://localhost:8003/consensus/resolve
python -m src.cli.main sync --node http://localhost:8003
```

For direct API experimentation, `POST /transactions` accepts the dictionary
from `Transaction.create(...).to_dict()`; the CLI's `send` command builds and
signs that payload for you.

## Security guarantees

- **Deterministic hashing:** canonical sorted-key JSON with compact separators
  is hashed with SHA-256, so equivalent data always produces the same digest.
- **Merkle commitments:** block headers commit to the ordered transaction list
  through the Merkle root; changing a transaction invalidates the header.
- **Real signatures and key binding:** SECP256k1 ECDSA signatures cover every
  signed transaction field. A transaction carries its sender's compressed
  public key, and nodes verify that `SHA-256(public_key) == sender`.
- **Numeric Proof-of-Work:** validation checks
  `int(block_hash, 16) <= target_from_difficulty(difficulty)`, not fragile
  leading-zero string prefixes.
- **Full validation on receipt:** accepted blocks and candidate peer chains
  must satisfy expected difficulty, numeric PoW, hash links, Merkle roots,
  transaction signatures, nonce ordering, sufficient balances, no double
  spends, and the coinbase reward cap (`BLOCK_SUBSIDY + included fees`).
- **Replay and double-spend protection:** account nonces and pending-balance
  accounting reject stale nonces, duplicate transactions, same-nonce competing
  transfers, and overspending across mempool entries.
- **Cumulative-work fork choice:** chains are compared by expected work
  (`2**difficulty` per block), not height. A shorter heavy chain beats a longer
  low-difficulty chain, and equal-work ties keep the local chain to avoid
  pointless reorgs.
- **Best-effort networking:** peer HTTP calls use short timeouts; an offline
  peer never blocks local transaction acceptance or mining. Duplicate/invalid
  gossip is rejected before rebroadcast, stopping propagation loops.

## Known educational limitations

- **Not for real money:** this is a learning implementation, not audited or
  production-hardened financial software.
- **No persistence yet:** chain, mempool, peer list, and Docker state are
  in-memory. Restarting a node or container resets it to genesis; persistent
  `./data/node_<port>.json` storage is still future work.
- **Unauthenticated P2P HTTP:** nodes trust no payload without validation, but
  the HTTP transport has no TLS, peer identity, authentication, rate limiting,
  eclipse/Sybil resistance, or DoS protection.
- **Simple peer model:** peers must be registered manually or via
  `PYCHAIN_PEERS`; there is no peer discovery, gossip membership protocol, or
  automatic background sync. A node resolves forks when
  `POST /consensus/resolve` is called, and `POST /blocks` only accepts blocks
  extending the current local tip until a sync occurs.
- **Plaintext keys in development tools:** `wallet new` prints private keys and
  `send --private-key` takes one on the command line (visible in shell history
  and process listings). Use throwaway test keys only.
- **No mempool/block policy limits:** there is no block size or gas limit,
  minimum relay fee, mempool expiry, replace-by-fee, coinbase maturity, or
  orphan block pool.
- **Python throughput:** mining is a single-process nonce loop guarded by a
  node lock; initial difficulty is intentionally low for demonstrations, not
  competitive mining.
