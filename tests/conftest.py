import os

# MUST be set before importing the app, because app.db opens its pool on import
os.environ["DATABASE_URL"] = os.getenv(
    "TEST_DATABASE_URL", "postgresql://pay:pay@localhost:5432/payments_test"
)

import pytest
from fastapi.testclient import TestClient

from app import ledger
from app.db import pool
from app.main import app


@pytest.fixture(autouse=True)
def clean_db():
    """Empty every table before each test, so tests can't affect each other."""
    with pool.connection() as conn:
        conn.execute(
            "TRUNCATE payment_operations, payment_events, payments, "
            "ledger_entries, transfers, accounts RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def world():
    """A small bank: system account, Alice (Rs 1000), Bob (Rs 0), Chai Shop."""
    system = ledger.create_account("Cash In", "system")
    alice = ledger.create_account("Alice", "customer")
    bob = ledger.create_account("Bob", "customer")
    shop = ledger.create_account("Chai Shop", "merchant")
    ledger.transfer(system, alice, 100000)
    return {"system": system, "alice": alice, "bob": bob, "shop": shop}


@pytest.fixture
def client():
    return TestClient(app)