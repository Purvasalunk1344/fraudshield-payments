from typing import Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app import ledger
from app.db import pool

app = FastAPI(title="Payments Platform")


class TransferIn(BaseModel):
    from_account: int
    to_account: int
    amount: int = Field(gt=0, description="amount in paise")


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["customer", "merchant", "system"]


@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/accounts", status_code=201)
def create_account(body: AccountIn):
    return {"account_id": ledger.create_account(body.name, body.kind)}


@app.get("/accounts/{account_id}")
def get_account(account_id: int):
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, name, kind, balance FROM accounts WHERE id = %s",
            (account_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "account not found")
    return {"id": row[0], "name": row[1], "kind": row[2],
            "balance_paise": row[3], "balance_rupees": row[3] / 100}


@app.get("/accounts/{account_id}/statement")
def statement(
    account_id: int,
    limit: int = Query(20, ge=1, le=100),
    before_id: Optional[int] = None,
):
    try:
        return ledger.get_statement(account_id, limit, before_id)
    except ledger.AccountNotFound:
        raise HTTPException(404, "account not found")


@app.post("/transfers", status_code=201)
def create_transfer(
    body: TransferIn,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    try:
        tid, replayed = ledger.execute_transfer(
            body.from_account, body.to_account, body.amount, idempotency_key
        )
    except ledger.AccountNotFound:
        raise HTTPException(404, "account not found")
    except ledger.InsufficientFunds:
        raise HTTPException(422, "insufficient funds")
    except ledger.IdempotencyKeyReuse:
        raise HTTPException(409, "idempotency key was already used with a different request")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return {"transfer_id": tid}


@app.get("/transfers/{transfer_id}")
def get_transfer(transfer_id: int):
    try:
        return ledger.get_transfer(transfer_id)
    except ledger.TransferNotFound:
        raise HTTPException(404, "transfer not found")


@app.get("/admin/invariants")
def invariants():
    return ledger.check_invariants()