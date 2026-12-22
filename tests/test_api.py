from app import ledger


def test_create_transfer_returns_201(client, world):
    r = client.post("/transfers", json={
        "from_account": world["alice"], "to_account": world["shop"], "amount": 30000})
    assert r.status_code == 201
    assert ledger.get_balance(world["shop"]) == 30000


def test_overdraft_returns_422(client, world):
    r = client.post("/transfers", json={
        "from_account": world["alice"], "to_account": world["shop"], "amount": 99999999})
    assert r.status_code == 422


def test_unknown_account_returns_404(client, world):
    r = client.post("/transfers", json={
        "from_account": world["alice"], "to_account": 99999, "amount": 100})
    assert r.status_code == 404


def test_negative_amount_rejected(client, world):
    r = client.post("/transfers", json={
        "from_account": world["alice"], "to_account": world["shop"], "amount": -5})
    assert r.status_code == 422


def test_statement_pagination(client, world):
    for _ in range(5):
        ledger.transfer(world["alice"], world["shop"], 100)
    # Alice has 6 entries: 1 funding + 5 payments
    page1 = client.get(f"/accounts/{world['alice']}/statement?limit=4").json()
    assert len(page1["entries"]) == 4
    assert page1["next_cursor"] is not None

    page2 = client.get(
        f"/accounts/{world['alice']}/statement?limit=4&before_id={page1['next_cursor']}"
    ).json()
    assert len(page2["entries"]) == 2
    assert page2["next_cursor"] is None

    ids = [e["entry_id"] for e in page1["entries"] + page2["entries"]]
    assert len(set(ids)) == 6  # no entry repeated or missed