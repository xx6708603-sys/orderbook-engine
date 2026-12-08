# orderbook-engine

A zero-dependency limit order book matching engine in pure Python 3.11+.
Price-time priority matching, limit / market / IOC / FOK orders, partial
fills, cancellation, trade records, and aggregated depth snapshots — in
two small modules you can read in one sitting.

## Features

- **Price-time priority**: best price first; within a price level, FIFO
  by arrival order. Trade price is always the maker's (resting order's)
  price.
- **Order types**: limit and market.
- **Time-in-force**: GTC (remainder rests), IOC (remainder cancelled),
  FOK (fill completely or reject whole, book untouched).
- **Partial fills** on both maker and taker, sweeping across price levels.
- **Order-state tracking**: `open`, `partially_filled`, `filled`,
  `cancelled`, `rejected`.
- **Trade records** with price, quantity, buy/sell order ids and
  maker/taker ids.
- **Depth snapshots**: aggregated quantity and order count per price
  level, best price first; plus `best_bid()`, `best_ask()`,
  `spread_cents()`.
- **Exact arithmetic**: prices are integer cents, quantities are integers.
  No floats anywhere (see *Design notes*).

## Installation

No third-party dependencies. Python 3.11 or newer.

```bash
git clone <this-repo>
cd orderbook-engine
pip install -e .        # optional; or just set PYTHONPATH=src
```

Without installing, run everything from the repository root with
`PYTHONPATH=src`.

## Quick start

```python
from orderbook_engine import OrderBook, TimeInForce

book = OrderBook()

# Resting sell orders: two at 100.00 (10000 cents), one at 101.00.
s1 = book.limit_sell(quantity=10, price_cents=10000)
s2 = book.limit_sell(quantity=5, price_cents=10000)
s3 = book.limit_sell(quantity=8, price_cents=10100)

# A buy for 12 at 100.00 fills s1 fully and s2 partially (FIFO).
b1 = book.limit_buy(quantity=12, price_cents=10000)

# An IOC buy for 12 at 101.00 takes the 11 available, cancels the rest.
b2 = book.limit_buy(quantity=12, price_cents=10100, time_in_force=TimeInForce.IOC)

# An FOK buy for 5 now finds an empty ask side and is rejected.
b3 = book.limit_buy(quantity=5, price_cents=10100, time_in_force=TimeInForce.FOK)

for trade in book.trades:
    print(trade)

book.limit_buy(quantity=7, price_cents=9900)
book.limit_buy(quantity=3, price_cents=9900)
book.limit_sell(quantity=4, price_cents=10200)
snap = book.depth(levels=5)
print(snap.bids, snap.asks)
print(book.best_bid(), book.best_ask(), book.spread_cents())
```

The full runnable version is [`examples/quickstart.py`](examples/quickstart.py):

```bash
PYTHONPATH=src python3 examples/quickstart.py
```

### Example output

Real output of the command above:

```text
Resting sells:
  Order(id=1, side=sell, type=limit, tif=GTC, price_cents=10000, qty=10, filled=0, status=open)
  Order(id=2, side=sell, type=limit, tif=GTC, price_cents=10000, qty=5, filled=0, status=open)
  Order(id=3, side=sell, type=limit, tif=GTC, price_cents=10100, qty=8, filled=0, status=open)

Buy 12 @ 10000:
  Order(id=4, side=buy, type=limit, tif=GTC, price_cents=10000, qty=12, filled=12, status=filled)
  s1: filled, s2: partially_filled (remaining=3)

IOC buy 12 @ 10100:
  Order(id=5, side=buy, type=limit, tif=IOC, price_cents=10100, qty=12, filled=11, status=cancelled)

FOK buy 5 @ 10100 (book empty):
  Order(id=6, side=buy, type=limit, tif=FOK, price_cents=10100, qty=5, filled=0, status=rejected)

Trades:
  Trade(id=1, price_cents=10000, qty=10, buy_order_id=4, sell_order_id=1, maker_order_id=1, taker_order_id=4)
  Trade(id=2, price_cents=10000, qty=2, buy_order_id=4, sell_order_id=2, maker_order_id=2, taker_order_id=4)
  Trade(id=3, price_cents=10000, qty=3, buy_order_id=5, sell_order_id=2, maker_order_id=2, taker_order_id=5)
  Trade(id=4, price_cents=10100, qty=8, buy_order_id=5, sell_order_id=3, maker_order_id=3, taker_order_id=5)

Depth snapshot (best first):
  BID DepthLevel(price_cents=9900, qty=10, orders=2)
  ASK DepthLevel(price_cents=10200, qty=4, orders=1)

Best bid: 9900, best ask: 10200, spread: 300 cents
```

