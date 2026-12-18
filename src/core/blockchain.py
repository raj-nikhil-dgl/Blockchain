"""Chain state, genesis creation, validation, balances, and mempool."""

from __future__ import annotations

import time
from typing import Sequence

from src.core.block import ZERO_HASH, Block
from src.core.pow import (
    INITIAL_DIFFICULTY,
    calculate_next_difficulty,
    cumulative_work,
    is_valid_pow,
)
from src.core.transaction import (
    BLOCK_SUBSIDY,
    Transaction,
    validate_coinbase_transaction,
    validate_standard_transaction,
)
from src.crypto.wallet import is_valid_address

# Fixed values make genesis deterministic: every node must start from the
# exact same first block or peers could never agree on a shared history.
GENESIS_TIMESTAMP = 0
GENESIS_NONCE = 0
GENESIS_DIFFICULTY = INITIAL_DIFFICULTY


def create_genesis_block() -> Block:
    """Return the deterministic first block shared by every node.

    The genesis block is a fixed protocol trust anchor: nodes verify it by
    exact equality with this canonical block rather than by Proof-of-Work,
    because every node must begin from the same history.
    """
    return Block(
        index=0,
        previous_hash=ZERO_HASH,
        timestamp=GENESIS_TIMESTAMP,
        transactions=[],
        difficulty=GENESIS_DIFFICULTY,
        nonce=GENESIS_NONCE,
    )


def apply_block_transactions(
    block: Block,
    balances: dict[str, int],
    nonces: dict[str, int],
) -> None:
    """Validate and apply a block's transactions to account state.

    Why everything is checked here:
    - exactly one coinbase, in first position, prevents hidden coin creation;
    - the coinbase reward may not exceed ``BLOCK_SUBSIDY + total fees``;
    - each standard transaction must have a valid signature, the sender's
      next expected nonce (blocking replay/double-spend), and enough balance
      for ``amount + fee`` (fees are claimed via the coinbase reward).

    State is applied to copies and committed only if the whole block passes,
    so a rejected block leaves ``balances`` and ``nonces`` unchanged.
    """
    transactions = block.transactions
    if not transactions:
        raise ValueError("Block must contain a coinbase transaction")
    coinbase = transactions[0]
    if not isinstance(coinbase, Transaction) or coinbase.is_coinbase is not True:
        raise ValueError("First transaction must be a coinbase transaction")
    validate_coinbase_transaction(coinbase)

    working_balances = dict(balances)
    working_nonces = dict(nonces)
    total_fees = 0

    for tx in transactions[1:]:
        if not isinstance(tx, Transaction):
            raise ValueError("Expected a Transaction")
        if tx.is_coinbase:
            raise ValueError("Only the first transaction may be coinbase")
        validate_standard_transaction(tx)

        expected_nonce = working_nonces.get(tx.sender, 0)
        if tx.nonce != expected_nonce:
            raise ValueError(
                f"Invalid nonce for {tx.sender}: expected {expected_nonce}, "
                f"got {tx.nonce}"
            )

        cost = tx.amount + tx.fee
        sender_balance = working_balances.get(tx.sender, 0)
        if sender_balance < cost:
            raise ValueError(
                f"Insufficient balance for {tx.sender}: has {sender_balance}, "
                f"needs {cost}"
            )

        working_balances[tx.sender] = sender_balance - cost
        working_balances[tx.recipient] = (
            working_balances.get(tx.recipient, 0) + tx.amount
        )
        working_nonces[tx.sender] = expected_nonce + 1
        total_fees += tx.fee

    max_reward = BLOCK_SUBSIDY + total_fees
    if coinbase.amount > max_reward:
        raise ValueError(
            f"Coinbase reward {coinbase.amount} exceeds subsidy + fees "
            f"({max_reward})"
        )

    working_balances[coinbase.recipient] = (
        working_balances.get(coinbase.recipient, 0) + coinbase.amount
    )

    balances.clear()
    balances.update(working_balances)
    nonces.clear()
    nonces.update(working_nonces)


