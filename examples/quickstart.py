"""Quick-start example for orderbook-engine.

Run from the repository root:

    PYTHONPATH=src python3 examples/quickstart.py
"""

from orderbook_engine import OrderBook, TimeInForce


def main() -> None:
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

    # Rest a bid and show the aggregated depth snapshot.
    book.limit_buy(quantity=7, price_cents=9900)
    book.limit_buy(quantity=3, price_cents=9900)
    book.limit_sell(quantity=4, price_cents=10200)
    print("\nDepth snapshot (best first):")
    snap = book.depth(levels=5)
    for level in snap.bids:
        print(f"  BID {level}")
    for level in snap.asks:
        print(f"  ASK {level}")
    print(f"\nBest bid: {book.best_bid()}, best ask: {book.best_ask()}, "
          f"spread: {book.spread_cents()} cents")


if __name__ == "__main__":
    main()
