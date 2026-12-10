"""Deterministic demo for orderbook-engine v2.

Run from the repository root:

    PYTHONPATH=src python3 examples/demo.py

Covers the v1 quick-start flow (resting orders, FIFO cross, IOC, FOK,
depth) plus the v2 additions: iceberg refill priority, a stop order
triggering, post-only rejection, self-trade prevention, amend,
analytics, invariant checking and event replay.
"""

from orderbook_engine import (
    OrderBook,
    Side,
    TimeInForce,
    check_invariants,
    cumulative_depth,
    estimate_slippage,
    imbalance,
    ohlc,
    replay_events,
    vwap,
)


def quickstart_section() -> None:
    print("=== quickstart: resting orders and a FIFO cross ===")
    book = OrderBook()

    # Resting sell orders: two at 100.00 (10000 cents), one at 101.00.
    s1 = book.limit_sell(quantity=10, price_cents=10000)
    s2 = book.limit_sell(quantity=5, price_cents=10000)
    s3 = book.limit_sell(quantity=8, price_cents=10100)
    print("Resting sells:")
    for order in (s1, s2, s3):
        print(f"  {order}")

    # A buy for 12 at 100.00 fills s1 fully and s2 partially (FIFO).
    b1 = book.limit_buy(quantity=12, price_cents=10000)
    print("\nBuy 12 @ 10000:")
    print(f"  {b1}")
    print(f"  s1: {s1.status.value}, s2: {s2.status.value} (remaining={s2.remaining})")

    # An IOC buy for 12 at 101.00 takes the 11 available, cancels the rest.
    b2 = book.limit_buy(quantity=12, price_cents=10100, time_in_force=TimeInForce.IOC)
    print("\nIOC buy 12 @ 10100:")
    print(f"  {b2}")

    # An FOK buy for 5 now finds an empty ask side and is rejected.
    b3 = book.limit_buy(quantity=5, price_cents=10100, time_in_force=TimeInForce.FOK)
    print("\nFOK buy 5 @ 10100 (book empty):")
    print(f"  {b3}")

    print("\nTrades:")
    for trade in book.trades:
        print(f"  {trade}")

    book.limit_buy(quantity=7, price_cents=9900)
    book.limit_buy(quantity=3, price_cents=9900)
    book.limit_sell(quantity=4, price_cents=10200)
    print("\nDepth snapshot (best first):")
    snap = book.depth(levels=5)
    for level in snap.bids:
        print(f"  BID {level}")
    for level in snap.asks:
        print(f"  ASK {level}")
    print(
        f"\nBest bid: {book.best_bid()}, best ask: {book.best_ask()}, "
        f"spread: {book.spread_cents()} cents, mid: {book.mid_price_cents()}"
    )


def iceberg_section() -> OrderBook:
    print("\n=== iceberg: display slice, refill loses priority ===")
    book = OrderBook()
    ice = book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)
    other = book.limit_sell(quantity=5, price_cents=10000)
    print(f"iceberg sell 10 (display 3): depth shows {book.depth().asks[0].quantity} "
          f"visible of {book.total_quantity_at(Side.SELL, 10000)} total")
    book.limit_buy(quantity=4, price_cents=10000)
    fills = ", ".join(f"order {t.sell_order_id} x{t.quantity}" for t in book.trades)
    print(f"buy 4 fills: {fills}")
    print(f"iceberg filled={ice.filled} display_remaining={ice.display_remaining} "
          f"remaining={ice.remaining}; other filled={other.filled}")
    print("the refilled slice queued behind the other order, so unit 4 hit it")
    return book


def stop_section() -> None:
    print("\n=== stop order: triggers on last trade price ===")
    book = OrderBook()
    book.limit_sell(quantity=5, price_cents=10000)
    book.limit_sell(quantity=5, price_cents=10100)
    stop = book.stop_market_buy(quantity=3, stop_price_cents=10100)
    print(f"stop-market buy 3 @ stop 10100: status={stop.status.value}, "
          f"pending={len(book.pending_stops())}")
    book.limit_buy(quantity=6, price_cents=10100)
    print(f"after trades print 10100: stop status={stop.status.value}, "
          f"triggered={stop.triggered}, filled={stop.filled}")
    print(f"last trade price: {book.last_trade_price}")