class Blockchain:
    """An ordered list of blocks starting from the canonical genesis block."""

    def __init__(self, chain: Sequence[Block] | None = None) -> None:
        self._mempool: dict[str, Transaction] = {}
        if chain is None:
            self.chain: list[Block] = [create_genesis_block()]
        else:
            self.chain = list(chain)
            if not self.is_chain_valid():
                raise ValueError("Cannot initialise a Blockchain with an invalid chain")

    @property
    def tip(self) -> Block:
        """The most recently added block."""
        return self.chain[-1]

    @property
    def height(self) -> int:
        """Number of blocks above genesis (genesis has height 0)."""
        return len(self.chain) - 1

    @property
    def next_difficulty(self) -> int:
        """Difficulty the next block must declare and satisfy."""
        return calculate_next_difficulty(self.chain)

    @property
    def cumulative_work(self) -> int:
        """Total expected Proof-of-Work accumulated by this chain."""
        return cumulative_work(self.chain)

    @property
    def mempool(self) -> list[Transaction]:
        """Snapshot of pending valid transactions in submission order."""
        return list(self._mempool.values())

    def _account_state(self) -> tuple[dict[str, int], dict[str, int]]:
        """Recompute confirmed balances and next nonces from chain history."""
        balances: dict[str, int] = {}
        nonces: dict[str, int] = {}
        for block in self.chain[1:]:
            apply_block_transactions(block, balances, nonces)
        return balances, nonces

    def balance(self, address: str) -> int:
        """Return confirmed balance for a valid address (0 if unseen)."""
        if not is_valid_address(address):
            raise ValueError("Invalid address")
        balances, _ = self._account_state()
        return balances.get(address, 0)

    def get_nonce(self, address: str) -> int:
        """Return the next nonce expected for a valid address (0 if unseen)."""
        if not is_valid_address(address):
            raise ValueError("Invalid address")
        _, nonces = self._account_state()
        return nonces.get(address, 0)

    def _chain_txids(self) -> set[str]:
        return {
            tx.txid
            for block in self.chain
            for tx in block.transactions
            if isinstance(tx, Transaction)
        }

    def submit_transaction(self, tx: Transaction) -> str:
        """Validate a standard transaction and add it to the mempool.

        Why pending-state checks are needed: a valid signature alone is not
        enough. The sender must have enough *unspent* balance after earlier
        pending outgoing transactions, and the nonce must be the next one in
        sequence, which prevents double-spending the same funds in the
        mempool or replaying an already confirmed transaction.

        Returns the accepted transaction id.
        """
        if not isinstance(tx, Transaction):
            raise ValueError("Expected a Transaction")
        if tx.is_coinbase:
            raise ValueError("Coinbase transactions cannot be submitted to the mempool")
        validate_standard_transaction(tx)

        txid = tx.txid
        if txid in self._mempool or txid in self._chain_txids():
            raise ValueError("Transaction already exists (replay rejected)")

        balances, nonces = self._account_state()
        pending_spent: dict[str, int] = {}
        pending_counts: dict[str, int] = {}
        for pending in self._mempool.values():
            pending_spent[pending.sender] = (
                pending_spent.get(pending.sender, 0) + pending.amount + pending.fee
            )
            pending_counts[pending.sender] = pending_counts.get(pending.sender, 0) + 1

        expected_nonce = nonces.get(tx.sender, 0) + pending_counts.get(tx.sender, 0)
        if tx.nonce != expected_nonce:
            raise ValueError(
                f"Invalid nonce for {tx.sender}: expected {expected_nonce}, "
                f"got {tx.nonce} (replay/double-spend rejected)"
            )

        cost = tx.amount + tx.fee
        available = balances.get(tx.sender, 0) - pending_spent.get(tx.sender, 0)
        if available < cost:
            raise ValueError(
                f"Insufficient balance for {tx.sender}: available {available}, "
                f"needs {cost}"
            )

        self._mempool[txid] = tx
        return txid

    def _prune_mempool(self) -> None:
        """Drop pending transactions invalidated by a newly accepted block."""
        if not self._mempool:
            return
        balances, nonces = self._account_state()
        chain_txids = self._chain_txids()
        kept: dict[str, Transaction] = {}
        spent: dict[str, int] = {}
        counts: dict[str, int] = {}

        for txid, tx in self._mempool.items():
            if txid in chain_txids:
                continue
            try:
                validate_standard_transaction(tx)
            except (ValueError, TypeError):
                continue
            expected_nonce = nonces.get(tx.sender, 0) + counts.get(tx.sender, 0)
            if tx.nonce != expected_nonce:
                continue
            cost = tx.amount + tx.fee
            available = balances.get(tx.sender, 0) - spent.get(tx.sender, 0)
            if available < cost:
                continue
            kept[txid] = tx
            spent[tx.sender] = spent.get(tx.sender, 0) + cost
            counts[tx.sender] = counts.get(tx.sender, 0) + 1

        self._mempool = kept

    def select_mempool_transactions(
        self, max_transactions: int | None = None
    ) -> list[Transaction]:
        """Select pending transactions in fee-priority order for a block.

        Each sender's transactions are kept in nonce order, because a later
        nonce cannot be valid before an earlier one. Among the currently
        executable next transactions, the highest fee wins (ties break by
        timestamp, then txid for determinism).
        """
        if max_transactions is not None:
            if (
                isinstance(max_transactions, bool)
                or not isinstance(max_transactions, int)
                or max_transactions < 0
            ):
                raise ValueError(
                    "max_transactions must be a non-negative integer or None"
                )
            if max_transactions == 0:
                return []
        if not self._mempool:
            return []

        balances, nonces = self._account_state()
        groups: dict[str, list[Transaction]] = {}
        for tx in self._mempool.values():
            groups.setdefault(tx.sender, []).append(tx)
        for group in groups.values():
            group.sort(key=lambda pending: pending.nonce)

        selected: list[Transaction] = []
        while max_transactions is None or len(selected) < max_transactions:
            best_sender: str | None = None
            best_tx: Transaction | None = None
            best_key: tuple[int, int, str] | None = None

            for sender, group in groups.items():
                if not group:
                    continue
                candidate = group[0]
                cost = candidate.amount + candidate.fee
                if candidate.nonce != nonces.get(sender, 0):
                    continue
                if balances.get(sender, 0) < cost:
                    continue
                key = (-candidate.fee, candidate.timestamp, candidate.txid)
                if best_key is None or key < best_key:
                    best_key = key
                    best_sender = sender
                    best_tx = candidate

            if best_sender is None or best_tx is None:
                break

            selected.append(best_tx)
            cost = best_tx.amount + best_tx.fee
            balances[best_sender] = balances.get(best_sender, 0) - cost
            balances[best_tx.recipient] = (
                balances.get(best_tx.recipient, 0) + best_tx.amount
            )
            nonces[best_sender] = nonces.get(best_sender, 0) + 1
            groups[best_sender].pop(0)

        return selected

    def create_candidate_block(
        self,
        miner_address: str,
        timestamp: int | None = None,
        max_transactions: int | None = None,
    ) -> Block:
        """Build an unmined candidate block with a coinbase and pending txs.

        The coinbase reward is ``BLOCK_SUBSIDY + fees of included txs``.
        Callers still need to mine the returned block with ``mine_block``
        and submit it through ``add_block``.
        """
        if not is_valid_address(miner_address):
            raise ValueError("Invalid miner address")
        if timestamp is None:
            timestamp = int(time.time())
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp < 0
        ):
            raise ValueError("timestamp must be a non-negative integer")

        selected = self.select_mempool_transactions(max_transactions=max_transactions)
        total_fees = sum(tx.fee for tx in selected)
        coinbase = Transaction.coinbase(
            recipient=miner_address,
            amount=BLOCK_SUBSIDY + total_fees,
            timestamp=timestamp,
        )
        return Block(
            index=self.tip.index + 1,
            previous_hash=self.tip.hash,
            timestamp=timestamp,
            transactions=[coinbase, *selected],
            difficulty=self.next_difficulty,
        )

    def add_block(self, block: Block) -> None:
        """Append a block that validly extends the current tip.

        Structural checks come first (index, link, Merkle root, header hash),
        then consensus rules: expected difficulty, numeric Proof-of-Work,
        and full transaction/state validation (signatures, nonces, balances,
        coinbase reward cap).
        """
        if block.index != self.tip.index + 1:
            raise ValueError(
                f"Block index {block.index} does not follow tip index {self.tip.index}"
            )
        if block.previous_hash != self.tip.hash:
            raise ValueError("Block previous_hash does not match the current tip hash")
        if block.merkle_root != block.compute_merkle_root():
            raise ValueError("Block merkle_root does not match its transactions")
        if block.hash != block.compute_hash():
            raise ValueError("Block hash does not match its header")

        required_difficulty = self.next_difficulty
        if block.difficulty != required_difficulty:
            raise ValueError(
                f"Block difficulty {block.difficulty} does not match required "
                f"difficulty {required_difficulty}"
            )
        if not is_valid_pow(block):
            raise ValueError("Block does not satisfy its Proof-of-Work target")

        balances, nonces = self._account_state()
        try:
            apply_block_transactions(block, balances, nonces)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid block transactions: {exc}") from exc

        self.chain.append(block)
        self._prune_mempool()

    def is_chain_valid(self) -> bool:
        """Return True when every block is intact, linked, mined, and valid.

        Why all checks together: the hash link commits to the past, the
        Merkle root commits to transactions, numeric target + expected
        difficulty prevent bypassing work, and state validation stops
        forged signatures, insufficient balances, double-spends, and
        inflated coinbase rewards.
        """
        if not self.chain:
            return False

        # All nodes must share the exact same genesis block.
        if self.chain[0] != create_genesis_block():
            return False

        balances: dict[str, int] = {}
        nonces: dict[str, int] = {}

        for position in range(1, len(self.chain)):
            previous = self.chain[position - 1]
            current = self.chain[position]
            if current.index != previous.index + 1:
                return False
            if current.previous_hash != previous.hash:
                return False
            if current.merkle_root != current.compute_merkle_root():
                return False
            if current.difficulty != calculate_next_difficulty(
                self.chain[:position]
            ):
                return False
            if not is_valid_pow(current):
                return False
            try:
                apply_block_transactions(current, balances, nonces)
            except (ValueError, TypeError):
                return False
        return True
