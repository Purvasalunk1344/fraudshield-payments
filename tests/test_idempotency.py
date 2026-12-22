from concurrent.futures import ThreadPoolExecutor

import pytest

from app import ledger
from app.db import pool


def count_transfers():
    with pool.connection() as conn:
        # the funding transfer from the `world` fixture is also in this table
        return conn.execute("SELECT count(*) FROM transfers").fetchone()[0]


def test_retry_moves_money_once(world):
    id1, replayed1 = ledger.execute_transfer(world["alice"], world["shop"], 30000, "k1")
    id2, replayed2 = ledger.execute_transfer(world["alice"], world["shop"], 30000, "k1")
    assert id1 == id2
    assert (replayed1, replayed2) == (False, True)
    assert ledger.get_balance(world["alice"]) == 70000
    assert ledger.get_balance(world["shop"]) == 30000
    assert ledger.check_invariants()["ok"]


def test_same_key_different_request_rejected(world):
    ledger.execute_transfer(world["alice"], world["shop"], 30000, "k1")
    with pytest.raises(ledger.IdempotencyKeyReuse):
        ledger.execute_transfer(world["alice"], world["shop"], 99, "k1")
    assert ledger.get_balance(world["shop"]) == 30000  # unchanged


def test_no_key_means_no_deduplication(world):
    ledger.transfer(world["alice"], world["shop"], 1000)
    ledger.transfer(world["alice"], world["shop"], 1000)
    assert ledger.get_balance(world["shop"]) == 2000


def test_failed_transfer_does_not_burn_the_key(world):
    with pytest.raises(ledger.InsufficientFunds):
        ledger.execute_transfer(world["bob"], world["shop"], 500, "k-bob")  # Bob has 0
    ledger.transfer(world["alice"], world["bob"], 1000)  # fund Bob
    _, replayed = ledger.execute_transfer(world["bob"], world["shop"], 500, "k-bob")
    assert replayed is False
    assert ledger.get_balance(world["shop"]) == 500


def test_simultaneous_retries_move_money_once(world):
    """8 identical requests at the same instant: one transfer, 8 identical answers."""
    before = count_transfers()

    def attempt(_):
        return ledger.execute_transfer(world["alice"], world["shop"], 30000, "same-key")

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(attempt, range(8)))

    assert len({tid for tid, _ in results}) == 1            # everyone got the same id
    assert sum(1 for _, replayed in results if not replayed) == 1  # exactly one did the work
    assert count_transfers() == before + 1
    assert ledger.get_balance(world["alice"]) == 70000
    assert ledger.get_balance(world["shop"]) == 30000
    assert ledger.check_invariants()["ok"]


def test_api_retry_returns_200_and_same_id(client, world):
    body = {"from_account": world["alice"], "to_account": world["shop"], "amount": 30000}
    h = {"Idempotency-Key": "api-1"}
    r1 = client.post("/transfers", json=body, headers=h)
    r2 = client.post("/transfers", json=body, headers=h)
    assert r1.status_code == 201
    assert r2.status_code == 200
    assert r2.headers["Idempotent-Replayed"] == "true"
    assert r1.json() == r2.json()
    assert ledger.get_balance(world["shop"]) == 30000


def test_api_key_reuse_returns_409(client, world):
    h = {"Idempotency-Key": "api-2"}
    ok = {"from_account": world["alice"], "to_account": world["shop"], "amount": 100}
    bad = {**ok, "amount": 200}
    assert client.post("/transfers", json=ok, headers=h).status_code == 201
    assert client.post("/transfers", json=bad, headers=h).status_code == 409