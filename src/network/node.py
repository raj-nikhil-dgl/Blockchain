"""FastAPI node server, peer registry, mining endpoint, and consensus sync."""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from src.core.block import Block
from src.core.blockchain import Blockchain
from src.core.pow import mine_block, target_from_difficulty
from src.core.transaction import Transaction
from src.network import sync


class TransactionPayload(BaseModel):
    """Strict JSON representation of a signed transaction or coinbase."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sender: str
    recipient: str
    amount: int
    fee: int = 0
    nonce: int = 0
    timestamp: int = 0
    public_key: str = ""
    signature: str = ""
    is_coinbase: bool = False

    @classmethod
    def from_transaction(cls, tx: Transaction) -> "TransactionPayload":
        return cls.model_validate(tx.to_dict())

    def to_transaction(self) -> Transaction:
        return Transaction.from_dict(self.model_dump())


class BlockPayload(BaseModel):
    """Strict JSON representation of a block, including stored hashes.

    Validation keeps their stored ``merkle_root`` and ``hash`` intact; the
    blockchain later rejects tampering instead of silently repairing it.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    index: int
    previous_hash: str
    timestamp: int
    transactions: list[TransactionPayload]
    difficulty: int
    nonce: int
    merkle_root: str
    hash: str

    @classmethod
    def from_block(cls, block: Block) -> "BlockPayload":
        return cls.model_validate(block.to_dict())

    def to_block(self) -> Block:
        return Block.from_dict(self.model_dump())


class StatusResponse(BaseModel):
    height: int
    difficulty: int
    next_difficulty: int
    mempool_size: int
    peers: list[str]
    tip_hash: str
    cumulative_work: int


class BalanceResponse(BaseModel):
    address: str
    balance: int
    nonce: int


class ChainResponse(BaseModel):
    chain: list[BlockPayload]


class MempoolResponse(BaseModel):
    transactions: list[TransactionPayload]
    size: int


class TransactionSubmissionResponse(BaseModel):
    status: str = "accepted"
    txid: str


class MineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    miner_address: str
    max_transactions: int | None = None
    timestamp: int | None = None


class MineResponse(BaseModel):
    status: str
    height: int
    block: BlockPayload


class BlockSubmissionResponse(BaseModel):
    status: str
    height: int
    block_hash: str


class PeerRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    url: str


class PeerRegistrationResponse(BaseModel):
    peers: list[str]
    added: bool


class ConsensusResponse(BaseModel):
    replaced: bool
    height: int
    cumulative_work: int
    best_peer: str | None
    peers_checked: int


def _blockchain_from_chain_payload(payload: object) -> Blockchain:
    """Parse and fully validate a peer's chain payload before adoption.

    Why rebuild a ``Blockchain``: every block is checked against the canonical
    genesis, hash links, Merkle roots, expected difficulty, numeric PoW,
    signatures, nonces, balances, double-spend rules, and the coinbase reward
    cap. If any check fails, the candidate is discarded while local state stays
    untouched.
    """
    if isinstance(payload, Mapping):
        raw_blocks = payload.get("chain")
    elif isinstance(payload, list):
        raw_blocks = payload
    else:
        raise ValueError("Chain payload must be an object or a list")

    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ValueError("Chain payload must contain a non-empty chain list")

    blocks = [
        BlockPayload.model_validate(raw_block).to_block()
        for raw_block in raw_blocks
    ]
    return Blockchain(blocks)


