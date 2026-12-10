"""v2 order-type tests: stops, icebergs, post-only, STP, amend, accounts."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from orderbook_engine import (  # noqa: E402
    OrderBook,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
    check_invariants,
)


def trade_tuples(book):
    return [(t.price_cents, t.quantity, t.buy_order_id, t.sell_order_id) for t in book.trades]


class TestAccountAttribution(unittest.TestCase):
    def test_account_id_stored_on_order(self):
        book = OrderBook()
        order = book.limit_buy(quantity=5, price_cents=10000, account_id="alice")
        self.assertEqual(order.account_id, "alice")
        self.assertIs(book.get_order(order.order_id).account_id, "alice")

    def test_account_id_defaults_to_none(self):
        book = OrderBook()
        self.assertIsNone(book.limit_buy(quantity=1, price_cents=10000).account_id)

    def test_int_account_id_accepted(self):
        book = OrderBook()
        order = book.market_buy(quantity=1, account_id=42)
        self.assertEqual(order.account_id, 42)

    def test_unhashable_account_id_rejected(self):
        book = OrderBook()
        order = book.limit_buy(quantity=1, price_cents=10000, account_id=["x"])
        self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(book.depth().bids, [])

    def test_all_wrappers_accept_account_id(self):
        book = OrderBook()
        self.assertEqual(book.limit_sell(1, 10100, account_id="s").account_id, "s")
        self.assertEqual(book.market_sell(1, account_id="s").account_id, "s")
        self.assertEqual(book.stop_market_buy(1, 11000, account_id="s").account_id, "s")
        self.assertEqual(
            book.stop_limit_sell(1, 9000, 9500, account_id="s").account_id, "s"
        )


class TestStopOrders(unittest.TestCase):
    def test_stop_buy_triggers_on_trade_at_stop_price(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        stop = book.stop_market_buy(quantity=2, stop_price_cents=10000)
        self.assertEqual(stop.status, OrderStatus.OPEN)
        self.assertEqual(book.pending_stops(), [stop])
        book.limit_buy(quantity=1, price_cents=10000)
        self.assertEqual(stop.status, OrderStatus.FILLED)
        self.assertTrue(stop.triggered)
        self.assertEqual(stop.triggered_stop_price, 10000)
        self.assertEqual(stop.original_order_type, OrderType.STOP_MARKET)
        self.assertEqual(stop.order_type, OrderType.MARKET)
        self.assertEqual(book.pending_stops(), [])
        self.assertEqual(check_invariants(book), [])

    def test_stop_sell_triggers_on_trade_at_or_below(self):
        book = OrderBook()
        book.limit_buy(quantity=5, price_cents=10000)
        stop = book.stop_market_sell(quantity=2, stop_price_cents=10000)
        book.limit_sell(quantity=1, price_cents=10000)
        self.assertEqual(stop.status, OrderStatus.FILLED)
        self.assertEqual(stop.filled, 2)

    def test_stop_does_not_trigger_before_first_trade(self):
        book = OrderBook()
        stop = book.stop_market_buy(quantity=1, stop_price_cents=1)
        self.assertEqual(stop.status, OrderStatus.OPEN)
        self.assertEqual(book.pending_stops(), [stop])
        self.assertIsNone(book.last_trade_price)

    def test_stop_not_triggered_by_resting_prices_only(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        book.limit_sell(quantity=5, price_cents=12000)
        stop = book.stop_market_buy(quantity=1, stop_price_cents=11000)
        book.limit_buy(quantity=1, price_cents=10000)  # last trade 10000 < 11000
        self.assertEqual(stop.status, OrderStatus.OPEN)
        self.assertEqual(book.pending_stops(), [stop])

    def test_stop_triggers_immediately_when_condition_already_met(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10000)  # last trade 10000
        stop = book.stop_market_buy(quantity=2, stop_price_cents=9900)
        self.assertTrue(stop.triggered)
        self.assertEqual(stop.status, OrderStatus.FILLED)
        self.assertEqual(book.pending_stops(), [])

    def test_stop_limit_rests_remainder_after_trigger(self):
        book = OrderBook()
        book.limit_sell(quantity=1, price_cents=10000)
        book.limit_sell(quantity=5, price_cents=10500)
        stop = book.stop_limit_buy(quantity=4, price_cents=10000, stop_price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10000)
        # Stop triggered, its limit 10000 cannot reach the 10500 ask: rests.
        self.assertTrue(stop.triggered)
        self.assertEqual(stop.order_type, OrderType.LIMIT)
        self.assertEqual(stop.status, OrderStatus.OPEN)
        self.assertEqual(book.best_bid(), 10000)

    def test_stop_limit_partial_then_rest(self):
        book = OrderBook()
        book.limit_sell(quantity=3, price_cents=10000)
        stop = book.stop_limit_buy(quantity=5, price_cents=10000, stop_price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10000)
        self.assertEqual(stop.filled, 2)
        self.assertEqual(stop.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(book.depth().bids[0].quantity, 3)

    def test_stop_market_no_liquidity_at_trigger_cancelled(self):
        book = OrderBook()
        book.limit_sell(quantity=1, price_cents=10000)
        stop = book.stop_market_buy(quantity=3, stop_price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10000)  # consumes the only ask
        self.assertTrue(stop.triggered)
        self.assertEqual(stop.status, OrderStatus.CANCELLED)
        self.assertEqual(stop.filled, 0)
        self.assertEqual(book.depth().bids, [])

    def test_pending_stop_cancellable(self):
        book = OrderBook()
        stop = book.stop_market_sell(quantity=1, stop_price_cents=9000)
        self.assertTrue(book.cancel_order(stop.order_id))
        self.assertEqual(stop.status, OrderStatus.CANCELLED)
        self.assertEqual(book.pending_stops(), [])
        self.assertFalse(book.cancel_order(stop.order_id))

    def test_stop_cascade_buys_ascending(self):
        book = OrderBook()
        book.limit_sell(quantity=10, price_cents=10000)
        book.limit_sell(quantity=10, price_cents=10100)
        later = book.stop_market_buy(quantity=1, stop_price_cents=10100)
        earlier = book.stop_market_buy(quantity=1, stop_price_cents=10000)
        book.limit_buy(quantity=11, price_cents=10100)  # prints 10000 then 10100
        self.assertEqual(earlier.status, OrderStatus.FILLED)
        self.assertEqual(later.status, OrderStatus.FILLED)
        takers = [t.taker_order_id for t in book.trades]
        self.assertLess(takers.index(earlier.order_id), takers.index(later.order_id))
        self.assertEqual(check_invariants(book), [])

    def test_stop_cascade_sells_descending(self):
        book = OrderBook()
        book.limit_buy(quantity=10, price_cents=10000)
        book.limit_buy(quantity=10, price_cents=9900)
        lower = book.stop_market_sell(quantity=1, stop_price_cents=9900)
        higher = book.stop_market_sell(quantity=1, stop_price_cents=10000)
        book.limit_sell(quantity=11, price_cents=9900)
        takers = [t.taker_order_id for t in book.trades]
        self.assertLess(takers.index(higher.order_id), takers.index(lower.order_id))

    def test_triggered_stop_can_trigger_another_stop(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        book.limit_sell(quantity=2, price_cents=10200)
        first = book.stop_market_buy(quantity=3, stop_price_cents=10000)
        second = book.stop_market_buy(quantity=1, stop_price_cents=10200)
        book.limit_buy(quantity=1, price_cents=10000)
        # first buys 1@10000 + 2@10200, printing 10200 which fires second.
        self.assertEqual(first.status, OrderStatus.FILLED)
        self.assertEqual(second.status, OrderStatus.CANCELLED)  # no asks left
        self.assertTrue(second.triggered)

    def test_stop_validation(self):
        book = OrderBook()
        cases = [
            book.submit_order(Side.BUY, 1, None, OrderType.STOP_MARKET,
                              TimeInForce.GTC, None, stop_price_cents=None),
            book.submit_order(Side.BUY, 1, 10000, OrderType.STOP_MARKET,
                              TimeInForce.GTC, None, stop_price_cents=10000),
            book.submit_order(Side.BUY, 1, None, OrderType.STOP_LIMIT,
                              TimeInForce.GTC, None, stop_price_cents=10000),
            book.submit_order(Side.BUY, 1, 10000, OrderType.STOP_LIMIT,
                              TimeInForce.IOC, None, stop_price_cents=10000),
            book.submit_order(Side.BUY, 1, 10000, OrderType.STOP_MARKET,
                              TimeInForce.FOK, None, stop_price_cents=10000),
            book.stop_market_buy(1, 0),
            book.stop_limit_buy(1, 10000, -5),
            book.submit_order(Side.BUY, 1, 10000, OrderType.LIMIT,
                              TimeInForce.GTC, None, stop_price_cents=10000),
        ]
        for order in cases:
            self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(book.pending_stops(), [])

    def test_last_trade_price_tracks_trades(self):
        book = OrderBook()
        self.assertIsNone(book.last_trade_price)
        book.limit_sell(quantity=1, price_cents=10100)
        book.limit_sell(quantity=1, price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10100)
        self.assertEqual(book.last_trade_price, 10000)
        book.limit_buy(quantity=1, price_cents=10100)
        self.assertEqual(book.last_trade_price, 10100)


class TestIcebergOrders(unittest.TestCase):
    def test_depth_shows_display_slice_only(self):
        book = OrderBook()
        book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        snap = book.depth()
        self.assertEqual(snap.asks[0].quantity, 3)
        self.assertEqual(snap.asks[0].order_count, 1)
        self.assertEqual(book.total_quantity_at(Side.SELL, 10000), 10)

    def test_iceberg_remaining_reflects_total(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        self.assertEqual(ice.remaining, 10)
        self.assertEqual(ice.visible_quantity, 3)
        self.assertEqual(ice.hidden_quantity, 7)

    def test_refill_goes_behind_existing_order_at_same_price(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        other = book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=4, price_cents=10000)
        # Slice of 3 fills, refill queues behind `other`, 4th unit hits other.
        self.assertEqual(trade_tuples(book), [
            (10000, 3, 3, ice.order_id),
            (10000, 1, 3, other.order_id),
        ])
        self.assertEqual(ice.filled, 3)
        self.assertEqual(ice.display_remaining, 3)
        self.assertEqual(other.filled, 1)
        self.assertEqual(check_invariants(book), [])

    def test_iceberg_partial_slice_stays_at_front(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=4)
        other = book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=2, price_cents=10000)
        self.assertEqual(ice.filled, 2)
        self.assertEqual(ice.display_remaining, 2)
        self.assertEqual(other.filled, 0)

    def test_taker_consumes_multiple_slices_in_one_match(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        book.limit_buy(quantity=10, price_cents=10000)
        self.assertEqual([t.quantity for t in book.trades], [3, 3, 3, 1])
        self.assertEqual(ice.status, OrderStatus.FILLED)
        self.assertEqual(ice.display_remaining, 0)

    def test_fok_counts_full_iceberg_remaining(self):
        book = OrderBook()
        book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        fok = book.limit_buy(quantity=10, price_cents=10000,
                             time_in_force=TimeInForce.FOK)
        self.assertEqual(fok.status, OrderStatus.FILLED)

    def test_fok_rejected_when_full_remaining_short(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=5, price_cents=10000, display_quantity=3)
        fok = book.limit_buy(quantity=6, price_cents=10000,
                             time_in_force=TimeInForce.FOK)
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(ice.filled, 0)
        self.assertEqual(book.trades, [])

    def test_ioc_against_iceberg_consumes_beyond_one_slice(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        ioc = book.limit_buy(quantity=7, price_cents=10000,
                             time_in_force=TimeInForce.IOC)
        self.assertEqual(ioc.status, OrderStatus.FILLED)
        self.assertEqual(ice.filled, 7)
        self.assertEqual(ice.display_remaining, 2)  # slices 3+3+1, last slice 3-1

    def test_iceberg_taker_rests_with_fresh_slice(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10000)
        ice = book.limit_buy(quantity=9, price_cents=10000, display_quantity=4)
        self.assertEqual(ice.filled, 2)
        self.assertEqual(ice.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(ice.display_remaining, 4)
        self.assertEqual(book.depth().bids[0].quantity, 4)
        self.assertEqual(ice.remaining, 7)

    def test_iceberg_cancel_removes_hidden_too(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
        self.assertTrue(book.cancel_order(ice.order_id))
        self.assertEqual(book.depth().asks, [])
        self.assertEqual(ice.display_remaining, 0)

    def test_iceberg_display_equal_quantity_behaves_plain(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000, display_quantity=5)
        self.assertEqual(book.depth().asks[0].quantity, 5)

    def test_iceberg_validation(self):
        book = OrderBook()
        for display in (0, -1, 11, True):
            order = book.limit_sell(quantity=10, price_cents=10000,
                                    display_quantity=display)
            self.assertEqual(order.status, OrderStatus.REJECTED)
        market_ice = book.submit_order(Side.BUY, 1, None, OrderType.MARKET,
                                       display_quantity=1)
        self.assertEqual(market_ice.status, OrderStatus.REJECTED)
        self.assertEqual(book.depth().asks, [])


class TestPostOnly(unittest.TestCase):
    def test_post_only_crossing_rejected_book_untouched(self):
        book = OrderBook()
        maker = book.limit_sell(quantity=5, price_cents=10000)
        order = book.limit_buy(quantity=5, price_cents=10000, post_only=True)
        self.assertEqual(order.status, OrderStatus.REJECTED)
        self.assertEqual(order.filled, 0)
        self.assertEqual(book.trades, [])
        self.assertEqual(maker.status, OrderStatus.OPEN)
        self.assertEqual(book.depth().asks[0].quantity, 5)

    def test_post_only_non_crossing_rests(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10100)
        order = book.limit_buy(quantity=5, price_cents=10000, post_only=True)
        self.assertEqual(order.status, OrderStatus.OPEN)
        self.assertEqual(book.best_bid(), 10000)

    def test_post_only_sell_crossing_rejected(self):
        book = OrderBook()
        book.limit_buy(quantity=5, price_cents=10000)
        order = book.limit_sell(quantity=1, price_cents=9900, post_only=True)
        self.assertEqual(order.status, OrderStatus.REJECTED)

    def test_post_only_on_empty_book_rests(self):
        book = OrderBook()
        order = book.limit_buy(quantity=1, price_cents=10000, post_only=True)
        self.assertEqual(order.status, OrderStatus.OPEN)

    def test_post_only_resting_order_can_be_filled_as_maker(self):
        book = OrderBook()
        maker = book.limit_buy(quantity=5, price_cents=10000, post_only=True)
        book.limit_sell(quantity=5, price_cents=10000)
        self.assertEqual(maker.status, OrderStatus.FILLED)

    def test_post_only_rejected_for_market_and_stops(self):
        book = OrderBook()
        market = book.submit_order(Side.BUY, 1, None, OrderType.MARKET,
                                   post_only=True)
        stop = book.submit_order(Side.BUY, 1, 10000, OrderType.STOP_LIMIT,
                                 TimeInForce.GTC, None,
                                 stop_price_cents=9900, post_only=True)
        self.assertEqual(market.status, OrderStatus.REJECTED)
        self.assertEqual(stop.status, OrderStatus.REJECTED)

    def test_post_only_ioc_non_crossing_cancelled(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10100)
        order = book.limit_buy(quantity=5, price_cents=10000,
                               time_in_force=TimeInForce.IOC, post_only=True)
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        self.assertEqual(book.depth().bids, [])


class TestSelfTradePrevention(unittest.TestCase):
    def test_invalid_stp_mode_raises(self):
        with self.assertRaises(ValueError):
            OrderBook(stp_mode="block")

    def test_stp_mode_property(self):
        self.assertEqual(OrderBook().stp_mode, "none")
        self.assertEqual(OrderBook(stp_mode="cancel_both").stp_mode, "cancel_both")

    def test_none_mode_allows_self_trade(self):
        book = OrderBook()
        maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="a")
        self.assertEqual(taker.status, OrderStatus.FILLED)
        self.assertEqual(maker.status, OrderStatus.FILLED)

    def test_cancel_taker_stops_and_never_rests(self):
        book = OrderBook(stp_mode="cancel_taker")
        maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="a")
        self.assertEqual(taker.status, OrderStatus.CANCELLED)
        self.assertEqual(taker.filled, 0)
        self.assertEqual(maker.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])
        self.assertEqual(book.depth().bids, [])

    def test_cancel_taker_after_partial_fill_from_others(self):
        book = OrderBook(stp_mode="cancel_taker")
        book.limit_sell(quantity=2, price_cents=10000, account_id="b")
        book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="a")
        self.assertEqual(taker.filled, 2)
        self.assertEqual(taker.status, OrderStatus.CANCELLED)
        self.assertEqual(book.depth().bids, [])
        self.assertEqual(check_invariants(book), [])

    def test_cancel_maker_continues_to_next_maker(self):
        book = OrderBook(stp_mode="cancel_maker")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        other = book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="a")
        self.assertEqual(self_maker.status, OrderStatus.CANCELLED)
        self.assertEqual(other.status, OrderStatus.FILLED)
        self.assertEqual(taker.status, OrderStatus.FILLED)

    def test_cancel_maker_across_price_levels(self):
        book = OrderBook(stp_mode="cancel_maker")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        other = book.limit_sell(quantity=5, price_cents=10100, account_id="b")
        taker = book.limit_buy(quantity=3, price_cents=10100, account_id="a")
        self.assertEqual(self_maker.status, OrderStatus.CANCELLED)
        self.assertEqual(taker.filled, 3)
        self.assertEqual(book.trades[0].price_cents, 10100)
        self.assertEqual(other.remaining, 2)

    def test_cancel_both_cancels_maker_and_taker(self):
        book = OrderBook(stp_mode="cancel_both")
        maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        other = book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="a")
        self.assertEqual(maker.status, OrderStatus.CANCELLED)
        self.assertEqual(taker.status, OrderStatus.CANCELLED)
        self.assertEqual(other.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])

    def test_stp_ignores_unattributed_orders(self):
        book = OrderBook(stp_mode="cancel_both")
        maker = book.limit_sell(quantity=5, price_cents=10000)
        taker = book.limit_buy(quantity=5, price_cents=10000)
        self.assertEqual(taker.status, OrderStatus.FILLED)
        self.assertEqual(maker.status, OrderStatus.FILLED)

    def test_stp_different_accounts_trade_normally(self):
        book = OrderBook(stp_mode="cancel_taker")
        book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        taker = book.limit_buy(quantity=5, price_cents=10000, account_id="b")
        self.assertEqual(taker.status, OrderStatus.FILLED)

    def test_fok_cancel_maker_skips_self_quantity(self):
        book = OrderBook(stp_mode="cancel_maker")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        fok = book.limit_buy(quantity=5, price_cents=10000,
                             time_in_force=TimeInForce.FOK, account_id="a")
        self.assertEqual(fok.status, OrderStatus.FILLED)
        self.assertEqual(self_maker.status, OrderStatus.CANCELLED)

    def test_fok_cancel_maker_rejected_leaves_self_maker_untouched(self):
        book = OrderBook(stp_mode="cancel_maker")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        book.limit_sell(quantity=2, price_cents=10000, account_id="b")
        fok = book.limit_buy(quantity=5, price_cents=10000,
                             time_in_force=TimeInForce.FOK, account_id="a")
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(self_maker.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])

    def test_fok_cancel_taker_counts_only_before_self(self):
        book = OrderBook(stp_mode="cancel_taker")
        book.limit_sell(quantity=2, price_cents=10000, account_id="b")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        fok = book.limit_buy(quantity=5, price_cents=10000,
                             time_in_force=TimeInForce.FOK, account_id="a")
        self.assertEqual(fok.status, OrderStatus.REJECTED)
        self.assertEqual(self_maker.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])

    def test_fok_cancel_taker_fills_when_enough_before_self(self):
        book = OrderBook(stp_mode="cancel_taker")
        book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        fok = book.limit_buy(quantity=5, price_cents=10000,
                             time_in_force=TimeInForce.FOK, account_id="a")
        self.assertEqual(fok.status, OrderStatus.FILLED)
        self.assertEqual(self_maker.status, OrderStatus.OPEN)

    def test_stp_applies_to_triggered_stops(self):
        book = OrderBook(stp_mode="cancel_maker")
        self_maker = book.limit_sell(quantity=5, price_cents=10000, account_id="a")
        other = book.limit_sell(quantity=5, price_cents=10000, account_id="b")
        stop = book.stop_market_buy(quantity=3, stop_price_cents=10000,
                                    account_id="a")
        book.limit_buy(quantity=1, price_cents=10000, account_id="c")
        self.assertEqual(self_maker.status, OrderStatus.CANCELLED)
        self.assertEqual(self_maker.filled, 1)  # the triggering trade itself
        self.assertEqual(stop.filled, 3)
        self.assertEqual(other.filled, 3)


class TestAmend(unittest.TestCase):
    def test_quantity_decrease_keeps_priority(self):
        book = OrderBook()
        first = book.limit_sell(quantity=10, price_cents=10000)
        second = book.limit_sell(quantity=5, price_cents=10000)
        self.assertTrue(book.amend_order(first.order_id, new_quantity=4))
        book.limit_buy(quantity=4, price_cents=10000)
        self.assertEqual(first.status, OrderStatus.FILLED)
        self.assertEqual(second.filled, 0)

    def test_quantity_increase_loses_priority(self):
        book = OrderBook()
        first = book.limit_sell(quantity=5, price_cents=10000)
        second = book.limit_sell(quantity=5, price_cents=10000)
        self.assertTrue(book.amend_order(first.order_id, new_quantity=8))
        book.limit_buy(quantity=5, price_cents=10000)
        self.assertEqual(second.status, OrderStatus.FILLED)
        self.assertEqual(first.filled, 0)
        self.assertEqual(first.remaining, 8)

    def test_price_change_loses_priority_and_moves_level(self):
        book = OrderBook()
        first = book.limit_sell(quantity=5, price_cents=10100)
        second = book.limit_sell(quantity=5, price_cents=10100)
        self.assertTrue(book.amend_order(first.order_id, new_price_cents=10200))
        self.assertEqual(book.best_ask(), 10100)
        book.limit_buy(quantity=5, price_cents=10200)
        self.assertEqual(second.status, OrderStatus.FILLED)
        self.assertEqual(first.filled, 0)
        self.assertEqual(book.best_ask(), 10200)

    def test_price_change_can_cross_and_trade(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10100)
        order = book.limit_buy(quantity=5, price_cents=10000)
        self.assertTrue(book.amend_order(order.order_id, new_price_cents=10100))
        self.assertEqual(order.status, OrderStatus.FILLED)
        self.assertEqual(book.trades[0].price_cents, 10100)
        self.assertEqual(check_invariants(book), [])

    def test_price_change_partial_cross_rests_remainder(self):
        book = OrderBook()
        book.limit_sell(quantity=2, price_cents=10100)
        order = book.limit_buy(quantity=5, price_cents=10000)
        self.assertTrue(book.amend_order(order.order_id, new_price_cents=10100))
        self.assertEqual(order.filled, 2)
        self.assertEqual(order.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(book.best_bid(), 10100)

    def test_amend_unknown_or_terminal_returns_false(self):
        book = OrderBook()
        self.assertFalse(book.amend_order(999, new_quantity=1))
        book.limit_sell(quantity=1, price_cents=10000)
        filled = book.limit_buy(quantity=1, price_cents=10000)
        self.assertFalse(book.amend_order(filled.order_id, new_quantity=2))
        cancelled = book.limit_buy(quantity=1, price_cents=9000)
        book.cancel_order(cancelled.order_id)
        self.assertFalse(book.amend_order(cancelled.order_id, new_quantity=2))

    def test_amend_quantity_must_exceed_filled(self):
        book = OrderBook()
        order = book.limit_sell(quantity=10, price_cents=10000)
        book.limit_buy(quantity=4, price_cents=10000)
        self.assertFalse(book.amend_order(order.order_id, new_quantity=4))
        self.assertFalse(book.amend_order(order.order_id, new_quantity=2))
        self.assertTrue(book.amend_order(order.order_id, new_quantity=5))
        self.assertEqual(order.remaining, 1)

    def test_amend_invalid_values_return_false_unchanged(self):
        book = OrderBook()
        order = book.limit_buy(quantity=5, price_cents=10000)
        self.assertFalse(book.amend_order(order.order_id))
        self.assertFalse(book.amend_order(order.order_id, new_quantity=0))
        self.assertFalse(book.amend_order(order.order_id, new_price_cents=-1))
        self.assertFalse(book.amend_order(order.order_id, new_price_cents=True))
        self.assertEqual(order.quantity, 5)
        self.assertEqual(order.price_cents, 10000)
        self.assertEqual(order.status, OrderStatus.OPEN)

    def test_amend_post_only_crossing_price_refused(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10100)
        order = book.limit_buy(quantity=5, price_cents=10000, post_only=True)
        self.assertFalse(book.amend_order(order.order_id, new_price_cents=10100))
        self.assertEqual(order.price_cents, 10000)
        self.assertEqual(order.status, OrderStatus.OPEN)
        self.assertEqual(book.trades, [])

    def test_amend_pending_stop_quantity_and_stop_price(self):
        book = OrderBook()
        stop = book.stop_market_buy(quantity=5, stop_price_cents=11000)
        self.assertTrue(book.amend_order(stop.order_id, new_quantity=3,
                                         new_stop_price_cents=10500))
        self.assertEqual(stop.quantity, 3)
        self.assertEqual(stop.stop_price_cents, 10500)
        self.assertEqual(book.pending_stops(), [stop])

    def test_amend_stop_price_into_trigger_fires_immediately(self):
        book = OrderBook()
        book.limit_sell(quantity=5, price_cents=10000)
        book.limit_buy(quantity=1, price_cents=10000)  # last trade 10000
        stop = book.stop_market_buy(quantity=2, stop_price_cents=11000)
        self.assertTrue(book.amend_order(stop.order_id, new_stop_price_cents=10000))
        self.assertTrue(stop.triggered)
        self.assertEqual(stop.status, OrderStatus.FILLED)

    def test_amend_stop_market_price_refused(self):
        book = OrderBook()
        stop = book.stop_market_buy(quantity=1, stop_price_cents=11000)
        self.assertFalse(book.amend_order(stop.order_id, new_price_cents=10000))
        self.assertIsNone(stop.price_cents)

    def test_amend_resting_stop_price_refused(self):
        book = OrderBook()
        order = book.limit_buy(quantity=1, price_cents=10000)
        self.assertFalse(book.amend_order(order.order_id, new_stop_price_cents=9000))

    def test_amend_iceberg_decrease_caps_display(self):
        book = OrderBook()
        ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=4)
        self.assertTrue(book.amend_order(ice.order_id, new_quantity=3))
        self.assertEqual(ice.display_quantity, 3)
        self.assertEqual(ice.display_remaining, 3)
        self.assertEqual(book.depth().asks[0].quantity, 3)
        self.assertEqual(check_invariants(book), [])

    def test_amend_records_event(self):
        book = OrderBook()
        order = book.limit_buy(quantity=5, price_cents=10000)
        book.amend_order(order.order_id, new_quantity=3)
        events = [e for e in book.event_log if e["event"] == "amend"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["new_quantity"], 3)


class TestMidAndHelpers(unittest.TestCase):
    def test_mid_price(self):
        book = OrderBook()
        self.assertIsNone(book.mid_price_cents())
        book.limit_buy(quantity=1, price_cents=9900)
        self.assertIsNone(book.mid_price_cents())
        book.limit_sell(quantity=1, price_cents=10100)
        self.assertEqual(book.mid_price_cents(), 10000.0)

    def test_resting_orders_best_first(self):
        book = OrderBook()
        book.limit_buy(quantity=1, price_cents=9900)
        high = book.limit_buy(quantity=1, price_cents=10000)
        low_ask = book.limit_sell(quantity=1, price_cents=10100)
        book.limit_sell(quantity=1, price_cents=10200)
        resting = book.resting_orders()
        self.assertEqual(resting[0], high)
        self.assertIn(low_ask, resting)
        self.assertEqual(book.open_order_count(), 4)

    def test_v1_positional_order_construction_still_works(self):
        from orderbook_engine import Order

        order = Order(7, Side.BUY, OrderType.LIMIT, TimeInForce.GTC, 5, 10000)
        self.assertEqual(order.remaining, 5)
        self.assertIsNone(order.account_id)
        self.assertFalse(order.post_only)


if __name__ == "__main__":
    unittest.main()
