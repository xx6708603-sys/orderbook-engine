"""Randomized tests: independent reference model, invariants, replay.

Three layers:

1. A naive list-based reference matching engine (written independently
   of the real one) is driven with the same seeded order flow as
   ``OrderBook`` for the v1 order types; trade lists and depth must
   agree after every event.
2. A full-feature random flow (stops, icebergs, post-only, STP modes,
   cancels, amends) asserts structural invariants and conservation
   after every event.
3. Replay and snapshot/restore equivalence: rebuilding from the event
   log or from a JSON round-tripped snapshot must reproduce depth,
   trades and subsequent behaviour exactly.
"""

import json
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from orderbook_engine import (  # noqa: E402
    OrderBook,
    OrderStatus,
    Side,
    TimeInForce,
    check_invariants,
    replay_events,
)


# ---------------------------------------------------------------------- #
# Independent reference model (v1 order types only)
# ---------------------------------------------------------------------- #


class ReferenceBook:
    """Naive price-time matching over a plain list of resting orders.

    Deliberately implemented with linear scans and explicit sorting --
    the opposite of the engine's dict/deque structure -- so agreement
    between the two is meaningful evidence.
    """

    def __init__(self):
        self.resting = []  # dicts: id, side, price, remaining, seq
        self.trades = []  # (price, qty, buy_id, sell_id)
        self.next_id = 1
        self.seq = 0

    def _best_maker(self, taker_side, limit_price):
        candidates = []
        for order in self.resting:
            if order["side"] is taker_side:
                continue
            if limit_price is not None:
                if taker_side is Side.BUY and order["price"] > limit_price:
                    continue
                if taker_side is Side.SELL and order["price"] < limit_price:
                    continue
            candidates.append(order)
        if not candidates:
            return None
        if taker_side is Side.BUY:
            candidates.sort(key=lambda o: (o["price"], o["seq"]))
        else:
            candidates.sort(key=lambda o: (-o["price"], o["seq"]))
        return candidates[0]

    def submit(self, side, quantity, price):
        """GTC limit when price is not None, market otherwise."""
        order_id = self.next_id
        self.next_id += 1
        self.seq += 1
        remaining = quantity
        while remaining > 0:
            maker = self._best_maker(side, price)
            if maker is None:
                break
            qty = min(remaining, maker["remaining"])
            maker["remaining"] -= qty
            remaining -= qty
            buy_id = order_id if side is Side.BUY else maker["id"]
            sell_id = maker["id"] if side is Side.BUY else order_id
            self.trades.append((maker["price"], qty, buy_id, sell_id))
            if maker["remaining"] == 0:
                self.resting.remove(maker)
        if remaining > 0 and price is not None:
            self.resting.append(
                {
                    "id": order_id,
                    "side": side,
                    "price": price,
                    "remaining": remaining,
                    "seq": self.seq,
                }
            )
        return order_id

    def cancel(self, order_id):
        for order in list(self.resting):
            if order["id"] == order_id:
                self.resting.remove(order)
                return True
        return False

    def depth(self):
        bids = {}
        asks = {}
        for order in self.resting:
            target = bids if order["side"] is Side.BUY else asks
            qty, count = target.get(order["price"], (0, 0))
            target[order["price"]] = (qty + order["remaining"], count + 1)
        bid_list = [(p, q, c) for p, (q, c) in sorted(bids.items(), reverse=True)]
        ask_list = [(p, q, c) for p, (q, c) in sorted(asks.items())]
        return bid_list, ask_list


def engine_depth(book):
    snap = book.depth(levels=10000)
    bids = [(lvl.price_cents, lvl.quantity, lvl.order_count) for lvl in snap.bids]
    asks = [(lvl.price_cents, lvl.quantity, lvl.order_count) for lvl in snap.asks]
    return bids, asks


def engine_trades(book):
    return [
        (t.price_cents, t.quantity, t.buy_order_id, t.sell_order_id)
        for t in book.trades
    ]


