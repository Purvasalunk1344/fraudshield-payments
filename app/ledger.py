import time
from psycopg import errors
from app.db import pool


class InsufficientFunds(Exception):
    pass


class AccountNotFound(Exception):
    pass


def transfer(from_id: int, to_id: int, amount: int) -> int:
    """Move `amount` paise from one account to another. All or nothing."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    if from_id == to_id:
        raise ValueError("cannot transfer to the same account")

    with pool.connection() as conn:  # commits at the end, rolls back on error
        # 1. Lock both accounts, always in ID order (prevents deadlock)
        locked = conn.execute(
            "SELECT id FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
            ([from_id, to_id],),
        ).fetchall()
        if len(locked) != 2:
            raise AccountNotFound()

        # 2. Move the money (the CHECK constraint blocks overdrafts)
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

        # 3. Write the permanent record: one transfer, two entries
        transfer_id = conn.execute(
            "INSERT INTO transfers (amount) VALUES (%s) RETURNING id", (amount,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO ledger_entries (transfer_id, account_id, amount) "
            "VALUES (%s, %s, %s), (%s, %s, %s)",
            (transfer_id, from_id, -amount, transfer_id, to_id, amount),
        )
    return transfer_id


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