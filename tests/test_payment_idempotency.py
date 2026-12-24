from concurrent.futures import ThreadPoolExecutor

import pytest

from app import ledger, payments
from app.db import pool


def new_payment(world, amount=30000):
    return payments.create_payment(world["alice"], world["shop"], amount)


def age(pid, seconds=7200):
    """Pretend a payment was last touched `seconds` ago."""
    with pool.connection() as conn:
        conn.execute(
            "UPDATE payments SET updated_at = now() - make_interval(secs => %s::float8) "
            "WHERE id = %s",
            (seconds, pid),
        )


def test_capture_retry_with_same_key_moves_money_once(world):
    pid = new_payment(world)
    payments.authorize(pid)
    first = payments.capture(pid, "c1")
    second = payments.capture(pid, "c1")        # must NOT raise
    assert (first["replayed"], second["replayed"]) == (False, True)
    assert second["status"] == "captured"
    assert ledger.get_balance(world["shop"]) == 30000
    assert ledger.check_invariants()["ok"]


def test_capture_again_with_new_key_is_still_rejected(world):
    pid = new_payment(world)
    payments.authorize(pid)
    payments.capture(pid, "c1")
    with pytest.raises(payments.InvalidTransition):
        payments.capture(pid, "c2")


def test_key_reused_for_different_action_is_rejected(world):
    pid = new_payment(world)
    payments.authorize(pid, "k")
    with pytest.raises(ledger.IdempotencyKeyReuse):
        payments.capture(pid, "k")
    assert ledger.get_balance(world["shop"]) == 0


def test_refund_retry_refunds_once(world):
    pid = new_payment(world)
    payments.authorize(pid)
    payments.capture(pid)
    payments.refund(pid, 10000, "r1")
    again = payments.refund(pid, 10000, "r1")
    assert again["replayed"] is True
    assert again["refunded_amount"] == 10000
    assert ledger.get_balance(world["alice"]) == 80000
    payments.refund(pid, 10000, "r2")           # a genuinely new refund
    assert payments.get_payment(pid)["refunded_amount"] == 20000


def test_refund_same_key_different_amount_rejected(world):
    pid = new_payment(world)
    payments.authorize(pid)
    payments.capture(pid)
    payments.refund(pid, 10000, "r1")
    with pytest.raises(ledger.IdempotencyKeyReuse):
        payments.refund(pid, 5000, "r1")


def test_simultaneous_capture_retries_all_succeed_money_moves_once(world):
    pid = new_payment(world)
    payments.authorize(pid)

    def attempt(_):
        return payments.capture(pid, "cap-1")["replayed"]

    with ThreadPoolExecutor(max_workers=8) as ex:
        flags = list(ex.map(attempt, range(8)))   # no exception allowed

    assert flags.count(False) == 1
    assert flags.count(True) == 7
    assert ledger.get_balance(world["shop"]) == 30000
    assert ledger.check_invariants()["ok"]


def test_declined_authorize_retry_returns_failed_again(world):
    pid = payments.create_payment(world["bob"], world["shop"], 500)  # Bob has 0
    first = payments.authorize(pid, "a1")
    second = payments.authorize(pid, "a1")        # must NOT raise
    assert first["status"] == second["status"] == "failed"
    assert second["replayed"] is True


def test_create_payment_retry_creates_one_payment(world):
    id1, r1 = payments.create_payment_ex(world["alice"], world["shop"], 500, "create-1")
    id2, r2 = payments.create_payment_ex(world["alice"], world["shop"], 500, "create-1")
    assert id1 == id2 and (r1, r2) == (False, True)
    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM payments").fetchone()[0] == 1


def test_create_payment_key_reuse_with_different_amount_rejected(world):
    payments.create_payment_ex(world["alice"], world["shop"], 500, "create-1")
    with pytest.raises(ledger.IdempotencyKeyReuse):
        payments.create_payment_ex(world["alice"], world["shop"], 900, "create-1")


def test_expiry_voids_only_old_authorizations(world):
    old, fresh = new_payment(world), new_payment(world)
    payments.authorize(old)
    payments.authorize(fresh)
    age(old)
    assert payments.expire_stale_authorizations(3600) == [old]
    assert payments.get_payment(old)["status"] == "voided"
    assert payments.get_payment(fresh)["status"] == "authorized"
    assert ledger.get_balance(world["alice"]) == 70000     # only `fresh` is still held
    assert payments.check_payment_invariants()["ok"]
    assert ledger.check_invariants()["ok"]


def test_expiry_ignores_captured_payments(world):
    pid = new_payment(world)
    payments.authorize(pid)
    payments.capture(pid)
    age(pid)
    assert payments.expire_stale_authorizations(3600) == []
    assert payments.get_payment(pid)["status"] == "captured"
    assert ledger.get_balance(world["shop"]) == 30000


def test_api_capture_retry_with_key(client, world):
    pid = client.post("/payments", json={
        "customer_account": world["alice"],
        "merchant_account": world["shop"], "amount": 30000}).json()["payment_id"]
    client.post(f"/payments/{pid}/authorize")
    h = {"Idempotency-Key": "cap-api"}
    r1 = client.post(f"/payments/{pid}/capture", headers=h)
    r2 = client.post(f"/payments/{pid}/capture", headers=h)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.headers.get("Idempotent-Replayed") is None
    assert r2.headers["Idempotent-Replayed"] == "true"
    assert ledger.get_balance(world["shop"]) == 30000