## API overview

| Method | Description |
|---|---|
| `submit_order(side, quantity, price_cents=None, order_type=LIMIT, time_in_force=GTC, order_id=None)` | Submit any order; returns the `Order` with its resulting status. Invalid orders return with `status == REJECTED` instead of raising. |
| `limit_buy(quantity, price_cents, ...)` / `limit_sell(...)` | Convenience wrappers for limit orders. |
| `market_buy(quantity, ...)` / `market_sell(...)` | Market orders; never rest. Rejected if the opposite side is empty. |
| `cancel_order(order_id)` | Cancel a resting order; `False` if unknown or no longer resting. |
| `get_order(order_id)` | Look up any submitted order by id. |
| `trades` / `trades_for(order_id)` | All trades, or the trades involving one order. |
| `depth(levels=10)` | `BookSnapshot` with aggregated `DepthLevel`s, best first. |
| `best_bid()` / `best_ask()` / `spread_cents()` | Top of book; `None` when a side is empty. |

Order ids are auto-assigned (increasing integers) unless you pass
`order_id=`; submitting a duplicate id is rejected and the original order
is kept. Every submitted order — including rejects — is retained for
`get_order()` lookups (a duplicate-id reject does not overwrite the
original).

### Status semantics

- `open` — resting, nothing filled yet.
- `partially_filled` — resting with some quantity filled.
- `filled` — completely filled.
- `cancelled` — explicitly cancelled, or the unfilled remainder of an IOC
  or partially filled market order (check `order.filled` for the amount
  that did execute).
- `rejected` — never accepted: invalid quantity/price, duplicate id, FOK
  quantity not fully crossable, or a market order against an empty book.

## Design notes

**Why integer cents?** Prices are `price_cents: int` (10000 = 100.00) and
quantities are plain integers. Floats cannot represent most decimal
prices exactly, which would corrupt comparisons; `Decimal` is exact but
slower and needs rounding-context care. Integer cents are exact, sort and
hash fast, and mirror real exchanges, where prices live on a discrete
tick grid. Need a finer tick? Scale the integer (e.g. units of 1/10000);
the engine only requires one consistent scale.

**Data structures.** Each side is `dict[price_cents, deque[Order]]` plus a
sorted price list maintained with `bisect`. The deque gives O(1) FIFO
matching at the best level; the sorted list gives O(log n) level lookup
and ordered depth. Cancellation removes one order from its level and
drops empty levels. No third-party sorted containers needed at this
scale, and the whole book stays easy to inspect in a debugger.

**FOK correctness.** Before trading, an FOK order sums the crossable
quantity across price levels (respecting its limit price). If it is short,
the order is rejected before a single trade happens, so the book is
provably untouched — no rollback logic required.

**Determinism.** Order ids, trade ids and arrival sequence numbers come
from counters, not clocks, so tests and examples produce identical output
on every run.

## Tests

34 unit tests (stdlib `unittest` only) cover price priority, same-price
FIFO, partial fills, level sweeps, FOK rejection/fill, IOC remainders,
market orders on empty and non-empty books, cancellation, depth
aggregation, trade-record fields, and input validation:

```bash
python3 -m unittest discover -s tests -v
```

```text
----------------------------------------------------------------------
Ran 34 tests in 0.003s

OK
```

## Project layout

```text
orderbook-engine/
├── src/orderbook_engine/
│   ├── __init__.py   # public exports
│   ├── models.py     # Order, Trade, DepthLevel, enums
│   └── book.py       # OrderBook matching engine
├── tests/
│   └── test_orderbook.py
├── examples/
│   └── quickstart.py
├── pyproject.toml
├── CHANGELOG.md
└── LICENSE
```

## License

MIT — see [LICENSE](LICENSE).
