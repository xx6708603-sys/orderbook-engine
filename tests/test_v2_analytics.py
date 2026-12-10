"""Analytics tests: hand-computed values plus brute-force references."""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from orderbook_engine import (  # noqa: E402
    OrderBook,
    Side,
    Trade,
    cumulative_depth,
    cumulative_volume,
    depth_summary,
    estimate_slippage,
    imbalance,
    largest_trades,
    ohlc,
    price_series,
    spread_bps,
    taker_side_volume,
    trade_statistics,
    volume_at_or_better,
    volume_by_price,
    vwap,
    vwap_series,
)


def make_trades(specs):
    """specs: list of (price, qty, taker_is_buy)."""
    trades = []
    for i, (price, qty, taker_buy) in enumerate(specs, start=1):
        buy_id = 100 + i
        sell_id = 200 + i
        trades.append(
            Trade(
                trade_id=i,
                price_cents=price,
                quantity=qty,
                buy_order_id=buy_id,
                sell_order_id=sell_id,
                maker_order_id=sell_id if taker_buy else buy_id,
                taker_order_id=buy_id if taker_buy else sell_id,
            )
        )
    return trades


def brute_vwap(trades):
    total_qty = 0
    total_value = 0
    for trade in trades:
        total_qty += trade.quantity
        total_value += trade.price_cents * trade.quantity
    return None if total_qty == 0 else total_value / total_qty


def brute_ohlc(trades, bucket_size):
    bars = []
    index = 0
    while index < len(trades):
        bucket = trades[index : index + bucket_size]
        prices = [t.price_cents for t in bucket]
        bars.append(
            (
                prices[0],
                max(prices),
                min(prices),
                prices[-1],
                sum(t.quantity for t in bucket),
                len(bucket),
            )
        )
        index += bucket_size
    return bars


def brute_slippage(book, side, quantity):
    """Per-unit expansion reference: flatten visible units, take the
    first ``quantity`` of them, and average by brute force."""
    snapshot = book.depth(levels=10000)
    levels = snapshot.asks if side is Side.BUY else snapshot.bids
    units = []
    for level in levels:
        units.extend([level.price_cents] * level.quantity)
    taken = units[:quantity]
    if not taken:
        return 0, None, None, 0
    return len(taken), sum(taken) / len(taken), taken[-1], sum(taken)


class TestVwap(unittest.TestCase):
    def test_vwap_hand_computed(self):
        trades = make_trades([(10000, 2, True), (10100, 3, True)])
        self.assertAlmostEqual(vwap(trades), (20000 + 30300) / 5)

    def test_vwap_empty_is_none(self):
        self.assertIsNone(vwap([]))

    def test_vwap_window_uses_last_n(self):
        trades = make_trades([(9000, 10, True), (10000, 1, True), (10200, 1, True)])
        self.assertAlmostEqual(vwap(trades, window=2), 10100.0)
        self.assertAlmostEqual(vwap(trades, window=99), brute_vwap(trades))

    def test_vwap_invalid_window_raises(self):
        with self.assertRaises(ValueError):
            vwap(make_trades([(10000, 1, True)]), window=0)

    def test_vwap_matches_brute_force_random(self):
        rng = random.Random(20261210)
        for _ in range(30):
            specs = [
                (rng.randint(9000, 11000), rng.randint(1, 20), rng.random() < 0.5)
                for _ in range(rng.randint(0, 40))
            ]
            trades = make_trades(specs)
            self.assertEqual(vwap(trades), brute_vwap(trades))
            if trades:
                window = rng.randint(1, len(trades))
                self.assertEqual(vwap(trades, window=window), brute_vwap(trades[-window:]))

    def test_vwap_series(self):
        trades = make_trades([(10000, 1, True), (10200, 1, True), (10400, 2, True)])
        series = vwap_series(trades, window=2)
        self.assertEqual(len(series), 3)
        self.assertAlmostEqual(series[0], 10000.0)
        self.assertAlmostEqual(series[1], 10100.0)
        self.assertAlmostEqual(series[2], (10200 + 20800) / 3)


