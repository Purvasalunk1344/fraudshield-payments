import time
import hashlib
from psycopg import errors
from app.db import pool


class InsufficientFunds(Exception):
    pass


class AccountNotFound(Exception):
    pass

class TransferNotFound(Exception):
    pass

class IdempotencyKeyReuse(Exception):
    pass

def _fingerprint(from_id: int, to_id: int, amount: int) -> str:
    return hashlib.sha256(f"{from_id}:{to_id}:{amount}".encode()).hexdigest()


def execute_transfer(from_id: int, to_id: int, amount: int,
                     idempotency_key: str | None = None) -> tuple[int, bool]:
    """Returns (transfer_id, replayed). replayed=True means this key was already used."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    if from_id == to_id:
        raise ValueError("cannot transfer to the same account")

    fingerprint = _fingerprint(from_id, to_id, amount)

    with pool.connection() as conn:  # commits at the end, rolls back on any error
        # 1. Claim the key. The UNIQUE constraint decides who is first.
        #    With key=None this never conflicts (NULLs are all distinct).
        row = conn.execute(
            """INSERT INTO transfers (amount, idempotency_key, request_hash)
               VALUES (%s, %s, %s)
               ON CONFLICT (idempotency_key) DO NOTHING
               RETURNING id""",
            (amount, idempotency_key, fingerprint),
        ).fetchone()

        if row is None:
            # Someone already used this key. Same request or a different one?
            existing = conn.execute(
                "SELECT id, request_hash FROM transfers WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            if existing[1] != fingerprint:
                raise IdempotencyKeyReuse()
            return existing[0], True

        transfer_id = row[0]

        # 2. Lock both accounts in ID order (same as Day 2)
        locked = conn.execute(
            "SELECT id FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
            ([from_id, to_id],),
        ).fetchall()
        if len(locked) != 2:
            raise AccountNotFound()

        # 3. Move the money
        try:
            conn.execute(
                "UPDATE accounts SET balance = balance - %s WHERE id = %s",
                (amount, from_id),
            )
        except errors.CheckViolation:
            raise InsufficientFunds()
        conn.execute(
            "UPDATE accounts SET balance = balance + %s WHERE id = %s",
            (amount, to_id),
        )

        # 4. Permanent record: two entries for the transfer row we already created
        conn.execute(
            "INSERT INTO ledger_entries (transfer_id, account_id, amount) "
            "VALUES (%s, %s, %s), (%s, %s, %s)",
            (transfer_id, from_id, -amount, transfer_id, to_id, amount),
        )
    return transfer_id, False


def transfer(from_id: int, to_id: int, amount: int,
             idempotency_key: str | None = None) -> int:
    """Same as before (returns just the id), so seed, tests and demos keep working."""
    return execute_transfer(from_id, to_id, amount, idempotency_key)[0]

def naive_transfer(from_id: int, to_id: int, amount: int) -> int:
    """BROKEN ON PURPOSE. Reads balances, then writes stale values. Demo only."""
    with pool.connection() as conn:
        from_bal = conn.execute(
            "SELECT balance FROM accounts WHERE id = %s", (from_id,)
        ).fetchone()[0]
        to_bal = conn.execute(
            "SELECT balance FROM accounts WHERE id = %s", (to_id,)
        ).fetchone()[0]
        if from_bal < amount:
            raise InsufficientFunds()
        time.sleep(0.01)  # a tiny gap, like real-world network delay
        conn.execute("UPDATE accounts SET balance = %s WHERE id = %s",
                     (from_bal - amount, from_id))
        conn.execute("UPDATE accounts SET balance = %s WHERE id = %s",
                     (to_bal + amount, to_id))
        transfer_id = conn.execute(
            "INSERT INTO transfers (amount) VALUES (%s) RETURNING id", (amount,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ledger_entries (transfer_id, account_id, amount) "
            "VALUES (%s, %s, %s), (%s, %s, %s)",
            (transfer_id, from_id, -amount, transfer_id, to_id, amount),
        )
    return transfer_id


def check_invariants() -> dict:
    """The 'books must balance' check. We'll reuse this for the rest of the project."""
    with pool.connection() as conn:
        bad_transfers = conn.execute(
            "SELECT transfer_id FROM ledger_entries "
            "GROUP BY transfer_id HAVING SUM(amount) <> 0"
        ).fetchall()
        bad_balances = conn.execute(
            """SELECT a.id, a.balance, COALESCE(e.s, 0)
               FROM accounts a
               LEFT JOIN (SELECT account_id, SUM(amount) AS s
                          FROM ledger_entries GROUP BY account_id) e
                 ON e.account_id = a.id
               WHERE a.balance <> COALESCE(e.s, 0)"""
        ).fetchall()
        total = conn.execute(
            "SELECT COALESCE(SUM(balance), 0) FROM accounts"
        ).fetchone()[0]
    result = {
        "unbalanced_transfers": [r[0] for r in bad_transfers],
        "balance_mismatches": [
            {"account": r[0], "balance": r[1], "sum_of_entries": int(r[2])}
            for r in bad_balances
        ],
        "total_of_all_balances": int(total),
    }
    result["ok"] = (
        not result["unbalanced_transfers"]
        and not result["balance_mismatches"]
        and result["total_of_all_balances"] == 0
    )
    return result

