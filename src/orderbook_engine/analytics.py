"""Market-data analytics over trades and book state.

Conventions
-----------
* Prices are integer cents everywhere; averages (VWAP, average fill
  price) are floats in cents because they are quotients, and are
  ``None`` when undefined (no trades / no fill) rather than a
  misleading zero.
* Trades carry no timestamps in this engine, so time-bucketed series
  are bucketed by **trade count**: :func:`ohlc` groups consecutive
  trades into buckets of ``bucket_size`` trades.  The final bucket may
  be partial.
* Book-walking estimates (:func:`estimate_slippage`,
  :func:`volume_at_or_better`) use **visible** quantities only:
  iceberg orders contribute their current display slice, never their
  hidden remainder.  An estimate therefore answers "what does the
  visible book promise", which is the conservative, reproducible
  reading of a depth snapshot.
* Slippage sign: positive means worse than the reference price for
  the taker.  For a buy, ``avg - reference``; for a sell,
  ``reference - avg``.  The reference is the mid price when both
  sides of the book exist, otherwise the best opposite price.
* Invalid analytic parameters (non-positive window / bucket /
  quantity) raise ``ValueError``; analytics are read-only queries, so
  there is no order object to hang a REJECTED status on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .models import Side, Trade
from .validation import require_positive_int


@dataclass(frozen=True)
class OHLCBar:
    """One trade-count bucket of price action.

    ``open_cents`` is the first trade price in the bucket,
    ``close_cents`` the last; ``volume`` sums quantities and ``count``
    is the number of trades in the bucket (the last bucket of a series
    may hold fewer than ``bucket_size`` trades).
    """

    open_cents: int
    high_cents: int
    low_cents: int
    close_cents: int
    volume: int
    count: int

    @property
    def range_cents(self) -> int:
        return self.high_cents - self.low_cents

    def as_dict(self) -> dict[str, int]:
        return {
            "open": self.open_cents,
            "high": self.high_cents,
            "low": self.low_cents,
            "close": self.close_cents,
            "volume": self.volume,
            "count": self.count,
        }


@dataclass(frozen=True)
class TradeStatistics:
    """Summary statistics over a trade list."""

    count: int
    total_volume: int
    total_value_cents: int
    min_price_cents: int | None
    max_price_cents: int | None
    first_price_cents: int | None
    last_price_cents: int | None
    vwap_cents: float | None

    @property
    def price_range_cents(self) -> int | None:
        if self.min_price_cents is None or self.max_price_cents is None:
            return None
        return self.max_price_cents - self.min_price_cents

    @property
    def average_trade_size(self) -> float | None:
        if self.count == 0:
            return None
        return self.total_volume / self.count

    def as_dict(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "total_volume": self.total_volume,
            "total_value_cents": self.total_value_cents,
            "min_price_cents": self.min_price_cents,
            "max_price_cents": self.max_price_cents,
            "first_price_cents": self.first_price_cents,
            "last_price_cents": self.last_price_cents,
            "vwap_cents": self.vwap_cents,
        }


@dataclass(frozen=True)
class SlippageEstimate:
    """Result of walking the visible book without executing.

    ``filled_quantity`` is how much of ``quantity`` the visible book
    could fill; ``unfilled_quantity`` is the shortfall.
    ``avg_price_cents`` and ``worst_price_cents`` describe the fills
    that would occur (``None`` when nothing can fill).
    ``reference_price_cents`` is the mid price when both sides exist,
    else the best opposite price, else ``None``.
    ``slippage_vs_mid_cents`` / ``slippage_bps`` are positive when the
    average fill is worse than the reference for the taker.
    """

    side: Side
    quantity: int
    filled_quantity: int
    unfilled_quantity: int
    avg_price_cents: float | None
    worst_price_cents: int | None
    reference_price_cents: float | None
    slippage_vs_mid_cents: float | None
    slippage_bps: float | None
    total_cost_cents: int
    levels_consumed: int

    @property
    def fully_fillable(self) -> bool:
        return self.unfilled_quantity == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "side": self.side.value,
            "quantity": self.quantity,
            "filled_quantity": self.filled_quantity,
            "unfilled_quantity": self.unfilled_quantity,
            "avg_price_cents": self.avg_price_cents,
            "worst_price_cents": self.worst_price_cents,
            "reference_price_cents": self.reference_price_cents,
            "slippage_vs_mid_cents": self.slippage_vs_mid_cents,
            "slippage_bps": self.slippage_bps,
            "total_cost_cents": self.total_cost_cents,
            "levels_consumed": self.levels_consumed,
        }


# ---------------------------------------------------------------------- #
# Trade-list analytics
# ---------------------------------------------------------------------- #


def _materialize(trades: Iterable[Trade]) -> list[Trade]:
    return list(trades)


def vwap(trades: Iterable[Trade], window: int | None = None) -> float | None:
    """Volume-weighted average price in cents (float).

    ``window`` restricts the calculation to the last ``window`` trades.
    Returns ``None`` when there are no trades in scope or their total
    volume is zero.  Raises ``ValueError`` for a non-positive window.
    """
    items = _materialize(trades)
    if window is not None:
        require_positive_int(window, "window")
        items = items[-window:]
    total_volume = sum(t.quantity for t in items)
    if total_volume == 0:
        return None
    return sum(t.price_cents * t.quantity for t in items) / total_volume


def vwap_series(trades: Iterable[Trade], window: int) -> list[float | None]:
    """Rolling VWAP after each trade, over the trailing ``window`` trades.

    The result has one entry per trade; early entries use whatever
    trades exist so far.  Entries are ``None`` only if the trailing
    volume is zero, which cannot happen for real trades.
    """
    require_positive_int(window, "window")
    items = _materialize(trades)
    series: list[float | None] = []
    for index in range(len(items)):
        start = max(0, index - window + 1)
        series.append(vwap(items[start : index + 1]))
    return series


def ohlc(trades: Iterable[Trade], bucket_size: int = 10) -> list[OHLCBar]:
    """OHLC bars bucketed by trade count (trades have no timestamps).

    Consecutive trades are grouped into buckets of ``bucket_size``;
    the last bucket may be partial.  An empty trade list yields an
    empty series.  Raises ``ValueError`` for a non-positive bucket.
    """
    require_positive_int(bucket_size, "bucket_size")
    items = _materialize(trades)
    bars: list[OHLCBar] = []
    for start in range(0, len(items), bucket_size):
        bucket = items[start : start + bucket_size]
        prices = [t.price_cents for t in bucket]
        bars.append(
            OHLCBar(
                open_cents=prices[0],
                high_cents=max(prices),
                low_cents=min(prices),
                close_cents=prices[-1],
                volume=sum(t.quantity for t in bucket),
                count=len(bucket),
            )
        )
    return bars


def trade_statistics(trades: Iterable[Trade]) -> TradeStatistics:
    """Count, volume, value, price range and VWAP over a trade list."""
    items = _materialize(trades)
    if not items:
        return TradeStatistics(
            count=0,
            total_volume=0,
            total_value_cents=0,
            min_price_cents=None,
            max_price_cents=None,
            first_price_cents=None,
            last_price_cents=None,
            vwap_cents=None,
        )
    prices = [t.price_cents for t in items]
    return TradeStatistics(
        count=len(items),
        total_volume=sum(t.quantity for t in items),
        total_value_cents=sum(t.value_cents for t in items),
        min_price_cents=min(prices),
        max_price_cents=max(prices),
        first_price_cents=prices[0],
        last_price_cents=prices[-1],
        vwap_cents=vwap(items),
    )


def volume_by_price(trades: Iterable[Trade]) -> list[tuple[int, int]]:
    """Total traded volume per price, ascending by price."""
    totals: dict[int, int] = {}
    for trade in trades:
        totals[trade.price_cents] = totals.get(trade.price_cents, 0) + trade.quantity
    return sorted(totals.items())


def taker_side_volume(trades: Iterable[Trade]) -> tuple[int, int]:
    """(buy-initiated volume, sell-initiated volume) by taker side."""
    buy_volume = 0
    sell_volume = 0
    for trade in trades:
        if trade.taker_side is Side.BUY:
            buy_volume += trade.quantity
        else:
            sell_volume += trade.quantity
    return buy_volume, sell_volume


def cumulative_volume(trades: Iterable[Trade]) -> list[int]:
    """Running total volume after each trade."""
    result: list[int] = []
    running = 0
    for trade in trades:
        running += trade.quantity
        result.append(running)
    return result


def price_series(trades: Iterable[Trade]) -> list[int]:
    """Trade prices in execution order."""
    return [t.price_cents for t in trades]


def largest_trades(trades: Iterable[Trade], count: int = 5) -> list[Trade]:
    """The ``count`` largest trades by quantity (ties: earliest first)."""
    require_positive_int(count, "count")
    items = _materialize(trades)
    ranked = sorted(items, key=lambda t: (-t.quantity, t.trade_id))
    return ranked[:count]


# ---------------------------------------------------------------------- #
# Book analytics
# ---------------------------------------------------------------------- #


def mid_price_cents(book: Any) -> float | None:
    """Mid price of the book, or None when either side is empty."""
    return book.mid_price_cents()


def spread_bps(book: Any) -> float | None:
    """Bid-ask spread in basis points of the mid price.

    Returns None when either side is empty (no mid to divide by).
    """
    spread = book.spread_cents()
    mid = book.mid_price_cents()
    if spread is None or mid is None or mid == 0:
        return None
    return spread / mid * 10_000


def cumulative_depth(
    book: Any, levels: int = 10
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Cumulative visible depth per side.

    Returns ``(bids_cum, asks_cum)`` where each entry is
    ``(price_cents, cumulative_visible_quantity)`` from the best price
    outward, over at most ``levels`` price levels.
    """
    require_positive_int(levels, "levels")
    snapshot = book.depth(levels=levels)
    bids_cum: list[tuple[int, int]] = []
    running = 0
    for level in snapshot.bids:
        running += level.quantity
        bids_cum.append((level.price_cents, running))
    asks_cum: list[tuple[int, int]] = []
    running = 0
    for level in snapshot.asks:
        running += level.quantity
        asks_cum.append((level.price_cents, running))
    return bids_cum, asks_cum


