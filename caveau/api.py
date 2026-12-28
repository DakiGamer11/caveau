"""HTTP layer: validates input, calls the ledger, maps errors to status codes."""

import os
import sqlite3
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db, ledger

# strict: 10.5 or "10" is a client bug, not something to round quietly.
Amount = Annotated[int, Field(strict=True, gt=0, le=10**12, description="Minor units, e.g. cents")]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)]


class NewAccount(BaseModel):
    owner: str = Field(min_length=1, max_length=80)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class NewDeposit(BaseModel):
    account_id: str
    amount: Amount


class NewTransfer(BaseModel):
    source_id: str
    target_id: str
    amount: Amount


def create_app(path: str) -> FastAPI:
    db.init(path)
    app = FastAPI(title="Caveau", summary="A small double-entry ledger")

    def connection() -> Iterator[sqlite3.Connection]:
        conn = db.connect(path)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(connection)]

    @app.exception_handler(ledger.LedgerError)
    def on_ledger_error(_: Request, error: ledger.LedgerError) -> JSONResponse:
        return JSONResponse({"error": error.code, "message": str(error)}, status_code=error.status)

    def answer(posted: ledger.Posted, response: Response) -> dict:
        response.status_code = 200 if posted.replayed else 201
        response.headers["Idempotent-Replay"] = str(posted.replayed).lower()
        return posted.transaction

    @app.post("/accounts", status_code=201)
    def open_account(body: NewAccount, conn: Conn) -> dict:
        return ledger.open_account(conn, body.owner, body.currency)

    @app.get("/accounts/{account_id}")
    def get_account(account_id: str, conn: Conn) -> dict:
        return ledger.get_account(conn, account_id)

    @app.get("/accounts/{account_id}/entries")
    def list_entries(
        account_id: str,
        conn: Conn,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        before: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict:
        entries = ledger.list_entries(conn, account_id, limit, before)
        return {"entries": entries, "next_before": entries[-1]["id"] if len(entries) == limit else None}

    @app.post("/deposits", status_code=201)
    def deposit(body: NewDeposit, key: Key, conn: Conn, response: Response) -> dict:
        return answer(ledger.deposit(conn, key, body.account_id, body.amount), response)

    @app.post("/transfers", status_code=201)
    def transfer(body: NewTransfer, key: Key, conn: Conn, response: Response) -> dict:
        return answer(ledger.transfer(conn, key, body.source_id, body.target_id, body.amount), response)

    @app.get("/audit")
    def audit(conn: Conn) -> dict:
        return ledger.audit(conn)

    return app


def app() -> FastAPI:
    """Entry point for `uvicorn --factory caveau.api:app`."""
    return create_app(os.getenv("CAVEAU_DB", "caveau.db"))
