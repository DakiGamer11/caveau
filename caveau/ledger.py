"""The rules of the ledger. Nothing in here knows about HTTP."""

import json
import sqlite3
import uuid
from dataclasses import dataclass

from .db import write


class LedgerError(Exception):
    status = 400
    code = "ledger_error"


class AccountNotFound(LedgerError):
    status, code = 404, "account_not_found"


class InsufficientFunds(LedgerError):
    status, code = 409, "insufficient_funds"


class CurrencyMismatch(LedgerError):
    status, code = 422, "currency_mismatch"


class SameAccount(LedgerError):
    status, code = 422, "same_account"


class KeyReused(LedgerError):
    status, code = 422, "idempotency_key_reused"


@dataclass(frozen=True)
class Posted:
    transaction: dict
    replayed: bool


def open_account(conn: sqlite3.Connection, owner: str, currency: str) -> dict:
    account_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO accounts (id, owner, currency, kind) VALUES (?, ?, ?, 'user')",
        (account_id, owner, currency),
    )
    return get_account(conn, account_id)


def get_account(conn: sqlite3.Connection, account_id: str) -> dict:
    row = conn.execute(
        """
        SELECT a.id, a.owner, a.currency, a.created_at, COALESCE(SUM(e.amount), 0) AS balance
        FROM accounts a LEFT JOIN entries e ON e.account_id = a.id
        WHERE a.id = ? AND a.kind = 'user'
        GROUP BY a.id
        """,
        (account_id,),
    ).fetchone()
    if row is None:
        raise AccountNotFound(f"No account with id {account_id}")
    return dict(row)


def list_entries(
    conn: sqlite3.Connection, account_id: str, limit: int = 50, before: int | None = None
) -> list[dict]:
    """Newest first. Pages by id, so new entries never shift a page that is being read."""
    get_account(conn, account_id)
    rows = conn.execute(
        """
        SELECT e.id, e.transaction_id, t.kind, e.amount, t.created_at
        FROM entries e JOIN transactions t ON t.id = e.transaction_id
        WHERE e.account_id = ? AND (? IS NULL OR e.id < ?)
        ORDER BY e.id DESC LIMIT ?
        """,
        (account_id, before, before, limit),
    )
    return [dict(r) for r in rows]


def deposit(conn: sqlite3.Connection, key: str, account_id: str, amount: int) -> Posted:
    """Money from outside still has a source: the system account "world" goes negative."""
    fingerprint = json.dumps(["deposit", account_id, amount])
    with write(conn):
        if previous := _replay(conn, key, fingerprint):
            return previous
        account = get_account(conn, account_id)
        world = f"world:{account['currency']}"
        conn.execute(
            "INSERT OR IGNORE INTO accounts (id, owner, currency, kind) VALUES (?, 'world', ?, 'system')",
            (world, account["currency"]),
        )
        return _post(conn, key, fingerprint, "deposit", world, account_id, amount)


def transfer(conn: sqlite3.Connection, key: str, source: str, target: str, amount: int) -> Posted:
    fingerprint = json.dumps(["transfer", source, target, amount])
    with write(conn):
        if previous := _replay(conn, key, fingerprint):
            return previous
        if source == target:
            raise SameAccount("Source and target are the same account")
        payer, payee = get_account(conn, source), get_account(conn, target)
        if payer["currency"] != payee["currency"]:
            raise CurrencyMismatch(f"Cannot send {payer['currency']} to a {payee['currency']} account")
        if payer["balance"] < amount:
            raise InsufficientFunds(f"Balance is {payer['balance']}, transfer needs {amount}")
        return _post(conn, key, fingerprint, "transfer", source, target, amount)


def audit(conn: sqlite3.Connection) -> dict:
    """Prove the books balance. Every number here should be zero."""
    one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    report = {
        "total": one("SELECT COALESCE(SUM(amount), 0) FROM entries"),
        "unbalanced_transactions": one(
            "SELECT COUNT(*) FROM (SELECT 1 FROM entries GROUP BY transaction_id HAVING SUM(amount) <> 0)"
        ),
        "overdrawn_accounts": one(
            """
            SELECT COUNT(*) FROM (
                SELECT 1 FROM entries e JOIN accounts a ON a.id = e.account_id
                WHERE a.kind = 'user' GROUP BY a.id HAVING SUM(e.amount) < 0)
            """
        ),
    }
    return {"ok": not any(report.values()), **report}


def _replay(conn: sqlite3.Connection, key: str, fingerprint: str) -> Posted | None:
    row = conn.execute(
        "SELECT id, fingerprint FROM transactions WHERE idempotency_key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    if row["fingerprint"] != fingerprint:
        raise KeyReused("This Idempotency-Key was already used for a different request")
    return Posted(_transaction(conn, row["id"]), replayed=True)


def _post(conn, key, fingerprint, kind, source, target, amount) -> Posted:
    transaction_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO transactions (id, idempotency_key, fingerprint, kind) VALUES (?, ?, ?, ?)",
        (transaction_id, key, fingerprint, kind),
    )
    conn.executemany(
        "INSERT INTO entries (transaction_id, account_id, amount) VALUES (?, ?, ?)",
        [(transaction_id, source, -amount), (transaction_id, target, amount)],
    )
    return Posted(_transaction(conn, transaction_id), replayed=False)


def _transaction(conn: sqlite3.Connection, transaction_id: str) -> dict:
    head = conn.execute(
        "SELECT id, kind, created_at FROM transactions WHERE id = ?", (transaction_id,)
    ).fetchone()
    entries = conn.execute(
        "SELECT account_id, amount FROM entries WHERE transaction_id = ? ORDER BY id", (transaction_id,)
    )
    return {**dict(head), "entries": [dict(e) for e in entries]}