class Node:
    """One blockchain node with a peer list and thread-safe chain operations."""

    def __init__(
        self,
        blockchain: Blockchain | None = None,
        peers: Sequence[str] | None = None,
        *,
        http_timeout: float = sync.DEFAULT_HTTP_TIMEOUT,
        http_client: httpx.Client | None = None,
    ) -> None:
        if (
            isinstance(http_timeout, bool)
            or not isinstance(http_timeout, (int, float))
            or http_timeout <= 0
        ):
            raise ValueError("http_timeout must be a positive number")
        self.blockchain = blockchain if blockchain is not None else Blockchain()
        self._peers: list[str] = []
        self._lock = threading.RLock()
        self.http_timeout = float(http_timeout)
        self.http_client = http_client
        if peers:
            for peer in peers:
                self.add_peer(peer)

    @property
    def peers(self) -> list[str]:
        # Caller mutation must not alter the node's live peer registry.
        with self._lock:
            return list(self._peers)

    def add_peer(self, url: str) -> bool:
        """Register a peer URL; return False when it was already present."""
        peer = sync.normalize_peer_url(url)
        with self._lock:
            if peer in self._peers:
                return False
            self._peers.append(peer)
            return True

    def status(self) -> StatusResponse:
        with self._lock:
            chain = self.blockchain
            return StatusResponse(
                height=chain.height,
                difficulty=chain.tip.difficulty,
                next_difficulty=chain.next_difficulty,
                mempool_size=len(chain.mempool),
                peers=list(self._peers),
                tip_hash=chain.tip.hash,
                cumulative_work=chain.cumulative_work,
            )

    def chain_snapshot(self) -> list[Block]:
        with self._lock:
            return list(self.blockchain.chain)

    def mempool_snapshot(self) -> list[Transaction]:
        with self._lock:
            return list(self.blockchain.mempool)

    def account_info(self, address: str) -> tuple[int, int]:
        with self._lock:
            return self.blockchain.balance(address), self.blockchain.get_nonce(address)

    def submit_transaction(self, tx: Transaction) -> str:
        """Validate, store in the mempool, then gossip to peers outside the lock.

        Broadcasting after releasing the lock prevents a callback from a peer
        blocking for our lock and keeps temporary peer failures from affecting
        the already-accepted local transaction.
        """
        with self._lock:
            txid = self.blockchain.submit_transaction(tx)
            peers = list(self._peers)
        if peers:
            sync.broadcast_transaction(
                peers,
                tx,
                timeout=self.http_timeout,
                client=self.http_client,
            )
        return txid

    def receive_block(self, block: Block) -> None:
        """Fully validate a received block, then rebroadcast it if accepted.

        Duplicate or invalid blocks fail before the broadcast step, so gossip
        loops terminate instead of circulating the same invalid payload.
        """
        with self._lock:
            self.blockchain.add_block(block)
            peers = list(self._peers)
        if peers:
            sync.broadcast_block(
                peers,
                block,
                timeout=self.http_timeout,
                client=self.http_client,
            )

    def mine(
        self,
        miner_address: str,
        *,
        max_transactions: int | None = None,
        timestamp: int | None = None,
    ) -> Block:
        """Build and mine a candidate block, add it locally, then broadcast it."""
        with self._lock:
            candidate = self.blockchain.create_candidate_block(
                miner_address,
                timestamp=timestamp,
                max_transactions=max_transactions,
            )
            mine_block(candidate, target_from_difficulty(candidate.difficulty))
            self.blockchain.add_block(candidate)
            peers = list(self._peers)
        if peers:
            sync.broadcast_block(
                peers,
                candidate,
                timeout=self.http_timeout,
                client=self.http_client,
            )
        return candidate

    def resolve_consensus(self) -> ConsensusResponse:
        """Adopt the valid peer chain with greatest cumulative work, if heavier.

        Every peer response is fetched and fully validated first. The local
        chain is replaced only when a valid candidate has strictly greater
        cumulative Proof-of-Work, so a longer but low-difficulty chain cannot
        win, and the swap happens atomically under the node lock.
        """
        peers = self.peers
        candidates: list[tuple[str, Blockchain]] = []

        for peer in peers:
            try:
                payload = sync.fetch_chain(
                    peer,
                    timeout=self.http_timeout,
                    client=self.http_client,
                )
                candidate = _blockchain_from_chain_payload(payload)
            except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
                # A dead peer or a malformed chain is simply not a candidate.
                continue
            candidates.append((peer, candidate))

        with self._lock:
            selected = sync.select_best_chain(self.blockchain, candidates)
            replaced = selected is not None
            best_peer: str | None = None
            if selected is not None:
                best_peer, best_chain = selected
                # Preserve still-valid pending transactions across the reorg.
                pending = self.blockchain.mempool
                for tx in pending:
                    try:
                        best_chain.submit_transaction(tx)
                    except (ValueError, TypeError):
                        continue
                self.blockchain = best_chain

            return ConsensusResponse(
                replaced=replaced,
                height=self.blockchain.height,
                cumulative_work=self.blockchain.cumulative_work,
                best_peer=best_peer,
                peers_checked=len(peers),
            )


