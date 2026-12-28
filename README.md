# Caveau

*Caveau* is Italian for a bank vault. This is a small payments ledger: a REST API that moves money between accounts without losing, inventing or double-sending any of it.

Python, FastAPI, and plain SQL on SQLite.

## Run it

```sh
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
uvicorn --factory caveau.api:app
```

Interactive docs are at http://127.0.0.1:8000/docs. Run the tests with `pytest`.

```sh
curl -X POST localhost:8000/transfers \
  -H 'Idempotency-Key: order-1042' -H 'Content-Type: application/json' \
  -d '{"source_id": "...", "target_id": "...", "amount": 2500}'
```

## Endpoints

| Method | Path | What it does |
|---|---|---|
| POST | `/accounts` | Open an account in one currency |
| GET | `/accounts/{id}` | Account and current balance |
| GET | `/accounts/{id}/entries` | History, newest first, cursor paged |
| POST | `/deposits` | Bring money in from outside |
| POST | `/transfers` | Move money between two accounts |
| GET | `/audit` | Check that the books balance |

## How it works

- **There is no balance column.** Every transaction writes two entries that add up to zero, and a balance is the sum of an account's entries. A stored balance can drift from its history; this can't.
- **Two transfers can't spend the same money.** Each write takes SQLite's write lock *before* reading the balance (`BEGIN IMMEDIATE`). A test fires 24 parallel transfers at an account that can afford 10, and exactly 10 succeed.
- **Retries are safe.** `Idempotency-Key` is required. The same key and body returns the original result; the same key with a different body is refused.
- **History is append-only.** Database triggers reject any update or delete on entries.
- **Money is an integer.** Amounts are in cents, and `10.5` or `"10"` is rejected rather than rounded.

## Limits

There is no authentication, so don't expose it as is. SQLite allows one writer at a time; on PostgreSQL the same design would lock the payer's row with `SELECT ... FOR UPDATE`. Summing entries gets slower on accounts with a very long history, where periodic balance snapshots would help.
