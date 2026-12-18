# AGENTS.md — Custom Proof-of-Work Blockchain (Python)

## 1. Project Identity
- **Repository:** `https://github.com/raj-nikhil-dgl/pychain-pow`
- **Owner:** R. Raj Nikhil (`@rajnikhildgl`)
- **Goal:** Build a fully functional, multi-node, Proof-of-Work (PoW) blockchain in Python from first principles as both a deep learning project and a portfolio-grade GitHub repository.
- **Core Rule:** Prioritize clarity, cryptographic correctness, and clean modularity over clever shortcuts. Every component must be explainable line-by-line and covered by automated tests.

---

## 2. Tech Stack & Constraints
- **Language:** Python 3.11+
- **Dependencies (keep minimal):**
  - `fastapi` + `uvicorn` — Node HTTP/P2P API with interactive OpenAPI docs
  - `httpx` — Peer-to-peer broadcasting and chain syncing
  - `ecdsa` — Real `SECP256k1` wallet key generation and digital signatures
  - `pydantic` — Strict schema validation for blocks, transactions, and API payloads
  - `pytest` — Unit, integration, and adversarial testing
- **Standard Library:** `hashlib`, `json`, `time`, `dataclasses`, `argparse`, `threading`
- **Forbidden:** Do NOT use third-party blockchain SDKs (no `web3.py`, no `substrate`, no prebuilt mining libraries). Implement hashing, Merkle roots, PoW, validation, and consensus directly.
- **Persistence:** Store each node's blockchain state as JSON in `./data/node_<port>.json` so restarts preserve chain history.

---

## 3. Target Repository Structure
```text
pychain-pow/
├── AGENTS.md
├── README.md
├── requirements.txt
├── Dockerfile
├── docker-compose.yml          # Spins up 3 networked nodes (ports 8001, 8002, 8003)
├── src/
│   ├── core/
│   │   ├── hashing.py          # Canonical JSON serialization, SHA-256, Merkle root
│   │   ├── block.py            # Block dataclass & header hashing
│   │   ├── transaction.py      # Transaction model, signing, verification
│   │   ├── pow.py              # Target calculation, nonce loop, difficulty adjustment
│   │   └── blockchain.py       # Chain state, mempool, validation, fork resolution
│   ├── crypto/
│   │   └── wallet.py           # SECP256k1 keypair generation, address derivation, signing
│   ├── network/
│   │   ├── node.py             # FastAPI server & peer management
│   │   └── sync.py             # Broadcasting & longest-cumulative-work sync
│   └── cli/
│       └── main.py             # CLI commands: wallet, send, mine, status
└── tests/
    ├── test_hashing_and_block.py
    ├── test_pow_difficulty.py
    ├── test_transactions_and_wallet.py
    ├── test_consensus_and_forks.py
    └── test_adversarial.py     # Double-spend, tampered block, invalid sig, bad PoW
```

---

## 4. Engineering Rules for the Coding Agent
1. **Work strictly one phase at a time.** Do NOT scaffold or implement future phases until requested.
2. **Deterministic hashing:** Always serialize dictionaries with `json.dumps(obj, sort_keys=True, separators=(",", ":"))` before hashing with SHA-256.
3. **True numeric PoW target:** Validate PoW using `int(block_hash, 16) <= target`, NOT merely checking leading-zero string prefixes.
4. **Full validation on receipt:** Whenever a node accepts a block from a peer, it must verify:
   - Previous hash links accurately to the tip (or valid fork point).
   - Merkle root matches the block's transactions.
   - Numeric PoW target is satisfied.
   - Every transaction signature is valid and no double-spend exists.
   - Coinbase reward does not exceed `block_subsidy + total_fees`.
5. **Small, clean commits:** After passing tests for a phase, summarize what changed, explain the core blockchain concept implemented in 3–5 bullet points, and suggest the exact `git commit -m "..."` message.
6. **Teaching mode:** Keep concise docstrings explaining *why* a security check exists (e.g., why replay/double-spend checks matter).

---

## 5. Agent Command Playbook

