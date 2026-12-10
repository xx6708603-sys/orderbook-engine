"""orderbook-engine: a zero-dependency limit order book matching engine.

Quick start::

    from orderbook_engine import OrderBook

    book = OrderBook()
    book.limit_sell(quantity=10, price_cents=10000)
    order = book.limit_buy(quantity=4, price_cents=10000)
    print(order.status, book.trades)

Version 2 adds account attribution with self-trade prevention, stop
orders, iceberg display quantities, post-only orders, order amend,
market-data analytics, snapshot/restore, deterministic event replay
and an invariant checker -- all backward compatible with the v1 API.
"""

from .analytics import (
    OHLCBar,
    SlippageEstimate,
    TradeStatistics,
    cumulative_depth,
    cumulative_volume,
    depth_summary,
    estimate_slippage,
    imbalance,
    largest_trades,
    mid_price_cents,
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
from .book import OrderBook, replay_events
from .invariants import assert_invariants, check_invariants
from .models import (
    BookSnapshot,
    DepthLevel,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
    Trade,
)
from .validation import STP_MODES

__version__ = "2.0.0"

__all__ = [
    "BookSnapshot",
    "DepthLevel",
    "OHLCBar",
    "Order",
    "OrderBook",
    "OrderStatus",
    "OrderType",
    "STP_MODES",
    "Side",
    "SlippageEstimate",
    "TimeInForce",
    "Trade",
    "TradeStatistics",
    "__version__",
    "assert_invariants",
    "check_invariants",
    "cumulative_depth",
    "cumulative_volume",
    "depth_summary",
    "estimate_slippage",
    "imbalance",
    "largest_trades",
    "mid_price_cents",
    "ohlc",
    "price_series",
    "replay_events",
    "spread_bps",
    "taker_side_volume",
    "trade_statistics",
    "volume_at_or_better",
    "volume_by_price",
    "vwap",
    "vwap_series",
]
