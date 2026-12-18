"""Validated pending transactions and their unconfirmed spending state."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping

from src.core.transaction import Transaction, validate_standard_transaction


def _copy_transaction(tx: Transaction) -> Transaction:
    """Keep caller mutations from changing an accepted pending transaction."""
    return Transaction.from_dict(tx.to_dict())


class Mempool:
    """An insertion-ordered collection of valid, not-yet-confirmed transfers.

    Chain balances and nonces are supplied when adding or selecting entries,
    keeping this container independent of blockchain storage.
    """

    def __init__(self) -> None:
        self._transactions: dict[str, Transaction] = {}

    def __len__(self) -> int:
        return len(self._transactions)

    def __iter__(self) -> Iterator[Transaction]:
        return iter(self.transactions)

    @property
    def transactions(self) -> list[Transaction]:
        """Return copies of pending transactions in submission order."""
        return [_copy_transaction(tx) for tx in self._transactions.values()]

    def get_transactions(self) -> list[Transaction]:
        """Return a snapshot of pending transactions."""
        return self.transactions

    def add_transaction(
        self,
        tx: Transaction,
        *,
        balances: Mapping[str, int] | None = None,
        nonces: Mapping[str, int] | None = None,
        confirmed_txids: Collection[str] = (),
    ) -> str:
        """Validate and store a transaction, rejecting replay and overspending.

        A valid signature proves authorization but not availability of funds.
        Pending spends and account nonces are checked separately so two
        transactions cannot spend the same confirmed balance or replay a nonce.
        """
        validate_standard_transaction(tx)
        txid = tx.txid
        if txid in self._transactions or txid in confirmed_txids:
            raise ValueError("Transaction already exists (replay rejected)")

        sender_pending = [
            pending
            for pending in self._transactions.values()
            if pending.sender == tx.sender
        ]
        expected_nonce = (nonces or {}).get(tx.sender, 0) + len(sender_pending)
        if tx.nonce != expected_nonce:
            raise ValueError(
                f"Invalid nonce for {tx.sender}: expected {expected_nonce}, "
                f"got {tx.nonce} (replay/double-spend rejected)"
            )

        pending_spent = sum(
            pending.amount + pending.fee for pending in sender_pending
        )
        if balances is not None:
            available = balances.get(tx.sender, 0) - pending_spent
            cost = tx.amount + tx.fee
            if available < cost:
                raise ValueError(
                    f"Insufficient balance for {tx.sender}: available {available}, "
                    f"needs {cost}"
                )

        self._transactions[txid] = _copy_transaction(tx)
        return txid

    def remove_confirmed(self, txids: Collection[str]) -> None:
        """Remove transactions that have been included in an accepted block."""
        for txid in txids:
            self._transactions.pop(txid, None)

    def prune(
        self,
        balances: Mapping[str, int],
        nonces: Mapping[str, int],
        confirmed_txids: Collection[str],
    ) -> None:
        """Drop confirmed or newly invalid pending transactions."""
        retained = Mempool()
        for txid, tx in self._transactions.items():
            if txid in confirmed_txids:
                continue
            try:
                retained.add_transaction(
                    tx,
                    balances=balances,
                    nonces=nonces,
                )
            except (TypeError, ValueError):
                continue
        self._transactions = retained._transactions

    def select_transactions(
        self,
        balances: Mapping[str, int],
        nonces: Mapping[str, int],
        max_transactions: int | None = None,
    ) -> list[Transaction]:
        """Select executable transactions by fee, preserving each sender's nonce order."""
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

        groups: dict[str, list[Transaction]] = {}
        for tx in self._transactions.values():
            groups.setdefault(tx.sender, []).append(tx)
        for group in groups.values():
            group.sort(key=lambda pending: pending.nonce)

        available_balances = dict(balances)
        available_nonces = dict(nonces)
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
                if candidate.nonce != available_nonces.get(sender, 0):
                    continue
                if available_balances.get(sender, 0) < cost:
                    continue
                key = (-candidate.fee, candidate.timestamp, candidate.txid)
                if best_key is None or key < best_key:
                    best_sender = sender
                    best_tx = candidate
                    best_key = key

            if best_sender is None or best_tx is None:
                break

            selected.append(_copy_transaction(best_tx))
            cost = best_tx.amount + best_tx.fee
            available_balances[best_sender] = (
                available_balances.get(best_sender, 0) - cost
            )
            available_balances[best_tx.recipient] = (
                available_balances.get(best_tx.recipient, 0) + best_tx.amount
            )
            available_nonces[best_sender] = (
                available_nonces.get(best_sender, 0) + 1
            )
            groups[best_sender].pop(0)

        return selected