class TestReferenceModel(unittest.TestCase):
    def run_flow(self, seed, events=300):
        rng = random.Random(seed)
        book = OrderBook()
        reference = ReferenceBook()
        submitted_ids = []
        for step in range(events):
            action = rng.random()
            if action < 0.15 and submitted_ids:
                order_id = rng.choice(submitted_ids)
                engine_result = book.cancel_order(order_id)
                reference_result = reference.cancel(order_id)
                self.assertEqual(engine_result, reference_result, f"step {step}")
            elif action < 0.30:
                side = rng.choice([Side.BUY, Side.SELL])
                quantity = rng.randint(1, 12)
                order = book.market_buy(quantity) if side is Side.BUY else book.market_sell(quantity)
                reference_id = reference.submit(side, quantity, None)
                self.assertEqual(order.order_id, reference_id)
                submitted_ids.append(order.order_id)
            else:
                side = rng.choice([Side.BUY, Side.SELL])
                quantity = rng.randint(1, 12)
                price = rng.choice([9800, 9900, 10000, 10100, 10200])
                order = (
                    book.limit_buy(quantity, price)
                    if side is Side.BUY
                    else book.limit_sell(quantity, price)
                )
                reference_id = reference.submit(side, quantity, price)
                self.assertEqual(order.order_id, reference_id)
                submitted_ids.append(order.order_id)
            self.assertEqual(engine_trades(book), reference.trades, f"step {step}")
            self.assertEqual(engine_depth(book), reference.depth(), f"step {step}")
            self.assertEqual(check_invariants(book), [], f"step {step}")

    def test_reference_seed_1(self):
        self.run_flow(seed=1)

    def test_reference_seed_2(self):
        self.run_flow(seed=2)

    def test_reference_seed_3(self):
        self.run_flow(seed=3)

    def test_reference_seed_4(self):
        self.run_flow(seed=4)

    def test_reference_seed_5(self):
        self.run_flow(seed=5)

    def test_reference_seed_6(self):
        self.run_flow(seed=6)


# ---------------------------------------------------------------------- #
# Full-feature random flow
# ---------------------------------------------------------------------- #

PRICES = [9700, 9800, 9900, 10000, 10100, 10200, 10300]
ACCOUNTS = [None, "alpha", "beta", 7]


def random_event(rng, book):
    roll = rng.random()
    active = [o for o in book.all_orders() if o.is_active]
    if roll < 0.08 and active:
        book.cancel_order(rng.choice(active).order_id)
        return
    if roll < 0.16 and active:
        order = rng.choice(active)
        choice = rng.random()
        if choice < 0.4:
            book.amend_order(
                order.order_id,
                new_quantity=order.filled + rng.randint(1, 12),
            )
        elif choice < 0.7 and order.price_cents is not None:
            book.amend_order(order.order_id, new_price_cents=rng.choice(PRICES))
        elif order.is_pending_stop:
            book.amend_order(
                order.order_id, new_stop_price_cents=rng.choice(PRICES)
            )
        else:
            book.amend_order(
                order.order_id,
                new_quantity=order.filled + rng.randint(1, 12),
                new_price_cents=rng.choice(PRICES),
            )
        return

    side = rng.choice([Side.BUY, Side.SELL])
    quantity = rng.randint(1, 12)
    account = rng.choice(ACCOUNTS)
    kind = rng.random()
    if kind < 0.45:
        display = rng.randint(1, quantity) if rng.random() < 0.3 else None
        book.submit_order(
            side,
            quantity,
            price_cents=rng.choice(PRICES),
            account_id=account,
            display_quantity=display,
            post_only=rng.random() < 0.15,
        )
    elif kind < 0.60:
        tif = rng.choice([TimeInForce.IOC, TimeInForce.FOK])
        display = rng.randint(1, quantity) if rng.random() < 0.2 else None
        book.submit_order(
            side,
            quantity,
            price_cents=rng.choice(PRICES),
            time_in_force=tif,
            account_id=account,
            display_quantity=display,
        )
    elif kind < 0.72:
        if side is Side.BUY:
            book.market_buy(quantity, account_id=account)
        else:
            book.market_sell(quantity, account_id=account)
    elif kind < 0.86:
        stop_price = rng.choice(PRICES)
        if side is Side.BUY:
            book.stop_market_buy(quantity, stop_price, account_id=account)
        else:
            book.stop_market_sell(quantity, stop_price, account_id=account)
    else:
        stop_price = rng.choice(PRICES)
        limit_price = rng.choice(PRICES)
        display = rng.randint(1, quantity) if rng.random() < 0.25 else None
        if side is Side.BUY:
            book.stop_limit_buy(
                quantity, limit_price, stop_price,
                account_id=account, display_quantity=display,
            )
        else:
            book.stop_limit_sell(
                quantity, limit_price, stop_price,
                account_id=account, display_quantity=display,
            )