def imbalance(book: Any, levels: int = 10) -> float:
    """Order-book imbalance over the top ``levels`` levels per side.

    ``(bid_qty - ask_qty) / (bid_qty + ask_qty)`` over visible
    quantities, in [-1, 1]; positive means bid-heavy.  Returns 0.0
    when both sides are empty within the window.
    """
    require_positive_int(levels, "levels")
    snapshot = book.depth(levels=levels)
    bid_qty = snapshot.total_bid_quantity
    ask_qty = snapshot.total_ask_quantity
    if bid_qty + ask_qty == 0:
        return 0.0
    return (bid_qty - ask_qty) / (bid_qty + ask_qty)


def _opposite_visible_levels(book: Any, side: Side):
    """Yield (price_cents, visible_quantity) best-first for the side a
    taker of ``side`` trades against, stopping as soon as the caller
    stops iterating.

    Uses the engine's level structure when available so a walk that
    fills within the first few levels never aggregates the whole
    book; falls back to a full depth snapshot for duck-typed books
    that only expose ``depth()``.
    """
    asks = getattr(book, "_asks", None)
    bids = getattr(book, "_bids", None)
    if asks is not None and bids is not None:
        if side is Side.BUY:
            for price in book._ask_prices:
                yield price, sum(o.visible_quantity for o in asks[price])
        else:
            for price in reversed(book._bid_prices):
                yield price, sum(o.visible_quantity for o in bids[price])
        return
    snapshot = book.depth(levels=10_000)
    levels = snapshot.asks if side is Side.BUY else snapshot.bids
    for level in levels:
        yield level.price_cents, level.quantity


