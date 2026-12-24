from psycopg import errors
import hashlib
from app import ledger
from app.db import pool

# The whole state machine is this one table: from-state -> allowed next states
ALLOWED = {
    "created":            {"authorized", "failed"},
    "authorized":         {"captured", "voided"},
    "captured":           {"partially_refunded", "refunded"},
    "partially_refunded": {"partially_refunded", "refunded"},
    "voided":             set(),
    "failed":             set(),
    "refunded":           set(),
}


class PaymentNotFound(Exception):
    pass


class InvalidTransition(Exception):
    pass


class RefundTooLarge(Exception):
    pass


def _holds_account(conn) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE name = 'Holds'").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO accounts (name, kind) VALUES ('Holds', 'system') "
            "ON CONFLICT (name) WHERE name = 'Holds' DO NOTHING"
        )
        row = conn.execute("SELECT id FROM accounts WHERE name = 'Holds'").fetchone()
    return row[0]


def _lock_payment(conn, payment_id: int) -> dict:
    """Lock the payment row so only one request can change it at a time."""
    r = conn.execute(
        """SELECT id, customer_account, merchant_account, amount,
                  refunded_amount, status
           FROM payments WHERE id = %s FOR UPDATE""",
        (payment_id,),
    ).fetchone()
    if r is None:
        raise PaymentNotFound()
    return {"id": r[0], "customer": r[1], "merchant": r[2],
            "amount": r[3], "refunded": r[4], "status": r[5]}


def _require(p: dict, new_status: str):
    if new_status not in ALLOWED[p["status"]]:
        raise InvalidTransition(f"cannot go from {p['status']} to {new_status}")


def _set_status(conn, p: dict, new_status: str, transfer_id=None, refunded=None):
    _require(p, new_status)
    conn.execute(
        """UPDATE payments
           SET status = %s,
               refunded_amount = COALESCE(%s, refunded_amount),
               updated_at = now()
           WHERE id = %s""",
        (new_status, refunded, p["id"]),
    )
    conn.execute(
        "INSERT INTO payment_events (payment_id, from_status, to_status, transfer_id) "
        "VALUES (%s, %s, %s, %s)",
        (p["id"], p["status"], new_status, transfer_id),
    )


def _fetch(conn, payment_id: int) -> dict:
    r = conn.execute(
        """SELECT id, customer_account, merchant_account, amount,
                  refunded_amount, status, created_at, updated_at
           FROM payments WHERE id = %s""",
        (payment_id,),
    ).fetchone()
    if r is None:
        raise PaymentNotFound()
    events = conn.execute(
        "SELECT from_status, to_status, transfer_id, created_at "
        "FROM payment_events WHERE payment_id = %s ORDER BY id",
        (payment_id,),
    ).fetchall()
    return {
        "id": r[0], "customer_account": r[1], "merchant_account": r[2],
        "amount": r[3], "refunded_amount": r[4], "status": r[5],
        "created_at": r[6], "updated_at": r[7],
        "events": [{"from": e[0], "to": e[1], "transfer_id": e[2],
                    "at": e[3]} for e in events],
    }


def get_payment(payment_id: int) -> dict:
    with pool.connection() as conn:
        return _fetch(conn, payment_id)


def create_payment_ex(customer: int, merchant: int, amount: int,
                      idempotency_key: str | None = None) -> tuple[int, bool]:
    """Returns (payment_id, replayed)."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    if customer == merchant:
        raise ValueError("customer and merchant must differ")
    fp = hashlib.sha256(f"create:{customer}:{merchant}:{amount}".encode()).hexdigest()
    with pool.connection() as conn:
        try:
            row = conn.execute(
                """INSERT INTO payments
                       (customer_account, merchant_account, amount, status,
                        idempotency_key, request_hash)
                   VALUES (%s, %s, %s, 'created', %s, %s)
                   ON CONFLICT (idempotency_key) DO NOTHING
                   RETURNING id""",
                (customer, merchant, amount, idempotency_key, fp),
            ).fetchone()
        except errors.ForeignKeyViolation:
            raise ledger.AccountNotFound()
        if row is None:
            existing = conn.execute(
                "SELECT id, request_hash FROM payments WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            if existing[1] != fp:
                raise ledger.IdempotencyKeyReuse()
            return existing[0], True
        pid = row[0]
        conn.execute(
            "INSERT INTO payment_events (payment_id, from_status, to_status) "
            "VALUES (%s, NULL, 'created')",
            (pid,),
        )
    return pid, False


def create_payment(customer: int, merchant: int, amount: int,
                   idempotency_key: str | None = None) -> int:
    return create_payment_ex(customer, merchant, amount, idempotency_key)[0]


def authorize(payment_id: int, idempotency_key: str | None = None) -> dict:
    """Reserve the customer's money. A decline is a normal outcome, not an error."""
    fp = _op_fingerprint("authorize")
    with pool.connection() as conn:
        p = _lock_payment(conn, payment_id)
        if _already_done(conn, payment_id, idempotency_key, fp):
            return _result(conn, payment_id, True)
        _require(p, "authorized")
        holds = _holds_account(conn)
        try:
            with conn.transaction():  # savepoint: undo only the money move on failure
                tid = ledger.move_in_tx(conn, p["customer"], holds, p["amount"])
        except ledger.InsufficientFunds:
            _set_status(conn, p, "failed")
            _remember(conn, payment_id, idempotency_key, "authorize", fp)
            return _result(conn, payment_id, False)
        _set_status(conn, p, "authorized", tid)
        _remember(conn, payment_id, idempotency_key, "authorize", fp, tid)
        return _result(conn, payment_id, False)


