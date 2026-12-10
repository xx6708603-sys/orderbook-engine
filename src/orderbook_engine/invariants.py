"""Structural invariant checker for :class:`OrderBook`.

:func:`check_invariants` inspects a book's internal state and returns
a list of human-readable violation strings; an empty list means the
book is healthy.  It is written as an independent recomputation (it
rebuilds depth aggregates, fill totals and conservation sums from the
order registry and trade list rather than trusting the engine's own
bookkeeping), so it can catch engine bugs instead of echoing them.
Randomized tests call it after every event.

Checked invariants:

* the book is not crossed (best bid < best ask when both exist);
* price lists are sorted, unique, and match the level dicts; no empty
  levels are left behind;
* FIFO within each level follows sequence order;
* every resting order is active with ``remaining > 0``, appears in
  exactly one level, and is the same object as the registry entry;
* terminal orders (filled/cancelled/rejected) appear in no level;
* iceberg display state: resting icebergs have
  ``0 < display_remaining <= remaining`` and
  ``display_remaining <= display_quantity``;
* pending stops are active stop orders, appear in no level, and are
  not marked triggered; triggered stops are never pending;
* per-order trade quantities sum to ``order.filled`` for every order,
  and every trade references known buy/sell orders;
* trade ids are strictly increasing and below the next-id counter;
* conservation: total buy-side filled equals total sell-side filled
  equals total traded quantity;
* depth aggregates equal a manual recomputation over visible
  quantities;
* the last trade price equals the final trade's price (or is None
  when there are no trades).
"""

from __future__ import annotations

from typing import Any

from .models import OrderStatus, Side


def check_invariants(book: Any) -> list[str]:
    """Return invariant violations for ``book`` (empty list = healthy)."""
    violations: list[str] = []
    violations.extend(_check_price_structure(book))
    violations.extend(_check_levels(book))
    violations.extend(_check_pending_stops(book))
    violations.extend(_check_trades_and_fills(book))
    violations.extend(_check_depth(book))
    violations.extend(_check_last_price(book))
    return violations


def assert_invariants(book: Any) -> None:
    """Raise AssertionError listing every violation, if any exist."""
    violations = check_invariants(book)
    if violations:
        joined = "\n".join(f"- {item}" for item in violations)
        raise AssertionError(f"order book invariant violations:\n{joined}")


def _check_price_structure(book: Any) -> list[str]:
    violations: list[str] = []
    bid, ask = book.best_bid(), book.best_ask()
    if bid is not None and ask is not None and bid >= ask:
        violations.append(f"book crossed: best bid {bid} >= best ask {ask}")
    for name, prices, levels in (
        ("bid", book._bid_prices, book._bids),
        ("ask", book._ask_prices, book._asks),
    ):
        if prices != sorted(prices):
            violations.append(f"{name} price list is not sorted ascending")
        if len(set(prices)) != len(prices):
            violations.append(f"{name} price list contains duplicates")
        if set(prices) != set(levels.keys()):
            violations.append(f"{name} price list and level dict disagree")
        for price, level in levels.items():
            if not level:
                violations.append(f"empty {name} level left at price {price}")
    return violations


def _check_levels(book: Any) -> list[str]:
    violations: list[str] = []
    seen: dict[int, int] = {}
    for side, levels in ((Side.BUY, book._bids), (Side.SELL, book._asks)):
        for price, level in levels.items():
            sequences = [order.sequence for order in level]
            if sequences != sorted(sequences):
                violations.append(
                    f"FIFO violated at {side.value} price {price}: "
                    f"sequences {sequences}"
                )
            for order in level:
                seen[order.order_id] = seen.get(order.order_id, 0) + 1
                if order.side is not side:
                    violations.append(
                        f"order {order.order_id} rests on wrong side {side.value}"
                    )
                if order.price_cents != price:
                    violations.append(
                        f"order {order.order_id} price {order.price_cents} "
                        f"!= level price {price}"
                    )
                if not order.is_active:
                    violations.append(
                        f"resting order {order.order_id} has status "
                        f"{order.status.value}"
                    )
                if order.remaining <= 0:
                    violations.append(
                        f"resting order {order.order_id} remaining "
                        f"{order.remaining} <= 0"
                    )
                if book._orders.get(order.order_id) is not order:
                    violations.append(
                        f"resting order {order.order_id} is not the registry object"
                    )
                if order.is_pending_stop:
                    violations.append(
                        f"pending stop {order.order_id} rests in a book level"
                    )
                violations.extend(_check_iceberg_state(order))
    for order_id, count in seen.items():
        if count > 1:
            violations.append(f"order {order_id} appears in {count} levels")
    for order in book._orders.values():
        if order.status.is_terminal and order.order_id in seen:
            violations.append(
                f"terminal order {order.order_id} ({order.status.value}) "
                "still rests in a level"
            )
        if order.filled < 0 or order.filled > order.quantity:
            violations.append(
                f"order {order.order_id} filled {order.filled} outside "
                f"[0, {order.quantity}]"
            )
        if order.status is OrderStatus.FILLED and order.remaining != 0:
            violations.append(
                f"filled order {order.order_id} still has remaining "
                f"{order.remaining}"
            )
    return violations