def assert_conservation(test_case, book):
    buy_filled = sum(o.filled for o in book.all_orders() if o.side is Side.BUY)
    sell_filled = sum(o.filled for o in book.all_orders() if o.side is Side.SELL)
    traded = sum(t.quantity for t in book.trades)
    test_case.assertEqual(buy_filled, traded)
    test_case.assertEqual(sell_filled, traded)


class TestFullFeatureRandomFlow(unittest.TestCase):
    def run_flow(self, seed, stp_mode, events=250):
        rng = random.Random(seed)
        book = OrderBook(stp_mode=stp_mode)
        for step in range(events):
            random_event(rng, book)
            violations = check_invariants(book)
            self.assertEqual(violations, [], f"seed {seed} step {step}: {violations}")
            assert_conservation(self, book)
        return book

    def test_flow_none_mode(self):
        self.run_flow(seed=11, stp_mode="none")

    def test_flow_cancel_taker(self):
        self.run_flow(seed=12, stp_mode="cancel_taker")

    def test_flow_cancel_maker(self):
        self.run_flow(seed=13, stp_mode="cancel_maker")

    def test_flow_cancel_both(self):
        self.run_flow(seed=14, stp_mode="cancel_both")

    def test_flow_second_seed_set(self):
        for seed, mode in [(21, "none"), (22, "cancel_maker"), (23, "cancel_both")]:
            self.run_flow(seed=seed, stp_mode=mode, events=180)


