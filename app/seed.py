from app.db import pool
from app import ledger


def reset_and_seed():
    with pool.connection() as conn:
        conn.execute(
            "TRUNCATE ledger_entries, transfers, accounts RESTART IDENTITY CASCADE"
        )
        conn.execute(
            """INSERT INTO accounts (name, kind) VALUES
               ('Cash In (system)', 'system'),
               ('Alice', 'customer'),
               ('Bob', 'customer'),
               ('Chai Shop', 'merchant')"""
        )
    # Money enters the system only through a transfer from the system account
    ledger.transfer(1, 2, 100000)  # Alice gets Rs 1000
    ledger.transfer(1, 3, 50000)   # Bob gets Rs 500


if __name__ == "__main__":
    reset_and_seed()
    print("Seeded. IDs: 1=Cash In, 2=Alice, 3=Bob, 4=Chai Shop")