def _check_iceberg_state(order: Any) -> list[str]:
    violations: list[str] = []
    if not order.is_iceberg:
        if order.display_remaining is not None:
            violations.append(
                f"non-iceberg order {order.order_id} has display_remaining set"
            )
        return violations
    if order.display_remaining is None:
        violations.append(
            f"resting iceberg {order.order_id} has no display_remaining"
        )
        return violations
    if order.display_remaining <= 0:
        violations.append(
            f"resting iceberg {order.order_id} display_remaining "
            f"{order.display_remaining} <= 0"
        )
    if order.display_remaining > order.remaining:
        violations.append(
            f"iceberg {order.order_id} display_remaining "
            f"{order.display_remaining} > remaining {order.remaining}"
        )
    if (
        order.display_quantity is not None
        and order.display_remaining > order.display_quantity
    ):
        violations.append(
            f"iceberg {order.order_id} display_remaining "
            f"{order.display_remaining} > display_quantity "
            f"{order.display_quantity}"
        )
    return violations


def _check_pending_stops(book: Any) -> list[str]:
    violations: list[str] = []
    pending_ids = [order.order_id for order in book._pending_stops]
    if len(set(pending_ids)) != len(pending_ids):
        violations.append("pending stop list contains duplicates")
    resting_ids = {
        order.order_id
        for levels in (book._bids, book._asks)
        for level in levels.values()
        for order in level
    }
    for order in book._pending_stops:
        if not order.order_type.is_stop:
            violations.append(f"pending stop {order.order_id} is not a stop type")
        if order.triggered:
            violations.append(f"pending stop {order.order_id} marked triggered")
        if not order.is_active:
            violations.append(
                f"pending stop {order.order_id} has status {order.status.value}"
            )
        if order.order_id in resting_ids:
            violations.append(f"pending stop {order.order_id} also rests in a level")
        if order.filled != 0:
            violations.append(
                f"pending stop {order.order_id} has filled {order.filled}"
            )
    for order in book._orders.values():
        if order.is_pending_stop and order.order_id not in set(pending_ids):
            violations.append(
                f"active stop {order.order_id} missing from pending list"
            )
    return violations


def _check_trades_and_fills(book: Any) -> list[str]:
    violations: list[str] = []
    trades = book._trades
    trade_ids = [t.trade_id for t in trades]
    if trade_ids != sorted(trade_ids) or len(set(trade_ids)) != len(trade_ids):
        violations.append("trade ids are not strictly increasing")
    if trade_ids and trade_ids[-1] >= book._next_trade_id:
        violations.append("trade id reached or passed the next-trade counter")

    filled_by_order: dict[int, int] = {}
    buy_filled = 0
    sell_filled = 0
    for trade in trades:
        if trade.quantity <= 0:
            violations.append(f"trade {trade.trade_id} has non-positive quantity")
        if trade.price_cents <= 0:
            violations.append(f"trade {trade.trade_id} has non-positive price")
        for order_id in (trade.buy_order_id, trade.sell_order_id):
            if order_id not in book._orders:
                violations.append(
                    f"trade {trade.trade_id} references unknown order {order_id}"
                )
            filled_by_order[order_id] = filled_by_order.get(order_id, 0) + trade.quantity
        buy_filled += trade.quantity
        sell_filled += trade.quantity
        if trade.maker_order_id not in (trade.buy_order_id, trade.sell_order_id):
            violations.append(f"trade {trade.trade_id} maker is not a party")
        if trade.taker_order_id not in (trade.buy_order_id, trade.sell_order_id):
            violations.append(f"trade {trade.trade_id} taker is not a party")
        if trade.maker_order_id == trade.taker_order_id:
            violations.append(f"trade {trade.trade_id} maker equals taker")

    for order in book._orders.values():
        traded = filled_by_order.get(order.order_id, 0)
        if traded != order.filled:
            violations.append(
                f"order {order.order_id} filled {order.filled} != "
                f"traded quantity {traded}"
            )

    total_traded = sum(t.quantity for t in trades)
    registry_buy = sum(
        o.filled for o in book._orders.values() if o.side is Side.BUY
    )
    registry_sell = sum(
        o.filled for o in book._orders.values() if o.side is Side.SELL
    )
    if registry_buy != total_traded or registry_sell != total_traded:
        violations.append(
            f"conservation violated: buy filled {registry_buy}, sell "
            f"filled {registry_sell}, traded {total_traded}"
        )
    if buy_filled != sell_filled:  # structurally equal; kept for clarity
        violations.append("buy and sell trade volumes differ")
    return violations


def _check_depth(book: Any) -> list[str]:
    violations: list[str] = []
    snapshot = book.depth(levels=10_000)
    expected_bids = [
        (
            price,
            sum(o.visible_quantity for o in book._bids[price]),
            len(book._bids[price]),
        )
        for price in reversed(book._bid_prices)
    ]
    expected_asks = [
        (
            price,
            sum(o.visible_quantity for o in book._asks[price]),
            len(book._asks[price]),
        )
        for price in book._ask_prices
    ]
    actual_bids = [
        (lvl.price_cents, lvl.quantity, lvl.order_count) for lvl in snapshot.bids
    ]
    actual_asks = [
        (lvl.price_cents, lvl.quantity, lvl.order_count) for lvl in snapshot.asks
    ]
    if actual_bids != expected_bids:
        violations.append("bid depth aggregates disagree with recomputation")
    if actual_asks != expected_asks:
        violations.append("ask depth aggregates disagree with recomputation")
    return violations


def _check_last_price(book: Any) -> list[str]:
    if not book._trades:
        if book._last_trade_price is not None:
            return ["last trade price set before any trade"]
        return []
    if book._last_trade_price != book._trades[-1].price_cents:
        return [
            f"last trade price {book._last_trade_price} != final trade "
            f"price {book._trades[-1].price_cents}"
        ]
    return []
