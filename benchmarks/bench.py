"""Deterministic seeded benchmark for orderbook-engine.

Run from the repository root:

    PYTHONPATH=src python3 benchmarks/bench.py

Scenarios: resting-order intake, crossing matches, a mixed random
flow (limits, markets, IOC/FOK, stops, icebergs, cancels, amends),
depth snapshots, event replay and slippage estimation.  All data is
seeded, so the workload is identical on every run; only timings vary.
"""

import random
import time

from orderbook_engine import (
    OrderBook,
    Side,
    TimeInForce,
    estimate_slippage,
    replay_events,
)

PRICES = [9700, 9800, 9900, 10000, 10100, 10200, 10300]
ACCOUNTS = [None, "alpha", "beta", "gamma"]


def timed(label, fn):
    start = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - start
    print(f"{label}: {elapsed:.3f}s")
    return elapsed, result


def resting_intake(count=20000):
    rng = random.Random(101)
    book = OrderBook()
    for _ in range(count):
        if rng.random() < 0.5:
            book.limit_buy(rng.randint(1, 20), rng.randint(9000, 9990))
        else:
            book.limit_sell(rng.randint(1, 20), rng.randint(10010, 11000))
    return book


def crossing_matches(count=10000):
    rng = random.Random(202)
    book = OrderBook()
    for _ in range(count):
        book.limit_sell(rng.randint(1, 10), 10000)
    for _ in range(count):
        book.limit_buy(rng.randint(1, 10), 10000)
    return book


def mixed_flow(events=50000, seed=303):
    rng = random.Random(seed)
    book = OrderBook(stp_mode="cancel_maker")
    for _ in range(events):
        roll = rng.random()
        side = rng.choice([Side.BUY, Side.SELL])
        quantity = rng.randint(1, 15)
        account = rng.choice(ACCOUNTS)
        if roll < 0.50:
            display = rng.randint(1, quantity) if rng.random() < 0.2 else None
            book.submit_order(
                side,
                quantity,
                price_cents=rng.choice(PRICES),
                account_id=account,
                display_quantity=display,
                post_only=rng.random() < 0.1,
            )
        elif roll < 0.65:
            book.submit_order(
                side,
                quantity,
                price_cents=rng.choice(PRICES),
                time_in_force=rng.choice([TimeInForce.IOC, TimeInForce.FOK]),
                account_id=account,
            )
        elif roll < 0.75:
            if side is Side.BUY:
                book.market_buy(quantity, account_id=account)
            else:
                book.market_sell(quantity, account_id=account)
        elif roll < 0.85:
            if side is Side.BUY:
                book.stop_market_buy(quantity, rng.choice(PRICES), account_id=account)
            else:
                book.stop_market_sell(quantity, rng.choice(PRICES), account_id=account)
        elif roll < 0.93:
            active = book.resting_orders()
            if active:
                book.cancel_order(rng.choice(active).order_id)
        else:
            active = book.resting_orders()
            if active:
                order = rng.choice(active)
                book.amend_order(
                    order.order_id,
                    new_quantity=order.filled + rng.randint(1, 15),
                )
    return book


def main():
    print("orderbook-engine benchmark (seeded, deterministic data)")
    _, resting = timed("submit 20000 resting limit orders", resting_intake)
    print(f"  resting book: {resting.open_order_count()} open orders")
    _, crossed = timed("match 10000 crossing orders", crossing_matches)
    print(f"  crossing book: {len(crossed.trades)} trades")
    _, mixed = timed("mixed random flow 50000 events", mixed_flow)
    print(f"  mixed book: {len(mixed.trades)} trades, "
          f"{mixed.open_order_count()} open orders, "
          f"{len(mixed.pending_stops())} pending stops")
    timed("depth snapshot x1000 (20000-order book)",
          lambda: [resting.depth(levels=10) for _ in range(1000)])
    events = mixed.event_log[:10000]
    timed("replay 10000 events", lambda: replay_events(events, stp_mode="cancel_maker"))
    timed(
        "slippage estimates x1000 (20000-order book)",
        lambda: [estimate_slippage(resting, Side.BUY, 25) for _ in range(1000)],
    )
    snap_book = mixed_flow(events=2000, seed=404)
    timed("snapshot_state x20 (2000-event book)",
          lambda: [snap_book.snapshot_state() for _ in range(20)])
    print("benchmark done.")


if __name__ == "__main__":
    main()
