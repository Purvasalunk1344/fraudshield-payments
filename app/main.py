from typing import Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app import ledger,payments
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

class PaymentIn(BaseModel):
    customer_account: int
    merchant_account: int
    amount: int = Field(gt=0, description="amount in paise")


class RefundIn(BaseModel):
    amount: Optional[int] = Field(default=None, gt=0)


def _payment_call(fn, *args):
    try:
        return fn(*args)
    except payments.PaymentNotFound:
        raise HTTPException(404, "payment not found")
    except ledger.AccountNotFound:
        raise HTTPException(404, "account not found")
    except payments.InvalidTransition as e:
        raise HTTPException(409, str(e))
    except payments.RefundTooLarge as e:
        raise HTTPException(422, str(e))
    except ledger.InsufficientFunds:
        raise HTTPException(422, "insufficient funds")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except ledger.IdempotencyKeyReuse:
        raise HTTPException(409, "idempotency key was already used with a different request")


def _finish(response: Response, result: dict) -> dict:
    if result.pop("replayed", False):
        response.headers["Idempotent-Replayed"] = "true"
    return result


@app.post("/payments", status_code=201)
def create_payment(
    body: PaymentIn,
    response: Response,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    pid, replayed = _payment_call(
        payments.create_payment_ex,
        body.customer_account, body.merchant_account, body.amount, idempotency_key,
    )
    if replayed:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return {"payment_id": pid}


@app.post("/payments/{payment_id}/authorize")
def authorize_payment(
    payment_id: int, response: Response,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    return _finish(response, _payment_call(payments.authorize, payment_id, idempotency_key))


@app.post("/payments/{payment_id}/capture")
def capture_payment(
    payment_id: int, response: Response,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    return _finish(response, _payment_call(payments.capture, payment_id, idempotency_key))


@app.post("/payments/{payment_id}/void")
def void_payment(
    payment_id: int, response: Response,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    return _finish(response, _payment_call(payments.void, payment_id, idempotency_key))


@app.post("/payments/{payment_id}/refund")
def refund_payment(
    payment_id: int, response: Response, body: Optional[RefundIn] = None,
    idempotency_key: Optional[str] = Header(default=None, max_length=255),
):
    amount = body.amount if body else None
    return _finish(response, _payment_call(payments.refund, payment_id, amount, idempotency_key))


@app.post("/admin/expire-authorizations")
def expire_authorizations(older_than_seconds: int = Query(86400, ge=1)):
    return {"voided_payment_ids": payments.expire_stale_authorizations(older_than_seconds)}

@app.get("/admin/payment-invariants")
def payment_invariants():
    return payments.check_payment_invariants()