class TestReplayAndRestore(unittest.TestCase):
    def build_book(self, seed, stp_mode):
        rng = random.Random(seed)
        book = OrderBook(stp_mode=stp_mode)
        for _ in range(200):
            random_event(rng, book)
        self.assertEqual(check_invariants(book), [])
        return book

    def assert_books_equivalent(self, first, second):
        self.assertEqual(engine_depth(first), engine_depth(second))
        self.assertEqual(first.trades, second.trades)
        self.assertEqual(first.last_trade_price, second.last_trade_price)
        self.assertEqual(
            [(o.order_id, o.status, o.filled, o.remaining) for o in first.all_orders()],
            [(o.order_id, o.status, o.filled, o.remaining) for o in second.all_orders()],
        )
        self.assertEqual(
            [o.order_id for o in first.pending_stops()],
            [o.order_id for o in second.pending_stops()],
        )
        self.assertEqual(check_invariants(second), [])

    def test_replay_equivalence_none(self):
        book = self.build_book(seed=31, stp_mode="none")
        replayed = replay_events(book.event_log, stp_mode="none")
        self.assert_books_equivalent(book, replayed)

    def test_replay_equivalence_cancel_maker(self):
        book = self.build_book(seed=32, stp_mode="cancel_maker")
        replayed = replay_events(book.event_log, stp_mode="cancel_maker")
        self.assert_books_equivalent(book, replayed)

    def test_replay_equivalence_cancel_both(self):
        book = self.build_book(seed=33, stp_mode="cancel_both")
        replayed = replay_events(book.event_log, stp_mode="cancel_both")
        self.assert_books_equivalent(book, replayed)

    def test_replay_includes_rejected_submits(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10000)
        rejected = book.limit_buy(quantity=9, price_cents=10000,
                                  time_in_force=TimeInForce.FOK)
        self.assertEqual(rejected.status, OrderStatus.REJECTED)
        book.limit_buy(quantity=3, price_cents=10000)
        replayed = replay_events(book.event_log)
        self.assert_books_equivalent(book, replayed)
        # The rejected FOK consumed an id in both books.
        self.assertEqual(
            [o.order_id for o in replayed.all_orders()],
            [o.order_id for o in book.all_orders()],
        )

    def test_replay_unknown_event_raises(self):
        with self.assertRaises(ValueError):
            replay_events([{"event": "teleport"}])

    def test_restore_equivalence(self):
        book = self.build_book(seed=41, stp_mode="cancel_taker")
        state = json.loads(json.dumps(book.snapshot_state()))
        restored = OrderBook.restore(state)
        self.assert_books_equivalent(book, restored)

    def test_restore_continuation_equivalence(self):
        book = self.build_book(seed=42, stp_mode="cancel_maker")
        restored = OrderBook.restore(json.loads(json.dumps(book.snapshot_state())))
        rng = random.Random(4242)
        for _ in range(40):
            # Drive both books with the same deterministic continuation.
            side = rng.choice([Side.BUY, Side.SELL])
            quantity = rng.randint(1, 8)
            price = rng.choice(PRICES)
            account = rng.choice(ACCOUNTS)
            first = book.submit_order(side, quantity, price_cents=price,
                                      account_id=account)
            second = restored.submit_order(side, quantity, price_cents=price,
                                           account_id=account)
            self.assertEqual(first.order_id, second.order_id)
            self.assertEqual(first.status, second.status)
            self.assertEqual(book.trades, restored.trades)
        self.assert_books_equivalent(book, restored)

    def test_snapshot_is_json_serializable(self):
        book = self.build_book(seed=43, stp_mode="none")
        text = json.dumps(book.snapshot_state())
        self.assertIn('"version": 2', text)

    def test_restore_rejects_bad_version(self):
        book = OrderBook()
        state = book.snapshot_state()
        state["version"] = 99
        with self.assertRaises(ValueError):
            OrderBook.restore(state)

    def test_restore_rejects_malformed_state(self):
        with self.assertRaises(ValueError):
            OrderBook.restore({"version": 2})
        with self.assertRaises(ValueError):
            OrderBook.restore("not a dict")  # type: ignore[arg-type]

    def test_snapshot_preserves_iceberg_display_state(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        book.limit_buy(quantity=2, price_cents=10000)
        restored = OrderBook.restore(json.loads(json.dumps(book.snapshot_state())))
        restored_ice = restored.get_order(ice.order_id)
        self.assertEqual(restored_ice.display_remaining, 1)
        self.assertEqual(restored_ice.remaining, 8)
        self.assertEqual(restored.depth().asks[0].quantity, 1)


class TestInvariantCheckerDetectsCorruption(unittest.TestCase):
    def test_healthy_book_has_no_violations(self):
        book = OrderBook()
        book.limit_buy(quantity=3, price_cents=9900)
        book.limit_sell(quantity=3, price_cents=10100)
        self.assertEqual(check_invariants(book), [])

    def test_detects_crossed_book(self):
        book = OrderBook()
        book.limit_buy(quantity=1, price_cents=9900)
        book.limit_sell(quantity=1, price_cents=10100)
        # Corrupt the level price directly to simulate an engine bug.
        order = book.resting_orders(Side.BUY)[0]
        order.price_cents = 10200
        violations = check_invariants(book)
        self.assertTrue(any("price" in v or "crossed" in v for v in violations))

    def test_detects_fill_mismatch(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=5, price_cents=10000)
        book.all_orders()[0].filled = 99
        violations = check_invariants(book)
        self.assertTrue(any("filled" in v for v in violations))


if __name__ == "__main__":
    unittest.main()