def post_only_and_stp_section() -> None:
    print("\n=== post-only rejection and self-trade prevention ===")
    book = OrderBook()
    book.limit_sell(quantity=5, price_cents=10000)
    rejected = book.limit_buy(quantity=5, price_cents=10000, post_only=True)
    print(f"post-only buy @ 10000 crossing best ask: status={rejected.status.value}, "
          f"trades={len(book.trades)}")
    resting = book.limit_buy(quantity=5, price_cents=9900, post_only=True)
    print(f"post-only buy @ 9900: status={resting.status.value}, best bid={book.best_bid()}")

    stp_book = OrderBook(stp_mode="cancel_maker")
    self_maker = stp_book.limit_sell(quantity=5, price_cents=10000, account_id="desk-a")
    other = stp_book.limit_sell(quantity=5, price_cents=10000, account_id="desk-b")
    taker = stp_book.limit_buy(quantity=5, price_cents=10000, account_id="desk-a")
    print(f"STP cancel_maker: self maker={self_maker.status.value}, "
          f"other maker={other.status.value}, taker={taker.status.value}")


def amend_section() -> None:
    print("\n=== amend: price change crosses, quantity decrease keeps priority ===")
    book = OrderBook()
    book.limit_sell(quantity=5, price_cents=10100)
    order = book.limit_buy(quantity=5, price_cents=10000)
    print(f"amend buy 10000 -> 10100: ok={book.amend_order(order.order_id, new_price_cents=10100)}, "
          f"status={order.status.value}")
    first = book.limit_sell(quantity=10, price_cents=10200)
    book.limit_sell(quantity=5, price_cents=10200)
    book.amend_order(first.order_id, new_quantity=4)
    book.limit_buy(quantity=4, price_cents=10200)
    print(f"quantity decrease kept priority: first status={first.status.value}")


def analytics_section(book: OrderBook) -> None:
    print("\n=== analytics, invariants and replay ===")
    book.limit_buy(quantity=6, price_cents=9900)
    book.limit_sell(quantity=4, price_cents=10100)
    print(f"vwap: {vwap(book.trades):.2f} cents over {len(book.trades)} trades")
    bars = ohlc(book.trades, bucket_size=2)
    for index, bar in enumerate(bars, start=1):
        print(f"ohlc bucket {index}: open={bar.open_cents} high={bar.high_cents} "
              f"low={bar.low_cents} close={bar.close_cents} volume={bar.volume}")
    bids_cum, asks_cum = cumulative_depth(book, levels=3)
    print(f"cumulative depth bids={bids_cum} asks={asks_cum}")
    print(f"imbalance: {imbalance(book):.4f}")
    estimate = estimate_slippage(book, Side.BUY, 5)
    print(f"slippage estimate buy 5: avg={estimate.avg_price_cents:.2f} "
          f"worst={estimate.worst_price_cents} vs mid={estimate.slippage_vs_mid_cents:.2f} cents "
          f"({estimate.slippage_bps:.2f} bps), filled={estimate.filled_quantity}")
    print(f"invariants: {'ok' if not check_invariants(book) else check_invariants(book)}")
    replayed = replay_events(book.event_log, stp_mode=book.stp_mode)
    same = replayed.trades == book.trades and replayed.depth().asks == book.depth().asks
    print(f"replay equivalence: {'ok' if same else 'MISMATCH'} "
          f"({len(book.event_log)} events, {len(book.trades)} trades)")
    restored = OrderBook.restore(book.snapshot_state())
    print(f"snapshot/restore equivalence: "
          f"{'ok' if restored.trades == book.trades else 'MISMATCH'}")


def main() -> None:
    quickstart_section()
    book = iceberg_section()
    stop_section()
    post_only_and_stp_section()
    amend_section()
    analytics_section(book)
    print("\ndemo done.")


if __name__ == "__main__":
    main()