class TestOhlc(unittest.TestCase):
    def test_ohlc_hand_computed(self):
        trades = make_trades(
            [(10000, 1, True), (10300, 2, True), (9900, 1, False), (10100, 4, True)]
        )
        bars = ohlc(trades, bucket_size=3)
        self.assertEqual(len(bars), 2)
        self.assertEqual(
            (bars[0].open_cents, bars[0].high_cents, bars[0].low_cents,
             bars[0].close_cents, bars[0].volume, bars[0].count),
            (10000, 10300, 9900, 9900, 4, 3),
        )
        self.assertEqual(bars[1].count, 1)
        self.assertEqual(bars[1].close_cents, 10100)

    def test_ohlc_empty(self):
        self.assertEqual(ohlc([]), [])

    def test_ohlc_invalid_bucket_raises(self):
        with self.assertRaises(ValueError):
            ohlc(make_trades([(10000, 1, True)]), bucket_size=0)

    def test_ohlc_matches_brute_force_random(self):
        rng = random.Random(7)
        for _ in range(30):
            specs = [
                (rng.randint(9000, 11000), rng.randint(1, 9), True)
                for _ in range(rng.randint(0, 50))
            ]
            trades = make_trades(specs)
            bucket = rng.randint(1, 12)
            expected = brute_ohlc(trades, bucket)
            actual = [
                (b.open_cents, b.high_cents, b.low_cents, b.close_cents, b.volume, b.count)
                for b in ohlc(trades, bucket_size=bucket)
            ]
            self.assertEqual(actual, expected)

    def test_ohlc_as_dict(self):
        bar = ohlc(make_trades([(10000, 2, True)]), bucket_size=5)[0]
        self.assertEqual(
            bar.as_dict(),
            {"open": 10000, "high": 10000, "low": 10000, "close": 10000,
             "volume": 2, "count": 1},
        )


class TestTradeStatistics(unittest.TestCase):
    def test_statistics_hand_computed(self):
        trades = make_trades([(10000, 2, True), (9900, 3, False), (10100, 1, True)])
        stats = trade_statistics(trades)
        self.assertEqual(stats.count, 3)
        self.assertEqual(stats.total_volume, 6)
        self.assertEqual(stats.total_value_cents, 20000 + 29700 + 10100)
        self.assertEqual(stats.min_price_cents, 9900)
        self.assertEqual(stats.max_price_cents, 10100)
        self.assertEqual(stats.first_price_cents, 10000)
        self.assertEqual(stats.last_price_cents, 10100)
        self.assertEqual(stats.price_range_cents, 200)
        self.assertAlmostEqual(stats.average_trade_size, 2.0)

    def test_statistics_empty(self):
        stats = trade_statistics([])
        self.assertEqual(stats.count, 0)
        self.assertIsNone(stats.vwap_cents)
        self.assertIsNone(stats.min_price_cents)
        self.assertIsNone(stats.average_trade_size)

    def test_volume_by_price(self):
        trades = make_trades([(10000, 2, True), (9900, 1, True), (10000, 3, False)])
        self.assertEqual(volume_by_price(trades), [(9900, 1), (10000, 5)])

    def test_taker_side_volume(self):
        trades = make_trades([(10000, 2, True), (10000, 3, False), (10000, 4, True)])
        self.assertEqual(taker_side_volume(trades), (6, 3))

    def test_cumulative_volume_and_price_series(self):
        trades = make_trades([(10000, 2, True), (10100, 3, True)])
        self.assertEqual(cumulative_volume(trades), [2, 5])
        self.assertEqual(price_series(trades), [10000, 10100])

    def test_largest_trades(self):
        trades = make_trades([(10000, 1, True), (10000, 9, True), (10000, 5, True)])
        largest = largest_trades(trades, count=2)
        self.assertEqual([t.quantity for t in largest], [9, 5])
        with self.assertRaises(ValueError):
            largest_trades(trades, count=0)


