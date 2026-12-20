from concurrent.futures import ThreadPoolExecutor
from app import ledger
from app.seed import reset_and_seed


def run(fn, label):
    reset_and_seed()
    ok = failed = 0

    def attempt(_):
        try:
            fn(2, 4, 10000)  # Alice pays Shop Rs 100, fifteen times at once
            return True
        except ledger.InsufficientFunds:
            return False

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(attempt, range(15)))
    ok = sum(results)
    failed = len(results) - ok

    from app.db import pool
    with pool.connection() as conn:
        alice = conn.execute("SELECT balance FROM accounts WHERE id=2").fetchone()[0]
        shop = conn.execute("SELECT balance FROM accounts WHERE id=4").fetchone()[0]

    print(f"\n=== {label} ===")
    print(f"Alice started with 100000, tried 15 x 10000")
    print(f"Succeeded: {ok}, rejected: {failed}")
    print(f"Alice balance: {alice}   Shop balance: {shop}")
    print("Invariants:", ledger.check_invariants())


if __name__ == "__main__":
    run(ledger.naive_transfer, "NAIVE (no locks)")
    run(ledger.transfer, "CORRECT (row locks)")