def _peers_from_environment() -> list[str]:
    """Read optional comma-separated peer URLs from ``PYCHAIN_PEERS``."""
    raw = os.environ.get("PYCHAIN_PEERS", "")
    return [peer.strip() for peer in raw.split(",") if peer.strip()]


def create_app(node: Node | None = None) -> FastAPI:
    """Create the FastAPI application serving a given ``Node``.

    When no node is supplied, peer URLs are seeded from ``PYCHAIN_PEERS`` so
    containerised deployments can pre-connect a small network at startup.
    """
    app_node = (
        node
        if node is not None
        else Node(peers=_peers_from_environment())
    )
    app = FastAPI(title="pychain-pow node", version="0.1.0")
    app.state.node = app_node

    @app.get("/status", response_model=StatusResponse)
    def get_status() -> StatusResponse:
        return app_node.status()

    @app.get("/balance/{address}", response_model=BalanceResponse)
    def get_balance(address: str) -> BalanceResponse:
        try:
            balance, nonce = app_node.account_info(address)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return BalanceResponse(address=address, balance=balance, nonce=nonce)

    @app.get("/chain", response_model=ChainResponse)
    def get_chain() -> ChainResponse:
        return ChainResponse(
            chain=[
                BlockPayload.from_block(block)
                for block in app_node.chain_snapshot()
            ]
        )

    @app.get("/mempool", response_model=MempoolResponse)
    def get_mempool() -> MempoolResponse:
        transactions = app_node.mempool_snapshot()
        return MempoolResponse(
            transactions=[
                TransactionPayload.from_transaction(tx) for tx in transactions
            ],
            size=len(transactions),
        )

    @app.post("/transactions", response_model=TransactionSubmissionResponse)
    def post_transaction(
        payload: TransactionPayload,
    ) -> TransactionSubmissionResponse:
        try:
            txid = app_node.submit_transaction(payload.to_transaction())
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return TransactionSubmissionResponse(txid=txid)

    @app.post("/blocks", response_model=BlockSubmissionResponse)
    def post_block(payload: BlockPayload) -> BlockSubmissionResponse:
        try:
            block = payload.to_block()
            app_node.receive_block(block)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return BlockSubmissionResponse(
            status="accepted",
            height=block.index,
            block_hash=block.hash,
        )

    @app.post("/mine", response_model=MineResponse)
    def post_mine(request: MineRequest) -> MineResponse:
        try:
            block = app_node.mine(
                request.miner_address,
                max_transactions=request.max_transactions,
                timestamp=request.timestamp,
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return MineResponse(
            status="mined",
            height=block.index,
            block=BlockPayload.from_block(block),
        )

    @app.post("/peers/register", response_model=PeerRegistrationResponse)
    def register_peer(
        request: PeerRegistrationRequest,
    ) -> PeerRegistrationResponse:
        try:
            added = app_node.add_peer(request.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return PeerRegistrationResponse(peers=app_node.peers, added=added)

    @app.post("/consensus/resolve", response_model=ConsensusResponse)
    def resolve_consensus() -> ConsensusResponse:
        return app_node.resolve_consensus()

    return app


app = create_app()