def sample_book():
    book = OrderBook()
    book.limit_buy(quantity=5, price_cents=9900)
    book.limit_buy(quantity=3, price_cents=9800)
    book.limit_sell(quantity=3, price_cents=10000)
    book.limit_sell(quantity=4, price_cents=10100)
    return book


class TestBookAnalytics(unittest.TestCase):
    def test_cumulative_depth(self):
        bids, asks = cumulative_depth(sample_book(), levels=10)
        self.assertEqual(bids, [(9900, 5), (9800, 8)])
        self.assertEqual(asks, [(10000, 3), (10100, 7)])

    def test_cumulative_depth_level_limit(self):
        bids, asks = cumulative_depth(sample_book(), levels=1)
        self.assertEqual(bids, [(9900, 5)])
        self.assertEqual(asks, [(10000, 3)])

    def test_imbalance_bid_heavy(self):
        book = sample_book()
        self.assertAlmostEqual(imbalance(book), (8 - 7) / 15)

    def test_imbalance_empty_book_zero(self):
        self.assertEqual(imbalance(OrderBook()), 0.0)

    def test_imbalance_one_sided(self):
        book = OrderBook()
        book.limit_buy(quantity=4, price_cents=9900)
        self.assertEqual(imbalance(book), 1.0)
        book2 = OrderBook()
        book2.limit_sell(quantity=4, price_cents=10100)
        self.assertEqual(imbalance(book2), -1.0)

    def test_spread_bps(self):
        book = sample_book()
        # spread 100, mid 9950 -> 100/9950*10000 bps
        self.assertAlmostEqual(spread_bps(book), 100 / 9950 * 10000)
        self.assertIsNone(spread_bps(OrderBook()))

    def test_volume_at_or_better(self):
        book = sample_book()
        self.assertEqual(volume_at_or_better(book, Side.BUY, 10000), 3)
        self.assertEqual(volume_at_or_better(book, "buy", 10100), 7)
        self.assertEqual(volume_at_or_better(book, Side.SELL, 9900), 5)
        self.assertEqual(volume_at_or_better(book, Side.SELL, 9800), 8)

    def test_depth_summary_keys(self):
        summary = depth_summary(sample_book())
        self.assertEqual(summary["best_bid_cents"], 9900)
        self.assertEqual(summary["best_ask_cents"], 10000)
        self.assertEqual(summary["spread_cents"], 100)
        self.assertEqual(summary["mid_price_cents"], 9950.0)
        self.assertEqual(summary["pending_stops"], 0)