def volume_at_or_better(book: Any, side: Side | str, price_cents: int) -> int:
    """Visible quantity a taker of ``side`` could fill at ``price_cents``
    or better (buys: asks <= price; sells: bids >= price)."""
    parsed = Side.parse(side)
    require_positive_int(price_cents, "price_cents")
    total = 0
    for price, quantity in _opposite_visible_levels(book, parsed):
        if parsed is Side.BUY and price > price_cents:
            break
        if parsed is Side.SELL and price < price_cents:
            break
        total += quantity
    return total


def estimate_slippage(
    book: Any, side: Side | str, quantity: int
) -> SlippageEstimate:
    """Estimate the cost of a marketable order without executing it.

    Walks the opposite side best-first over **visible** quantities
    (iceberg display slices only).  The reference price is the mid
    when both sides exist, otherwise the best opposite price.
    Slippage is positive when the average fill is worse than the
    reference for the taker; ``slippage_bps`` expresses the same
    difference in basis points of the reference.  Raises ValueError
    for a non-positive quantity or an unparseable side.  The book is
    not modified.
    """
    parsed = Side.parse(side)
    require_positive_int(quantity, "quantity")

    remaining = quantity
    filled = 0
    total_cost = 0
    worst_price: int | None = None
    levels_consumed = 0
    best_opposite: int | None = None
    for price, level_quantity in _opposite_visible_levels(book, parsed):
        if best_opposite is None:
            best_opposite = price
        if remaining == 0:
            break
        take = min(remaining, level_quantity)
        if take <= 0:
            continue
        filled += take
        remaining -= take
        total_cost += take * price
        worst_price = price
        levels_consumed += 1

    mid = book.mid_price_cents()
    if mid is not None:
        reference: float | None = mid
    elif best_opposite is not None:
        reference = float(best_opposite)
    else:
        reference = None

    if filled == 0:
        return SlippageEstimate(
            side=parsed,
            quantity=quantity,
            filled_quantity=0,
            unfilled_quantity=quantity,
            avg_price_cents=None,
            worst_price_cents=None,
            reference_price_cents=reference,
            slippage_vs_mid_cents=None,
            slippage_bps=None,
            total_cost_cents=0,
            levels_consumed=0,
        )

    avg_price = total_cost / filled
    if reference is None:
        slippage = None
        slippage_bps = None
    else:
        if parsed is Side.BUY:
            slippage = avg_price - reference
        else:
            slippage = reference - avg_price
        slippage_bps = slippage / reference * 10_000 if reference else None

    return SlippageEstimate(
        side=parsed,
        quantity=quantity,
        filled_quantity=filled,
        unfilled_quantity=remaining,
        avg_price_cents=avg_price,
        worst_price_cents=worst_price,
        reference_price_cents=reference,
        slippage_vs_mid_cents=slippage,
        slippage_bps=slippage_bps,
        total_cost_cents=total_cost,
        levels_consumed=levels_consumed,
    )


def depth_summary(book: Any, levels: int = 5) -> dict[str, Any]:
    """Compact JSON-friendly summary of the visible book.

    Bundles best prices, spread (cents and bps), mid, imbalance and
    cumulative depth -- the numbers a strategy dashboard typically
    wants in one call.
    """
    require_positive_int(levels, "levels")
    bids_cum, asks_cum = cumulative_depth(book, levels=levels)
    return {
        "best_bid_cents": book.best_bid(),
        "best_ask_cents": book.best_ask(),
        "spread_cents": book.spread_cents(),
        "spread_bps": spread_bps(book),
        "mid_price_cents": book.mid_price_cents(),
        "last_trade_price_cents": book.last_trade_price,
        "imbalance": imbalance(book, levels=levels),
        "bids_cumulative": bids_cum,
        "asks_cumulative": asks_cum,
        "pending_stops": len(book.pending_stops()),
    }
