from concurrent.futures import ThreadPoolExecutor

import pytest

from app import ledger, payments


def new_payment(world, amount=30000):
    return payments.create_payment(world["alice"], world["shop"], amount)


def test_full_lifecycle_with_refund(world):
    pid = new_payment(world)
    assert payments.authorize(pid)["status"] == "authorized"
    assert ledger.get_balance(world["alice"]) == 70000   # reserved
    assert ledger.get_balance(world["shop"]) == 0        # not yet the shop's

    assert payments.capture(pid)["status"] == "captured"
    assert ledger.get_balance(world["shop"]) == 30000

    assert payments.refund(pid)["status"] == "refunded"
    assert ledger.get_balance(world["alice"]) == 100000  # fully back
    assert ledger.get_balance(world["shop"]) == 0
    assert ledger.check_invariants()["ok"]
    assert payments.check_payment_invariants()["ok"]


def test_void_returns_reserved_money(world):
    pid = new_payment(world)
    payments.authorize(pid)
    assert payments.void(pid)["status"] == "voided"
    assert ledger.get_balance(world["alice"]) == 100000
    assert payments.check_payment_invariants()["ok"]


def test_illegal_transitions_are_rejected(world):
    pid = new_payment(world)
    with pytest.raises(payments.InvalidTransition):
        payments.capture(pid)            # never authorized
    with pytest.raises(payments.InvalidTransition):
        payments.refund(pid)             # never captured
    payments.authorize(pid)
    payments.void(pid)
    with pytest.raises(payments.InvalidTransition):
        payments.capture(pid)            # voided is terminal
    with pytest.raises(payments.InvalidTransition):
        payments.authorize(pid)
    assert ledger.get_balance(world["shop"]) == 0


def test_partial_refunds(world):
    pid = new_payment(world)
    payments.authorize(pid)
    payments.capture(pid)
    assert payments.refund(pid, 10000)["status"] == "partially_refunded"
    with pytest.raises(payments.RefundTooLarge):
        payments.refund(pid, 25000)      # only 20000 left
    p = payments.refund(pid, 20000)
    assert p["status"] == "refunded"
    assert p["refunded_amount"] == 30000
    with pytest.raises(payments.InvalidTransition):
        payments.refund(pid, 1)          # nothing left, terminal state
    assert ledger.check_invariants()["ok"]


def test_declined_authorization_marks_failed_and_moves_nothing(world):
    pid = payments.create_payment(world["bob"], world["shop"], 500)  # Bob has 0
    p = payments.authorize(pid)
    assert p["status"] == "failed"
    assert ledger.get_balance(world["bob"]) == 0
    assert payments.check_payment_invariants()["ok"]
    with pytest.raises(payments.InvalidTransition):
        payments.authorize(pid)          # failed is terminal


def test_simultaneous_captures_move_money_once(world):
    pid = new_payment(world)
    payments.authorize(pid)

    def attempt(_):
        try:
            payments.capture(pid)
            return "ok"
        except payments.InvalidTransition:
            return "rejected"

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(attempt, range(8)))

    assert results.count("ok") == 1
    assert results.count("rejected") == 7
    assert ledger.get_balance(world["shop"]) == 30000
    assert ledger.check_invariants()["ok"]


def test_capture_and_void_race_has_exactly_one_winner(world):
    pid = new_payment(world)
    payments.authorize(pid)

    def attempt(action):
        try:
            action(pid)
            return True
        except payments.InvalidTransition:
            return False

    with ThreadPoolExecutor(max_workers=2) as ex:
        results = list(ex.map(attempt, [payments.capture, payments.void]))

    assert sum(results) == 1
    final = payments.get_payment(pid)["status"]
    assert final in ("captured", "voided")
    # the money went to exactly one place
    assert ledger.get_balance(world["alice"]) + ledger.get_balance(world["shop"]) == 100000
    assert payments.check_payment_invariants()["ok"]


def test_api_flow_and_double_capture_409(client, world):
    r = client.post("/payments", json={
        "customer_account": world["alice"],
        "merchant_account": world["shop"], "amount": 30000})
    assert r.status_code == 201
    pid = r.json()["payment_id"]
    assert client.post(f"/payments/{pid}/authorize").json()["status"] == "authorized"
    assert client.post(f"/payments/{pid}/capture").status_code == 200
    assert client.post(f"/payments/{pid}/capture").status_code == 409
    assert client.post(f"/payments/{pid}/refund", json={"amount": 99999999}).status_code == 422
    assert client.get("/payments/99999").status_code == 404