class TestSlippage(unittest.TestCase):
    def test_slippage_buy_hand_computed(self):
        book = sample_book()
        estimate = estimate_slippage(book, Side.BUY, 5)
        self.assertEqual(estimate.filled_quantity, 5)
        self.assertEqual(estimate.unfilled_quantity, 0)
        self.assertAlmostEqual(estimate.avg_price_cents, (3 * 10000 + 2 * 10100) / 5)
        self.assertEqual(estimate.worst_price_cents, 10100)
        self.assertEqual(estimate.reference_price_cents, 9950.0)
        self.assertAlmostEqual(estimate.slippage_vs_mid_cents, 10040 - 9950)
        self.assertAlmostEqual(estimate.slippage_bps, 90 / 9950 * 10000)
        self.assertEqual(estimate.total_cost_cents, 50200)
        self.assertEqual(estimate.levels_consumed, 2)
        self.assertTrue(estimate.fully_fillable)

    def test_slippage_sell_sign_positive_when_worse(self):
        book = sample_book()
        estimate = estimate_slippage(book, Side.SELL, 6)
        # fills 5@9900 + 1@9800, avg below mid -> positive slippage
        self.assertAlmostEqual(estimate.avg_price_cents, (5 * 9900 + 9800) / 6)
        self.assertGreater(estimate.slippage_vs_mid_cents, 0)
        self.assertEqual(estimate.worst_price_cents, 9800)

    def test_slippage_partial_fill_reports_unfilled(self):
        book = sample_book()
        estimate = estimate_slippage(book, Side.BUY, 100)
        self.assertEqual(estimate.filled_quantity, 7)
        self.assertEqual(estimate.unfilled_quantity, 93)
        self.assertFalse(estimate.fully_fillable)

    def test_slippage_empty_opposite_side(self):
        book = OrderBook()
        book.limit_buy(quantity=5, price_cents=9900)
        estimate = estimate_slippage(book, Side.BUY, 3)
        self.assertEqual(estimate.filled_quantity, 0)
        self.assertIsNone(estimate.avg_price_cents)
        self.assertIsNone(estimate.slippage_vs_mid_cents)
        self.assertIsNone(estimate.reference_price_cents)

    def test_slippage_reference_falls_back_to_best_opposite(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10000)
        book.limit_sell(quantity=3, price_cents=10200)
        estimate = estimate_slippage(book, Side.BUY, 4)
        self.assertEqual(estimate.reference_price_cents, 10000.0)
        self.assertAlmostEqual(estimate.avg_price_cents, (30000 + 10200) / 4)
        self.assertAlmostEqual(estimate.slippage_vs_mid_cents, 10050 - 10000)

    def test_slippage_uses_visible_iceberg_quantity_only(self):
        book = OrderBook()
        book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        estimate = estimate_slippage(book, Side.BUY, 10)
        self.assertEqual(estimate.filled_quantity, 3)
        self.assertEqual(estimate.unfilled_quantity, 7)

    def test_slippage_does_not_modify_book(self):
        book = sample_book()
        before = book.depth(levels=100)
        estimate_slippage(book, Side.BUY, 50)
        after = book.depth(levels=100)
        self.assertEqual(before.bids, after.bids)
        self.assertEqual(before.asks, after.asks)
        self.assertEqual(book.trades, [])

    def test_slippage_invalid_inputs_raise(self):
        book = sample_book()
        with self.assertRaises(ValueError):
            estimate_slippage(book, Side.BUY, 0)
        with self.assertRaises(ValueError):
            estimate_slippage(book, "hold", 1)

    def test_slippage_string_side_accepted(self):
        estimate = estimate_slippage(sample_book(), "sell", 2)
        self.assertEqual(estimate.side, Side.SELL)
        self.assertEqual(estimate.filled_quantity, 2)

    def test_slippage_matches_brute_force_random_books(self):
        rng = random.Random(99)
        for _ in range(40):
            book = OrderBook()
            for _ in range(rng.randint(0, 15)):
                price = rng.randint(9500, 10500)
                qty = rng.randint(1, 12)
                if rng.random() < 0.5:
                    display = rng.randint(1, qty) if rng.random() < 0.3 else None
                    book.limit_buy(quantity=qty, price_cents=min(price, 9990),
                                   display_quantity=display)
                else:
                    display = rng.randint(1, qty) if rng.random() < 0.3 else None
                    book.limit_sell(quantity=qty, price_cents=max(price, 10010),
                                    display_quantity=display)
            for side in (Side.BUY, Side.SELL):
                quantity = rng.randint(1, 30)
                estimate = estimate_slippage(book, side, quantity)
                filled, avg, worst, cost = brute_slippage(book, side, quantity)
                self.assertEqual(estimate.filled_quantity, filled)
                self.assertEqual(estimate.avg_price_cents, avg)
                self.assertEqual(estimate.worst_price_cents, worst)
                self.assertEqual(estimate.total_cost_cents, cost)
                self.assertEqual(
                    estimate.unfilled_quantity, quantity - filled
                )


if __name__ == "__main__":
    unittest.main()
