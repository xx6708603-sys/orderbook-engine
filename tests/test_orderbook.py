"""Unit tests for the order book matching engine (unittest, stdlib only)."""

import os
import sys
import unittest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src")
)

from orderbook_engine import (  # noqa: E402
    OrderBook,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)


class TestPriceTimePriority(unittest.TestCase):
    def test_buy_matches_lowest_ask_first(self):
        book = OrderBook()
        expensive = book.limit_sell(quantity=5, price_cents=10100)
        cheap = book.limit_sell(quantity=5, price_cents=10000)
        buy = book.limit_buy(quantity=5, price_cents=10100)
        self.assertEqual(buy.status, OrderStatus.FILLED)
        self.assertEqual(cheap.status, OrderStatus.FILLED)
        self.assertEqual(expensive.status, OrderStatus.OPEN)
        self.assertEqual(book.trades[0].price_cents, 10000)

    def test_sell_matches_highest_bid_first(self):
        book = OrderBook()
        low = book.limit_buy(quantity=5, price_cents=9900)
        high = book.limit_buy(quantity=5, price_cents=10000)
        sell = book.limit_sell(quantity=5, price_cents=9900)
        self.assertEqual(sell.status, OrderStatus.FILLED)
        self.assertEqual(high.status, OrderStatus.FILLED)
        self.assertEqual(low.status, OrderStatus.OPEN)
        self.assertEqual(book.trades[0].price_cents, 10000)

    def test_same_price_time_priority_fifo(self):
        book = OrderBook()
        first = book.limit_sell(quantity=5, price_cents=10000)
        second = book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=5, price_cents=10000)
        self.assertEqual(first.status, OrderStatus.FILLED)
        self.assertEqual(second.status, OrderStatus.OPEN)
        self.assertEqual(book.trades[0].sell_order_id, first.order_id)

    def test_same_price_fifo_partial_across_queue(self):
        book = OrderBook()
        first = book.limit_buy(quantity=3, price_cents=10000)
        second = book.limit_buy(quantity=3, price_cents=10000)
        sell = book.limit_sell(quantity=4, price_cents=10000)
        self.assertEqual(sell.status, OrderStatus.FILLED)
        self.assertEqual(first.status, OrderStatus.FILLED)
        self.assertEqual(second.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(second.filled, 1)
        self.assertEqual(second.remaining, 2)

    def test_trade_price_is_maker_price(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        # Taker is willing to pay 10500 but trades at the maker's 10000.
        book.limit_buy(quantity=5, price_cents=10500)
        self.assertEqual(book.trades[0].price_cents, 10000)


class TestPartialAndFullFills(unittest.TestCase):
    def test_partial_fill_of_resting_order(self):
        book = OrderBook()
        resting = book.limit_sell(quantity=10, price_cents=10000)
        buy = book.limit_buy(quantity=4, price_cents=10000)
        self.assertEqual(buy.status, OrderStatus.FILLED)
        self.assertEqual(resting.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(resting.remaining, 6)

    def test_partial_fill_of_taker_rests_remainder(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10000)
        buy = book.limit_buy(quantity=10, price_cents=10000)
        self.assertEqual(buy.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(buy.filled, 3)
        self.assertEqual(buy.remaining, 7)
        self.assertEqual(book.best_bid(), 10000)
        snap = book.depth()
        self.assertEqual(snap.bids[0].quantity, 7)
        self.assertEqual(snap.asks, [])

    def test_sweep_multiple_price_levels(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        book.limit_sell(quantity=2, price_cents=10100)
        book.limit_sell(quantity=2, price_cents=10200)
        buy = book.limit_buy(quantity=5, price_cents=10200)
        self.assertEqual(buy.status, OrderStatus.FILLED)
        self.assertEqual([t.price_cents for t in book.trades], [10000, 10100, 10200])
        self.assertEqual([t.quantity for t in book.trades], [2, 2, 1])
        self.assertEqual(book.best_ask(), 10200)

    def test_limit_order_does_not_cross_beyond_limit(self):
        book = OrderBook()
        ask = book.limit_sell(quantity=5, price_cents=10100)
        buy = book.limit_buy(quantity=5, price_cents=10000)
        self.assertEqual(buy.status, OrderStatus.OPEN)
        self.assertEqual(ask.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])
        self.assertEqual(book.spread_cents(), 100)


class TestFOK(unittest.TestCase):
    def test_fok_rejected_when_quantity_insufficient(self):
        book = OrderBook()
        resting = book.limit_sell(quantity=3, price_cents=10000)
        fok = book.limit_buy(
            quantity=5, price_cents=10000, time_in_force=TimeInForce.FOK
        )
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(fok.filled, 0)
        self.assertEqual(book.trades, [])
        # Book must be untouched by the rejected FOK.
        self.assertEqual(resting.status, OrderStatus.OPEN)
        self.assertEqual(resting.filled, 0)
        self.assertEqual(book.depth().asks[0].quantity, 3)

    def test_fok_fills_completely_across_levels(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        book.limit_sell(quantity=3, price_cents=10100)
        fok = book.limit_buy(
            quantity=5, price_cents=10100, time_in_force=TimeInForce.FOK
        )
        self.assertEqual(fok.status, OrderStatus.FILLED)
        self.assertEqual(len(book.trades), 2)
        self.assertEqual(book.depth().asks, [])

    def test_fok_rejected_when_limit_excludes_needed_levels(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        book.limit_sell(quantity=3, price_cents=10100)
        # Only 2 are crossable at <= 10000; FOK for 5 must reject.
        fok = book.limit_buy(
            quantity=5, price_cents=10000, time_in_force=TimeInForce.FOK
        )
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(book.trades, [])

    def test_fok_sell_rejected_on_empty_book(self):
        book = OrderBook()
        fok = book.limit_sell(
            quantity=1, price_cents=10000, time_in_force=TimeInForce.FOK
        )
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(book.trades, [])


class TestIOC(unittest.TestCase):
    def test_ioc_partial_remainder_cancelled_not_resting(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10000)
        ioc = book.limit_buy(
            quantity=10, price_cents=10000, time_in_force=TimeInForce.IOC
        )
        self.assertEqual(ioc.filled, 3)
        self.assertEqual(ioc.status, OrderStatus.CANCELLED)
        self.assertEqual(book.depth().bids, [])  # remainder did not rest

    def test_ioc_no_cross_cancelled_with_no_trades(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10100)
        ioc = book.limit_buy(
            quantity=3, price_cents=10000, time_in_force=TimeInForce.IOC
        )
        self.assertEqual(ioc.filled, 0)
        self.assertEqual(ioc.status, OrderStatus.CANCELLED)
        self.assertEqual(book.trades, [])
        self.assertEqual(book.depth().bids, [])

    def test_ioc_full_fill(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        ioc = book.limit_buy(
            quantity=5, price_cents=10000, time_in_force=TimeInForce.IOC
        )
        self.assertEqual(ioc.status, OrderStatus.FILLED)


class TestMarketOrders(unittest.TestCase):
    def test_market_buy_on_empty_book_rejected(self):
        book = OrderBook()
        order = book.market_buy(quantity=5)
        self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(order.filled, 0)
        self.assertEqual(book.trades, [])

    def test_market_sell_on_empty_book_rejected(self):
        book = OrderBook()
        order = book.market_sell(quantity=5)
        self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(book.trades, [])

    def test_market_buy_fills_at_best_ask(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10050)
        book.limit_sell(quantity=5, price_cents=10000)
        order = book.market_buy(quantity=3)
        self.assertEqual(order.status, OrderStatus.FILLED)
        self.assertEqual(book.trades[0].price_cents, 10000)
        self.assertEqual(book.trades[0].quantity, 3)

    def test_market_buy_partial_remainder_cancelled(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        order = book.market_buy(quantity=5)
        self.assertEqual(order.filled, 2)
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(book.depth().bids, [])  # market orders never rest

    def test_market_sell_sweeps_bids_down(self):
        book = OrderBook()
        book.limit_buy(quantity=2, price_cents=10000)
        book.limit_buy(quantity=2, price_cents=9900)
        order = book.market_sell(quantity=3)
        self.assertEqual(order.status, OrderStatus.FILLED)
        self.assertEqual([t.price_cents for t in book.trades], [10000, 9900])


class TestCancel(unittest.TestCase):
    def test_cancel_open_order_removes_from_book(self):
        book = OrderBook()
        order = book.limit_buy(quantity=5, price_cents=10000)
        self.assertTrue(book.cancel_order(order.order_id))
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(book.depth().bids, [])
        self.assertIsNone(book.best_bid())

    def test_cancel_partially_filled_order(self):
        book = OrderBook()
        resting = book.limit_sell(quantity=10, price_cents=10000)
        book.limit_buy(quantity=4, price_cents=10000)
        self.assertEqual(resting.status, OrderStatus.PARTIALLY_FILLED)
        self.assertTrue(book.cancel_order(resting.order_id))
        self.assertEqual(resting.status, OrderStatus.CANCELLED)
        self.assertEqual(resting.filled, 4)  # fills so far are kept
        self.assertEqual(book.depth().asks, [])

    def test_cancel_filled_or_unknown_order_returns_false(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        filled = book.limit_buy(quantity=5, price_cents=10000)
        self.assertFalse(book.cancel_order(filled.order_id))
        self.assertFalse(book.cancel_order(999999))

    def test_cancel_one_order_leaves_same_level_others(self):
        book = OrderBook()
        first = book.limit_sell(quantity=5, price_cents=10000)
        second = book.limit_sell(quantity=5, price_cents=10000)
        self.assertTrue(book.cancel_order(first.order_id))
        snap = book.depth()
        self.assertEqual(snap.asks[0].quantity, 5)
        self.assertEqual(snap.asks[0].order_count, 1)
        buy = book.limit_buy(quantity=5, price_cents=10000)
        self.assertEqual(buy.status, OrderStatus.FILLED)
        self.assertEqual(second.status, OrderStatus.FILLED)


class TestDepthSnapshot(unittest.TestCase):
    def test_depth_aggregates_same_price(self):
        book = OrderBook()
        book.limit_buy(quantity=3, price_cents=10000)
        book.limit_buy(quantity=4, price_cents=10000)
        book.limit_buy(quantity=2, price_cents=9900)
        snap = book.depth()
        self.assertEqual(len(snap.bids), 2)
        self.assertEqual(snap.bids[0].price_cents, 10000)
        self.assertEqual(snap.bids[0].quantity, 7)
        self.assertEqual(snap.bids[0].order_count, 2)
        self.assertEqual(snap.bids[1].price_cents, 9900)

    def test_depth_best_first_and_level_limit(self):
        book = OrderBook()
        for price in (10100, 10000, 10200, 10300):
            book.limit_sell(quantity=1, price_cents=price)
        snap = book.depth(levels=2)
        self.assertEqual([lvl.price_cents for lvl in snap.asks], [10000, 10100])
        full = book.depth(levels=10)
        self.assertEqual(
            [lvl.price_cents for lvl in full.asks], [10000, 10100, 10200, 10300]
        )

    def test_depth_reflects_partial_fill_remaining(self):
        book = OrderBook()
        book.limit_sell(quantity=10, price_cents=10000)
        book.limit_buy(quantity=4, price_cents=10000)
        snap = book.depth()
        self.assertEqual(snap.asks[0].quantity, 6)


class TestTradeRecordsAndValidation(unittest.TestCase):
    def test_trade_record_fields(self):
        book = OrderBook()
        sell = book.limit_sell(quantity=5, price_cents=10000)
        buy = book.limit_buy(quantity=5, price_cents=10000)
        (trade,) = book.trades
        self.assertEqual(trade.price_cents, 10000)
        self.assertEqual(trade.quantity, 5)
        self.assertEqual(trade.buy_order_id, buy.order_id)
        self.assertEqual(trade.sell_order_id, sell.order_id)
        self.assertEqual(trade.maker_order_id, sell.order_id)
        self.assertEqual(trade.taker_order_id, buy.order_id)
        self.assertEqual(book.trades_for(buy.order_id), [trade])

    def test_invalid_quantity_rejected(self):
        book = OrderBook()
        for qty in (0, -3):
            order = book.limit_buy(quantity=qty, price_cents=10000)
            self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(book.depth().bids, [])

    def test_invalid_limit_price_rejected(self):
        book = OrderBook()
        for price in (0, -100, None):
            order = book.submit_order(
                Side.BUY, quantity=1, price_cents=price, order_type=OrderType.LIMIT
            )
            self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(book.depth().bids, [])

    def test_market_order_with_price_rejected(self):
        book = OrderBook()
        order = book.submit_order(
            Side.BUY, quantity=1, price_cents=10000, order_type=OrderType.MARKET
        )
        self.assertEqual(order.status, OrderStatus.REJECTED)

    def test_duplicate_order_id_rejected_original_kept(self):
        book = OrderBook()
        first = book.limit_buy(quantity=5, price_cents=10000, order_id=42)
        dup = book.limit_buy(quantity=5, price_cents=9900, order_id=42)
        self.assertEqual(dup.status, OrderStatus.REJECTED)
        self.assertIs(book.get_order(42), first)
        self.assertEqual(first.status, OrderStatus.OPEN)

    def test_auto_order_ids_are_unique_and_increasing(self):
        book = OrderBook()
        a = book.limit_buy(quantity=1, price_cents=10000)
        b = book.limit_sell(quantity=1, price_cents=10100)
        self.assertLess(a.order_id, b.order_id)


if __name__ == "__main__":
    unittest.main()