def capture(payment_id: int, idempotency_key: str | None = None) -> dict:
    fp = _op_fingerprint("capture")
    with pool.connection() as conn:
        p = _lock_payment(conn, payment_id)
        if _already_done(conn, payment_id, idempotency_key, fp):
            return _result(conn, payment_id, True)
        _require(p, "captured")
        holds = _holds_account(conn)
        tid = ledger.move_in_tx(conn, holds, p["merchant"], p["amount"])
        _set_status(conn, p, "captured", tid)
        _remember(conn, payment_id, idempotency_key, "capture", fp, tid)
        return _result(conn, payment_id, False)


def void(payment_id: int, idempotency_key: str | None = None) -> dict:
    fp = _op_fingerprint("void")
    with pool.connection() as conn:
        p = _lock_payment(conn, payment_id)
        if _already_done(conn, payment_id, idempotency_key, fp):
            return _result(conn, payment_id, True)
        _require(p, "voided")
        holds = _holds_account(conn)
        tid = ledger.move_in_tx(conn, holds, p["customer"], p["amount"])
        _set_status(conn, p, "voided", tid)
        _remember(conn, payment_id, idempotency_key, "void", fp, tid)
        return _result(conn, payment_id, False)


def refund(payment_id: int, amount: int | None = None,
           idempotency_key: str | None = None) -> dict:
    """Refund `amount` paise (default: everything still refundable)."""
    fp = _op_fingerprint("refund", amount)
    with pool.connection() as conn:
        p = _lock_payment(conn, payment_id)
        if _already_done(conn, payment_id, idempotency_key, fp):
            return _result(conn, payment_id, True)
        remaining = p["amount"] - p["refunded"]
        amt = remaining if amount is None else amount
        if p["status"] not in ("captured", "partially_refunded"):
            raise InvalidTransition(f"cannot refund a payment that is {p['status']}")
        if amt <= 0 or amt > remaining:
            raise RefundTooLarge(f"refundable amount is {remaining}")
        new_total = p["refunded"] + amt
        new_status = "refunded" if new_total == p["amount"] else "partially_refunded"
        tid = ledger.move_in_tx(conn, p["merchant"], p["customer"], amt)
        _set_status(conn, p, new_status, tid, refunded=new_total)
        _remember(conn, payment_id, idempotency_key, "refund", fp, tid)
        return _result(conn, payment_id, False)
    
def check_payment_invariants() -> dict:
    """Money waiting in Holds must equal the total of payments in 'authorized'."""
    with pool.connection() as conn:
        held = conn.execute(
            "SELECT COALESCE(SUM(balance), 0) FROM accounts WHERE name = 'Holds'"
        ).fetchone()[0]
        authorized = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status = 'authorized'"
        ).fetchone()[0]
    return {"holds_balance": int(held), "authorized_total": int(authorized),
            "ok": int(held) == int(authorized)}

def _op_fingerprint(action: str, amount: int | None = None) -> str:
    """A short summary of 'what was asked', used to catch a key reused for something else."""
    return hashlib.sha256(f"{action}:{amount}".encode()).hexdigest()


def _already_done(conn, payment_id: int, key: str | None, fp: str) -> bool:
    """Call only while holding the payment lock. True = this exact request was done before."""
    if key is None:
        return False
    row = conn.execute(
        "SELECT request_hash FROM payment_operations "
        "WHERE payment_id = %s AND idempotency_key = %s",
        (payment_id, key),
    ).fetchone()
    if row is None:
        return False
    if row[0] != fp:
        raise ledger.IdempotencyKeyReuse()
    return True


def _remember(conn, payment_id: int, key: str | None, action: str, fp: str, transfer_id=None):
    if key is None:
        return
    conn.execute(
        "INSERT INTO payment_operations "
        "(payment_id, idempotency_key, action, request_hash, transfer_id) "
        "VALUES (%s, %s, %s, %s, %s)",
        (payment_id, key, action, fp, transfer_id),
    )


def _result(conn, payment_id: int, replayed: bool) -> dict:
    out = _fetch(conn, payment_id)
    out["replayed"] = replayed
    return out

def expire_stale_authorizations(older_than_seconds: int) -> list[int]:
    """Release money reserved for too long. Returns the ids that were voided."""
    with pool.connection() as conn:
        ids = [r[0] for r in conn.execute(
            """SELECT id FROM payments
               WHERE status = 'authorized'
                 AND updated_at < now() - make_interval(secs => %s::float8)
               ORDER BY id""",
            (older_than_seconds,),
        ).fetchall()]
    expired = []
    for pid in ids:
        try:
            void(pid)          # each void is its own transaction and takes the payment lock
            expired.append(pid)
        except InvalidTransition:
            pass               # someone captured or voided it meanwhile: leave it alone
    return expired