### `/phase-1` — Core Data Structures & Hashing
- Initialize `requirements.txt`, package structure, `src/core/hashing.py`, `src/core/block.py`, and basic `src/core/blockchain.py`.
- Implement genesis block creation, deterministic SHA-256 block-header hashing, and Merkle root computation.
- Add `is_chain_valid()` verifying sequential hashes and links.
- Write `tests/test_hashing_and_block.py` including a tamper test that modifies a past block and asserts validation fails.
- Run `pytest`.

### `/phase-2` — Proof of Work & Difficulty Adjustment
- Implement `src/core/pow.py`:
  - `target_from_difficulty(bits_or_target)`
  - `mine_block(block, target)` iterating `nonce` until `int(hash, 16) <= target`.
  - Periodic difficulty adjustment (e.g., every 10 blocks, target block interval = 10 seconds) so difficulty adapts up or down cleanly.
- Track cumulative Proof of Work per chain (`sum(2**256 // (target + 1))` or simplified consistent difficulty work metric).
- Write `tests/test_pow_difficulty.py` verifying valid vs. invalid targets and difficulty adjustment behavior.
- Run `pytest`.

### `/phase-3` — Wallets, ECDSA Signatures & Mempool
- Implement `src/crypto/wallet.py` (`SECP256k1` private/public keys, hex address derived via SHA-256 of public key, sign/verify helpers).
- Implement `src/core/transaction.py`:
  - Standard transaction (sender, recipient, amount, fee, nonce/id, timestamp, signature).
  - Coinbase transaction (block subsidy + total fees of included transactions).
- Add balance & mempool checks in `blockchain.py`:
  - Reject negative/zero amounts, invalid signatures, insufficient balance, and double-spends within the mempool.
  - Select highest-fee transactions first when building a candidate block.
- Write `tests/test_transactions_and_wallet.py`.
- Run `pytest`.

### `/phase-4` — P2P Networking & Consensus
- Implement `src/network/node.py` (FastAPI) with endpoints:
  - `GET /status` (chain height, difficulty, mempool size, peers)
  - `GET /chain` (full blockchain JSON)
  - `GET /mempool`
  - `POST /transactions` (validate, add to mempool, broadcast to peers)
  - `POST /mine` (mine candidate block with mempool txs + coinbase, broadcast block)
  - `POST /peers/register` (add peer URL)
  - `POST /consensus/resolve` (fetch peer chains, adopt valid chain with greatest cumulative PoW)
- Implement `src/network/sync.py` handling HTTP broadcasts with short timeouts so an offline peer does not crash the node.
- Run `pytest` with mocked/test FastAPI clients.

### `/phase-5` — CLI, Docker Multi-Node Network & Adversarial Tests
- Build `src/cli/main.py` using `argparse`: `wallet new`, `balance <addr>`, `send`, `mine`, `status`, `sync`.
- Add `Dockerfile` and `docker-compose.yml` launching 3 nodes (`node1:8001`, `node2:8002`, `node3:8003`) pre-connected on a bridge network.
- Write `tests/test_adversarial.py` explicitly proving the network rejects:
  1. Block with valid PoW but one invalid transaction signature.
  2. Double-spending the same funds in two competing transactions.
  3. Block claiming an inflated coinbase reward.
  4. Fork resolution choosing the higher cumulative-PoW valid chain over a longer low-difficulty chain.
- Run full `pytest -v`.

### `/phase-6` — Portfolio Documentation & Polish
- Generate a clean, recruiter-friendly `README.md` containing:
  - Problem statement & key features implemented.
  - Architecture diagram (Mermaid diagram compatible with GitHub Markdown).
  - Quickstart commands (local Python + 3-node Docker Compose demo).
  - Sample API calls (`curl`) demonstrating wallet creation, double-spend rejection, mining, and fork resolution.
  - Lessons learned & design trade-offs (e.g., PoW vs. PoS, Python performance limits vs. production C++/Rust nodes).
- Verify no temporary data files or private keys are tracked (`.gitignore`).

### Utility Commands
- `/test` — Run `pytest -v` and fix any regressions without altering existing passing specs.
- `/audit` — Review current files for missing validation checks, edge cases, non-deterministic JSON hashing, or dead code.
- `/explain <file_or_function>` — Explain the selected code step-by-step in plain language with a brief example.