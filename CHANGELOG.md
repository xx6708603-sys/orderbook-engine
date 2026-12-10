# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [2.0.0] - 2026-12-10

Backward compatible: every v1 public API, behaviour and positional
`Order` construction keeps working unchanged, and the original 34
tests pass unmodified. All v2 `Order` fields are appended after the
v1 fields with defaults.

### Added
- Account attribution: optional `account_id` on `submit_order` and all
  wrappers (str/int/None documented, any hashable accepted), stored
  on the order.
- Stop orders: `OrderType.STOP_MARKET` and `OrderType.STOP_LIMIT`
  (GTC only) with `stop_price_cents`, plus `stop_market_buy/sell` and
  `stop_limit_buy/sell` wrappers. Trigger reference is the last trade
  price (buy: last >= stop, sell: last <= stop; no trigger before the
  first trade; already-satisfied stops trigger immediately). Cascades
  execute one stop at a time, buys in ascending stop-price order then
  sells descending, ties by sequence, re-evaluating after each
  execution. Triggered stops take a fresh sequence, convert to
  MARKET/LIMIT, and record `triggered`, `triggered_stop_price` and
  `original_order_type`. Untriggered stops are listed by
  `pending_stops()` and cancellable via `cancel_order`.
- Iceberg orders: `display_quantity` on limit (and stop-limit)
  orders. Depth shows display quantities only; matching consumes the
  display slice, refills `min(display, remaining)` and moves the
  order to the back of its price level with a fresh sequence. FOK
  crossable quantity counts full iceberg remaining, and takers may
  consume several slices in one match.
- Post-only orders: `post_only=True` on limit orders rejects the
  order (book untouched, no trades) when it would cross the best
  opposite price; post-only on market/stop orders is rejected.
- Self-trade prevention: `OrderBook(stp_mode=...)` with modes
  `none` (default), `cancel_taker`, `cancel_maker`, `cancel_both`;
  unknown modes raise `ValueError`. FOK pre-checks follow the
  documented STP counting rules (skip self makers under
  `cancel_maker`; stop at the first self maker under the other two).
- Amend: `amend_order(order_id, new_quantity=None,
  new_price_cents=None, new_stop_price_cents=None)`. Quantity
  decreases keep time priority; increases and price changes lose it
  and re-queue at the back, with price changes matching immediately
  as taker. Pending stops accept quantity/stop-price/limit-price
  amends and fire at once when the amended stop price is triggered.
- Market-data analytics (`analytics.py`): `vwap` (with window and
  rolling `vwap_series`), `ohlc` by trade-count buckets,
  `cumulative_depth`, `imbalance`, `estimate_slippage` (visible
  quantities only, mid-or-best-opposite reference, signed slippage
  in cents and bps), `trade_statistics`, `volume_by_price`,
  `taker_side_volume`, `volume_at_or_better`, `spread_bps` and
  `depth_summary`.
- Snapshot/restore and replay: `snapshot_state()` /
  `OrderBook.restore()` round-trip full state (orders incl. iceberg
  display state, pending stops, trades, counters, last trade price,
  STP mode, event log) as JSON-serializable dicts; `event_log`
  records every submission (including rejects) plus successful
  cancels/amends, and `replay_events()` rebuilds an identical book.
- Invariant checker (`invariants.py`): `check_invariants(book)`
  independently recomputes crossing, FIFO, fill totals, conservation,
  depth aggregates and iceberg/stop state, returning violation
  strings; `assert_invariants` raises on any violation.
- Helpers: `last_trade_price`, `mid_price_cents()`,
  `pending_stops()`, `resting_orders()`, `all_orders()`,
  `visible_quantity_at()` / `total_quantity_at()`, and
  `Order.to_dict()` / `Order.from_dict()` / `Trade.to_dict()` /
  `Trade.from_dict()` serialization.
- `examples/demo.py` (canonical demo, supersedes `quickstart.py`),
  `benchmarks/bench.py`, `ci/tests.yml`, `llms.txt`, and a Chinese
  README with verbatim demo output and measured benchmarks.
- 131 new tests (165 total): stop triggering/cascades, iceberg refill
  priority, post-only, all STP modes with FOK interplay, amend
  priority, analytics against brute-force references, seeded random
  flows checked against an independent reference matching model,
  per-event invariant/conservation checks, and replay/restore
  equivalence.

## [1.0.0] - 2026-12-08

### Added
- Price-time priority matching engine (FIFO within a price level), trade
  price always the maker's price.
- Order types: limit and market; time-in-force: GTC, IOC, FOK.
  FOK orders are pre-checked against crossable quantity and rejected
  whole with the book untouched when quantity is insufficient.
- Partial fills for both maker and taker; GTC remainders rest, IOC and
  market remainders are cancelled, market orders on an empty book are
  rejected.
- Order cancellation and order-state tracking
  (`open` / `partially_filled` / `filled` / `cancelled` / `rejected`).
- Trade records with price, quantity, buy/sell order ids and
  maker/taker ids.
- Aggregated depth snapshots (quantity and order count per price level),
  best bid/ask and spread helpers.
- Integer-cent prices (no floats anywhere) and integer quantities.
- 34 unit tests (stdlib `unittest`, zero dependencies) covering matching
  priority, partial fills, FOK/IOC semantics, empty-book market orders,
  cancellation, depth snapshots and validation.
