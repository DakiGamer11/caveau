import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from caveau import db, ledger


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "test.db")
    db.init(p)
    return p


@pytest.fixture
def conn(path):
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture
def pair(conn):
    a, b = (ledger.open_account(conn, name, "EUR")["id"] for name in ("ada", "bruno"))
    ledger.deposit(conn, "seed-deposit", a, 1000)
    return a, b


def balance(conn, account_id):
    return ledger.get_account(conn, account_id)["balance"]


def test_transfer_moves_money_and_books_balance(conn, pair):
    a, b = pair
    ledger.transfer(conn, "key-00001", a, b, 300)
    assert (balance(conn, a), balance(conn, b)) == (700, 300)
    assert ledger.audit(conn) == {
        "ok": True, "total": 0, "unbalanced_transactions": 0, "overdrawn_accounts": 0,
    }


def test_retry_with_same_key_moves_money_once(conn, pair):
    a, b = pair
    first = ledger.transfer(conn, "key-00001", a, b, 300)
    second = ledger.transfer(conn, "key-00001", a, b, 300)
    assert (first.replayed, second.replayed) == (False, True)
    assert first.transaction == second.transaction
    assert balance(conn, b) == 300


def test_retry_still_answers_when_the_money_is_gone(conn, pair):
    a, b = pair
    ledger.transfer(conn, "key-00001", a, b, 1000)
    assert ledger.transfer(conn, "key-00001", a, b, 1000).replayed


def test_same_key_for_a_different_request_is_refused(conn, pair):
    a, b = pair
    ledger.transfer(conn, "key-00001", a, b, 300)
    with pytest.raises(ledger.KeyReused):
        ledger.transfer(conn, "key-00001", a, b, 301)


def test_failed_transfer_leaves_no_trace_and_frees_the_key(conn, pair):
    a, b = pair
    with pytest.raises(ledger.InsufficientFunds):
        ledger.transfer(conn, "key-00001", a, b, 1001)
    assert balance(conn, a) == 1000
    ledger.deposit(conn, "top-up-001", a, 1)
    assert not ledger.transfer(conn, "key-00001", a, b, 1001).replayed


def test_bad_transfers(conn, pair):
    a, _ = pair
    dollars = ledger.open_account(conn, "carla", "USD")["id"]
    with pytest.raises(ledger.CurrencyMismatch):
        ledger.transfer(conn, "key-00001", a, dollars, 1)
    with pytest.raises(ledger.SameAccount):
        ledger.transfer(conn, "key-00002", a, a, 1)
    with pytest.raises(ledger.AccountNotFound):
        ledger.transfer(conn, "key-00003", "world:EUR", a, 1)


def test_history_cannot_be_edited(conn, pair):
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE entries SET amount = 5")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM entries")


def _in_parallel(path, count, job):
    def run(i):
        c = db.connect(path)
        try:
            return job(c, i)
        except ledger.LedgerError as e:
            return e
        finally:
            c.close()

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(run, range(count)))


def test_parallel_transfers_never_overdraw(path, conn, pair):
    a, b = pair
    results = _in_parallel(path, 24, lambda c, i: ledger.transfer(c, f"parallel-{i}", a, b, 100))
    assert sum(isinstance(r, ledger.Posted) for r in results) == 10
    assert sum(isinstance(r, ledger.InsufficientFunds) for r in results) == 14
    assert (balance(conn, a), balance(conn, b)) == (0, 1000)
    assert ledger.audit(conn)["ok"]


def test_parallel_retries_post_once(path, conn, pair):
    a, b = pair
    results = _in_parallel(path, 16, lambda c, _: ledger.transfer(c, "same-key-1", a, b, 100))
    assert sum(not r.replayed for r in results) == 1
    assert balance(conn, b) == 100
