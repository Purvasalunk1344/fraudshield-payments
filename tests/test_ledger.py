from concurrent.futures import ThreadPoolExecutor

import pytest

from app import ledger
from app.db import pool


def count_transfers():
    with pool.connection() as conn:
        return conn.execute("SELECT count(*) FROM transfers").fetchone()[0]


def test_transfer_moves_money(world):
    ledger.transfer(world["alice"], world["shop"], 30000)
    assert ledger.get_balance(world["alice"]) == 70000
    assert ledger.get_balance(world["shop"]) == 30000


def test_insufficient_funds_changes_nothing(world):
    before = count_transfers()
    with pytest.raises(ledger.InsufficientFunds):
        ledger.transfer(world["alice"], world["shop"], 999999)
    assert ledger.get_balance(world["alice"]) == 100000
    assert ledger.get_balance(world["shop"]) == 0
    assert count_transfers() == before  # rolled back completely


def test_same_account_rejected(world):
    with pytest.raises(ValueError):
        ledger.transfer(world["alice"], world["alice"], 100)


def test_unknown_account_rejected(world):
    with pytest.raises(ledger.AccountNotFound):
        ledger.transfer(world["alice"], 99999, 100)


def test_invariants_hold_after_many_transfers(world):
    for _ in range(5):
        ledger.transfer(world["alice"], world["bob"], 1000)
        ledger.transfer(world["bob"], world["shop"], 500)
    result = ledger.check_invariants()
    assert result["ok"], result


def test_concurrent_payments_never_overdraw(world):
    """15 payments of Rs 100 from an account with Rs 1000: exactly 10 may succeed."""
    def attempt(_):
        try:
            ledger.transfer(world["alice"], world["shop"], 10000)
            return True
        except ledger.InsufficientFunds:
            return False

    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(attempt, range(15)))

    assert sum(results) == 10
    assert ledger.get_balance(world["alice"]) == 0
    assert ledger.get_balance(world["shop"]) == 100000
    assert ledger.check_invariants()["ok"]