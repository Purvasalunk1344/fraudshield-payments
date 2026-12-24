"""Load tester. Usage:
    python -m scripts.loadtest spread    --total 2000 --concurrency 50
    python -m scripts.loadtest hot       --total 2000 --concurrency 50
    python -m scripts.loadtest lifecycle --total 700  --concurrency 50
    python -m scripts.loadtest all
WARNING: this WIPES the database your server uses (the `payments` DB).
"""
import argparse
import asyncio
import random
import time
import uuid
from collections import Counter

import httpx

from app import ledger
from app.db import pool

BASE = "http://localhost:8000"
CUSTOMERS = 200
MERCHANTS = 200
START_BALANCE = 100_000_000   # Rs 10 lakh each, so nobody runs out of money
AMOUNT = 100                  # Rs 1 per payment


def setup():
    """Wipe everything and create a fresh bank."""
    with pool.connection() as conn:
        conn.execute(
            "TRUNCATE payment_operations, payment_events, payments, "
            "ledger_entries, transfers, accounts RESTART IDENTITY CASCADE"
        )
    system = ledger.create_account("Cash In", "system")
    ledger.create_account("Holds", "system")   # create now so the first requests don't fight over it
    customers = [ledger.create_account(f"cust-{i}", "customer") for i in range(CUSTOMERS)]
    merchants = [ledger.create_account(f"shop-{i}", "merchant") for i in range(MERCHANTS)]
    for c in customers:
        ledger.transfer(system, c, START_BALANCE)
    return customers, merchants


class Stats:
    def __init__(self):
        self.latencies = []      # seconds, one per HTTP request
        self.codes = Counter()   # status code -> how many


async def call(client, stats, path, body=None):
    """One timed POST with a fresh idempotency key."""
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    t0 = time.perf_counter()
    try:
        r = await client.post(path, json=body, headers=headers)
        code = r.status_code
    except httpx.HTTPError as e:
        r, code = None, type(e).__name__
    stats.latencies.append(time.perf_counter() - t0)
    stats.codes[code] += 1
    return r


async def spread(client, stats, customers, merchants):
    await call(client, stats, "/transfers", {
        "from_account": random.choice(customers),
        "to_account": random.choice(merchants),
        "amount": AMOUNT})


async def hot(client, stats, customers, merchants):
    await call(client, stats, "/transfers", {
        "from_account": random.choice(customers),
        "to_account": merchants[0],            # everybody pays the same shop
        "amount": AMOUNT})


async def lifecycle(client, stats, customers, merchants):
    r = await call(client, stats, "/payments", {
        "customer_account": random.choice(customers),
        "merchant_account": random.choice(merchants),
        "amount": AMOUNT})
    if r is None or r.status_code != 201:
        return
    pid = r.json()["payment_id"]
    await call(client, stats, f"/payments/{pid}/authorize")
    await call(client, stats, f"/payments/{pid}/capture")


SCENARIOS = {"spread": spread, "hot": hot, "lifecycle": lifecycle}


def pct(sorted_values, p):
    return sorted_values[min(len(sorted_values) - 1, int(len(sorted_values) * p / 100))]


async def drive(scenario, customers, merchants, total, concurrency):
    stats = Stats()
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency,
                          max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=BASE, timeout=60, limits=limits) as client:
        async def unit():
            async with sem:   # at most `concurrency` units run at once
                await SCENARIOS[scenario](client, stats, customers, merchants)

        start = time.perf_counter()
        await asyncio.gather(*(unit() for _ in range(total)))
        elapsed = time.perf_counter() - start
        inv = (await client.get("/admin/invariants")).json()
        pinv = (await client.get("/admin/payment-invariants")).json()
    return stats, elapsed, inv, pinv


async def run(scenario, total, concurrency):
    customers, merchants = setup()
    # warm-up: results thrown away
    await drive(scenario, customers, merchants, 30, min(10, concurrency))
    stats, elapsed, inv, pinv = await drive(scenario, customers, merchants, total, concurrency)

    lat = sorted(stats.latencies)
    ms = lambda s: f"{s * 1000:8.1f} ms"
    print(f"\n=== {scenario} | {total} units | concurrency {concurrency} ===")
    print(f"HTTP requests : {len(lat)}   time: {elapsed:.2f}s")
    print(f"Throughput    : {len(lat) / elapsed:8.1f} requests/sec"
          f"   ({total / elapsed:.1f} {'payments' if scenario == 'lifecycle' else 'transfers'}/sec)")
    print(f"Latency  p50  : {ms(pct(lat, 50))}")
    print(f"Latency  p95  : {ms(pct(lat, 95))}")
    print(f"Latency  p99  : {ms(pct(lat, 99))}")
    print(f"Latency  max  : {ms(lat[-1])}")
    print(f"Status codes  : {dict(stats.codes)}")
    print(f"Books balance : {inv['ok']}   Holds check: {pinv['ok']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=[*SCENARIOS, "all"])
    ap.add_argument("--total", type=int, default=2000)
    ap.add_argument("--concurrency", type=int, default=50)
    a = ap.parse_args()
    names = list(SCENARIOS) if a.scenario == "all" else [a.scenario]
    for name in names:
        total = a.total // 3 if name == "lifecycle" else a.total  # 3 requests per payment
        asyncio.run(run(name, total, a.concurrency))