"""SQLite connection, schema and the one way to open a write transaction."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id         TEXT PRIMARY KEY,
    owner      TEXT NOT NULL,
    currency   TEXT NOT NULL CHECK (length(currency) = 3),
    kind       TEXT NOT NULL CHECK (kind IN ('user', 'system')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS transactions (
    id              TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    fingerprint     TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('deposit', 'transfer')),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Amounts are integers in minor units (cents). Positive is money in, negative is money out.
CREATE TABLE IF NOT EXISTS entries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id TEXT NOT NULL REFERENCES transactions (id),
    account_id     TEXT NOT NULL REFERENCES accounts (id),
    amount         INTEGER NOT NULL CHECK (amount <> 0)
);

CREATE INDEX IF NOT EXISTS entries_by_account ON entries (account_id, id);
CREATE INDEX IF NOT EXISTS entries_by_transaction ON entries (transaction_id);

-- History is append-only: mistakes are fixed with a new transaction, never by editing an old one.
CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'entries are immutable'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'entries are immutable'); END;
"""


def connect(path: str) -> sqlite3.Connection:
    # isolation_level=None turns off Python's implicit transactions; write() opens them explicitly.
    conn = sqlite3.connect(path, isolation_level=None, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(path: str) -> None:
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def write(conn: sqlite3.Connection) -> Iterator[None]:
    """Take the write lock before reading.

    With a plain BEGIN, two transfers could both read the same balance and both decide there is
    enough money. BEGIN IMMEDIATE makes the second one wait and read the balance the first one left.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