def create_account(name: str, kind: str) -> int:
    with pool.connection() as conn:
        return conn.execute(
            "INSERT INTO accounts (name, kind) VALUES (%s, %s) RETURNING id",
            (name, kind),
        ).fetchone()[0]


def get_balance(account_id: int) -> int:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT balance FROM accounts WHERE id = %s", (account_id,)
        ).fetchone()
    if not row:
        raise AccountNotFound()
    return row[0]


def get_statement(account_id: int, limit: int = 20, before_id: int | None = None) -> dict:
    """Newest entries first. Keyset pagination: pass the previous page's next_cursor as before_id."""
    with pool.connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM accounts WHERE id = %s", (account_id,)
        ).fetchone()
        if not exists:
            raise AccountNotFound()
        rows = conn.execute(
            """SELECT id, transfer_id, amount, created_at
               FROM ledger_entries
               WHERE account_id = %s AND (%s::bigint IS NULL OR id < %s)
               ORDER BY id DESC
               LIMIT %s""",
            (account_id, before_id, before_id, limit + 1),  # fetch one extra to know if more exist
        ).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    return {
        "account_id": account_id,
        "entries": [
            {"entry_id": r[0], "transfer_id": r[1], "amount": r[2], "created_at": r[3]}
            for r in rows
        ],
        "next_cursor": rows[-1][0] if has_more else None,
    }


def get_transfer(transfer_id: int) -> dict:
    with pool.connection() as conn:
        t = conn.execute(
            "SELECT id, amount, status, created_at FROM transfers WHERE id = %s",
            (transfer_id,),
        ).fetchone()
        if not t:
            raise TransferNotFound()
        entries = conn.execute(
            "SELECT account_id, amount FROM ledger_entries WHERE transfer_id = %s ORDER BY id",
            (transfer_id,),
        ).fetchall()
    return {
        "id": t[0], "amount": t[1], "status": t[2], "created_at": t[3],
        "entries": [{"account_id": e[0], "amount": e[1]} for e in entries],
    }
def move_in_tx(conn, from_id: int, to_id: int, amount: int) -> int:
    """Move money using the caller's open transaction. Returns the transfer id."""
    transfer_id = conn.execute(
        "INSERT INTO transfers (amount) VALUES (%s) RETURNING id", (amount,)
    ).fetchone()[0]
    locked = conn.execute(
        "SELECT id FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        ([from_id, to_id],),
    ).fetchall()
    if len(locked) != 2:
        raise AccountNotFound()
    try:
        conn.execute(
            "UPDATE accounts SET balance = balance - %s WHERE id = %s",
            (amount, from_id),
        )
    except errors.CheckViolation:
        raise InsufficientFunds()
    conn.execute(
        "UPDATE accounts SET balance = balance + %s WHERE id = %s",
        (amount, to_id),
    )
    conn.execute(
        "INSERT INTO ledger_entries (transfer_id, account_id, amount) "
        "VALUES (%s, %s, %s), (%s, %s, %s)",
        (transfer_id, from_id, -amount, transfer_id, to_id, amount),
    )
    return transfer_id