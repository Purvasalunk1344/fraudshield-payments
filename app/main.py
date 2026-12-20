from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from app.db import pool
from app import ledger

app = FastAPI(title="Payments Platform")


class TransferIn(BaseModel):
    from_account: int
    to_account: int
    amount: int = Field(gt=0, description="amount in paise")


@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/transfers", status_code=201)
def create_transfer(body: TransferIn):
    try:
        tid = ledger.transfer(body.from_account, body.to_account, body.amount)
    except ledger.AccountNotFound:
        raise HTTPException(404, "account not found")
    except ledger.InsufficientFunds:
        raise HTTPException(422, "insufficient funds")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"transfer_id": tid}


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


@app.get("/admin/invariants")
def invariants():
    return ledger.check_invariants()