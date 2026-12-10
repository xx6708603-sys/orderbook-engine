"""Limit order book matching engine.

Matching rules (v1, preserved exactly)
--------------------------------------
* Price-time priority: an incoming (taker) order matches the best-priced
  resting (maker) orders first; within one price level, orders fill in
  arrival order (FIFO).
* Trade price is the maker's price.
* Limit orders only trade at prices at least as good as their limit.
* Market orders trade at any available price and never rest.
* GTC limit remainders rest on the book; IOC remainders are cancelled;
  FOK orders either fill completely or are rejected with no trades at all
  and the book left untouched.

Version 2 order handling
------------------------
Account attribution
    Every submission may carry ``account_id`` (``str``/``int``/``None``
    documented, any hashable accepted).  It is stored on the order and
    used only for self-trade prevention.

Stop orders (``STOP_MARKET`` / ``STOP_LIMIT``, GTC only)
    The trigger reference is the **last trade price**.  A stop buy
    triggers when the last trade price is >= its stop price; a stop
    sell triggers when it is <= its stop price.  Before the first trade
    there is no reference price and no stop can trigger.  A stop whose
    condition is already met by the last trade price at submission time
    triggers immediately.  Otherwise it waits in the pending-stop list
    (status OPEN, visible via :meth:`OrderBook.pending_stops`,
    cancellable via :meth:`OrderBook.cancel_order`).

    Trigger checks run after every trade-producing submit or amend.
    Cascades execute one stop at a time and re-evaluate after each
    execution (its trades move the last trade price): among currently
    triggered stops, buys go first in ascending stop-price order, then
    sells in descending stop-price order; ties break by arrival
    sequence.  A triggered stop-market becomes a market order; a
    triggered stop-limit becomes a GTC limit order at its limit price.
    The conversion is recorded on the order: ``triggered`` is True,
    ``triggered_stop_price`` holds the stop price that fired and
    ``original_order_type`` the submitted stop type, while
    ``order_type`` becomes MARKET or LIMIT.  A triggered stop-market
    that finds no liquidity ends CANCELLED (it was accepted, then its
    market remainder expired); a triggered stop-limit rests its
    remainder like any GTC limit.

Iceberg orders (``display_quantity`` on LIMIT / STOP_LIMIT)
    Only the display slice rests visibly; depth snapshots aggregate
    display quantities only, while ``order.remaining`` always reflects
    the full unfilled quantity.  Matching consumes the display slice.
    When a slice fills completely and quantity remains, the next slice
    ``min(display_quantity, remaining)`` refills and the order moves to
    the **back** of its price level with a fresh sequence number (it
    loses time priority to orders already queued at that price -- the
    standard exchange rule).  Refills also happen inside a single
    matching pass: an aggressive taker (including IOC/FOK) may consume
    several slices of the same iceberg, going behind other orders at
    the level between slices.  FOK crossable quantity therefore counts
    an iceberg maker's full remaining quantity.

Post-only (``post_only=True``, LIMIT only)
    If the order would cross the best opposite price it is REJECTED
    with the book untouched and no trades; otherwise it rests as a
    maker.  The check is purely price-based and runs before matching
    and before self-trade prevention.  Post-only on market or stop
    orders is rejected at validation.

Self-trade prevention (``OrderBook(stp_mode=...)``)
    Modes: ``"none"`` (default; self-trades execute normally),
    ``"cancel_taker"``, ``"cancel_maker"`` and ``"cancel_both"``.  An
    unknown mode raises ``ValueError`` at construction.  STP applies
    when taker and maker share the same non-None ``account_id``:

    * ``cancel_taker``: the taker stops matching at the first self
      maker; its remainder is CANCELLED and never rests.
    * ``cancel_maker``: the self maker is cancelled and removed; the
      taker continues against the next maker.
    * ``cancel_both``: the self maker is cancelled and the taker's
      remainder is CANCELLED.

    FOK interplay: the FOK pre-check counts crossable quantity the
    same way matching would reach it.  Under ``cancel_maker`` self
    makers are skipped (they would be cancelled, not traded) and
    non-self quantity behind them counts.  Under ``cancel_taker`` and
    ``cancel_both`` counting stops at the first self maker in
    price-time order, because the taker could never trade past it; if
    the countable quantity is short, the FOK is rejected with the book
    (including self makers) untouched.

Amend (``amend_order``)
    Quantity decreases keep time priority.  Quantity increases and any
    price change lose priority: the order is re-queued at the back of
    its (possibly new) level with a fresh sequence, and a price change
    first matches as a taker at the new price.  Pending stops can be
    amended in quantity, stop price and (stop-limit) limit price; a
    stop-price amend that makes the trigger condition true fires the
    stop immediately.  A post-only order whose amended price would
    cross is refused (``False``, order unchanged).

Event log, snapshot and replay
    ``event_log`` records every submission (including rejects, so id
    and sequence counters replay identically) plus every successful
    cancel and amend.  Internal consequences (STP maker cancels, stop
    triggers) are not separate events; replaying the originating event
    reproduces them.  :func:`replay_events` rebuilds a book from an
    event log, and ``snapshot_state`` / ``OrderBook.restore`` round-trip
    the full state (orders, trades, counters, pending stops, iceberg
    display state, last trade price, STP mode, event log) through
    JSON-serializable dicts.

Data structures (zero dependencies)
-----------------------------------
Each side is ``dict[price_cents, deque[Order]]`` plus a sorted list of
price levels maintained with :mod:`bisect`.  The deque gives O(1) FIFO
matching at the best level; the sorted price list gives O(log n) level
lookup and ordered depth snapshots.  Cancellation removes one order
from its level deque and drops the level when it empties.  Pending
stops live in a plain list scanned after each trade batch; stop counts
are small in the backtesting/teaching workloads this engine targets,
and the scan keeps cascade ordering explicit and deterministic.
"""

from __future__ import annotations

import bisect
from collections import deque
from typing import Any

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
from .validation import (
    accounts_match,
    validate_amend_values,
    validate_order_fields,
    validate_stp_mode,
)


class OrderBook:
    """A single-symbol limit order book with price-time priority matching.

    Parameters
    ----------
    stp_mode:
        Self-trade prevention mode: ``"none"`` (default),
        ``"cancel_taker"``, ``"cancel_maker"`` or ``"cancel_both"``.
        Anything else raises ``ValueError``.
    """

    def __init__(self, stp_mode: str = "none") -> None:
        self._stp_mode = validate_stp_mode(stp_mode)
        self._bids: dict[int, deque[Order]] = {}
        self._asks: dict[int, deque[Order]] = {}
        self._bid_prices: list[int] = []  # ascending; best bid is last
        self._ask_prices: list[int] = []  # ascending; best ask is first
        self._orders: dict[int, Order] = {}  # every order ever submitted
        self._trades: list[Trade] = []
        self._pending_stops: list[Order] = []
        self._event_log: list[dict[str, Any]] = []
        self._last_trade_price: int | None = None
        self._next_order_id = 1
        self._next_trade_id = 1
        self._next_sequence = 1

    # ------------------------------------------------------------------ #
    # Properties / introspection
    # ------------------------------------------------------------------ #

    @property
    def stp_mode(self) -> str:
        """The self-trade prevention mode this book was built with."""
        return self._stp_mode

    @property
    def last_trade_price(self) -> int | None:
        """Price of the most recent trade in cents, or None before any trade.

        This is the stop-trigger reference price.
        """
        return self._last_trade_price

    @property
    def last_trade_price_cents(self) -> int | None:
        """Alias for :attr:`last_trade_price`."""
        return self._last_trade_price

    @property
    def event_log(self) -> list[dict[str, Any]]:
        """Copy of the recorded event log (see module docstring)."""
        return [dict(event) for event in self._event_log]

    @property
    def trades(self) -> list[Trade]:
        """All trades ever executed, in execution order (a copy)."""
        return list(self._trades)

    @property
    def orders(self) -> dict[int, Order]:
        """Copy of the order registry (every order ever submitted)."""
        return dict(self._orders)

    def pending_stops(self) -> list[Order]:
        """Untriggered stop orders, in arrival (sequence) order."""
        return sorted(self._pending_stops, key=lambda o: o.sequence)

    def resting_orders(self, side: Side | None = None) -> list[Order]:
        """Orders resting on the book, best price first, FIFO per level."""
        result: list[Order] = []
        if side is None or side is Side.BUY:
            for price in reversed(self._bid_prices):
                result.extend(self._bids[price])
        if side is None or side is Side.SELL:
            for price in self._ask_prices:
                result.extend(self._asks[price])
        return result

    def all_orders(self) -> list[Order]:
        """Every order ever submitted, ordered by order id."""
        return [self._orders[key] for key in sorted(self._orders)]

    def open_order_count(self) -> int:
        """Number of orders resting on the book plus pending stops."""
        resting = sum(len(level) for level in self._bids.values())
        resting += sum(len(level) for level in self._asks.values())
        return resting + len(self._pending_stops)

    # ------------------------------------------------------------------ #
    # Submission
    # ------------------------------------------------------------------ #

    def submit_order(
        self,
        side: Side,
        quantity: int,
        price_cents: int | None = None,
        order_type: OrderType = OrderType.LIMIT,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
        account_id: Any = None,
        stop_price_cents: int | None = None,
        display_quantity: int | None = None,
        post_only: bool = False,
    ) -> Order:
        """Submit an order, match it, and return it with its final status.

        Invalid orders are not raised as exceptions; they come back with
        ``status == REJECTED`` and never touch the book, mirroring how an
        exchange reports a reject on the order itself.  Trades produced
        by this submission are appended to :attr:`trades`; use
        :meth:`trades_for` to fetch just this order's fills.

        v2 parameters: ``account_id`` attributes the order to an account
        for self-trade prevention; ``stop_price_cents`` is required by
        stop order types; ``display_quantity`` makes a limit order an
        iceberg; ``post_only`` rejects the order if it would cross.
        """
        if order_id is None:
            order_id = self._next_order_id
            self._next_order_id += 1
        elif isinstance(order_id, int) and not isinstance(order_id, bool):
            if order_id >= self._next_order_id:
                self._next_order_id = order_id + 1

        order = Order(
            order_id=order_id,
            side=side,
            order_type=order_type,
            time_in_force=time_in_force,
            quantity=quantity,
            price_cents=price_cents,
            sequence=self._next_sequence,
            account_id=account_id,
            stop_price_cents=stop_price_cents,
            display_quantity=display_quantity,
            post_only=post_only,
        )
        self._next_sequence += 1
        self._record_submit(order)

        if not self._validate(order):
            order.status = OrderStatus.REJECTED
            # Keep the first order with a given id; a duplicate-id reject
            # must not overwrite the original order's record.
            self._orders.setdefault(order.order_id, order)
            return order

        self._orders[order.order_id] = order
        trades_before = len(self._trades)

        if order.order_type.is_stop:
            order.status = OrderStatus.OPEN
            if order.stop_triggered_by(self._last_trade_price):
                self._execute_triggered_stop(order)
                if len(self._trades) > trades_before:
                    self._process_stop_triggers()
            else:
                self._pending_stops.append(order)
            return order

        if order.post_only and self._would_cross(order):
            order.status = OrderStatus.REJECTED
            return order

        # FOK: prove the whole quantity is crossable before trading once,
        # so a shortfall rejects cleanly with the book untouched.
        if time_in_force is TimeInForce.FOK:
            if self._crossable_quantity(order) < order.quantity:
                order.status = OrderStatus.REJECTED
                return order

        stp_cancelled = self._match(order)
        self._settle_taker(order, stp_cancelled=stp_cancelled)

        if len(self._trades) > trades_before:
            self._process_stop_triggers()
        return order

    def _settle_taker(self, order: Order, *, stp_cancelled: bool) -> None:
        """Assign the post-match status of a taker (non-stop) order."""
        if order.remaining == 0:
            order.status = OrderStatus.FILLED
            order.display_remaining = 0 if order.is_iceberg else None
        elif stp_cancelled:
            # STP cancel_taker / cancel_both: remainder never rests.
            order.status = OrderStatus.CANCELLED
            order.display_remaining = 0 if order.is_iceberg else None
        elif order.order_type is OrderType.MARKET:
            # Market orders never rest. No liquidity at all is a reject;
            # a partial fill leaves a cancelled remainder.
            order.status = (
                OrderStatus.REJECTED if order.filled == 0 else OrderStatus.CANCELLED
            )
        elif order.time_in_force is TimeInForce.IOC:
            order.status = OrderStatus.CANCELLED
            order.display_remaining = 0 if order.is_iceberg else None
        elif order.time_in_force is TimeInForce.FOK:
            # Unreachable if _crossable_quantity is correct (FOK either
            # rejected above or filled completely); kept as a safety net.
            order.status = OrderStatus.REJECTED  # pragma: no cover
        else:  # GTC limit: rest the remainder
            order.status = (
                OrderStatus.OPEN if order.filled == 0 else OrderStatus.PARTIALLY_FILLED
            )
            if order.is_iceberg:
                assert order.display_quantity is not None
                order.display_remaining = min(order.display_quantity, order.remaining)
            self._rest(order)

    # Convenience wrappers -------------------------------------------------

    def limit_buy(
        self,
        quantity: int,
        price_cents: int,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
        account_id: Any = None,
        display_quantity: int | None = None,
        post_only: bool = False,
    ) -> Order:
        return self.submit_order(
            Side.BUY,
            quantity,
            price_cents,
            OrderType.LIMIT,
            time_in_force,
            order_id,
            account_id=account_id,
            display_quantity=display_quantity,
            post_only=post_only,
        )

    def limit_sell(
        self,
        quantity: int,
        price_cents: int,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
        account_id: Any = None,
        display_quantity: int | None = None,
        post_only: bool = False,
    ) -> Order:
        return self.submit_order(
            Side.SELL,
            quantity,
            price_cents,
            OrderType.LIMIT,
            time_in_force,
            order_id,
            account_id=account_id,
            display_quantity=display_quantity,
            post_only=post_only,
        )

    def market_buy(
        self,
        quantity: int,
        time_in_force: TimeInForce = TimeInForce.IOC,
        order_id: int | None = None,
        account_id: Any = None,
    ) -> Order:
        return self.submit_order(
            Side.BUY,
            quantity,
            None,
            OrderType.MARKET,
            time_in_force,
            order_id,
            account_id=account_id,
        )

    def market_sell(
        self,
        quantity: int,
        time_in_force: TimeInForce = TimeInForce.IOC,
        order_id: int | None = None,
        account_id: Any = None,
    ) -> Order:
        return self.submit_order(
            Side.SELL,
            quantity,
            None,
            OrderType.MARKET,
            time_in_force,
            order_id,
            account_id=account_id,
        )

    def stop_market_buy(
        self,
        quantity: int,
        stop_price_cents: int,
        order_id: int | None = None,
        account_id: Any = None,
    ) -> Order:
        """Stop-market buy: becomes a market buy once a trade prints at
        or above ``stop_price_cents``."""
        return self.submit_order(
            Side.BUY,
            quantity,
            None,
            OrderType.STOP_MARKET,
            TimeInForce.GTC,
            order_id,
            account_id=account_id,
            stop_price_cents=stop_price_cents,
        )

    def stop_market_sell(
        self,
        quantity: int,
        stop_price_cents: int,
        order_id: int | None = None,
        account_id: Any = None,
    ) -> Order:
        """Stop-market sell: becomes a market sell once a trade prints at
        or below ``stop_price_cents``."""
        return self.submit_order(
            Side.SELL,
            quantity,
            None,
            OrderType.STOP_MARKET,
            TimeInForce.GTC,
            order_id,
            account_id=account_id,
            stop_price_cents=stop_price_cents,
        )

    def stop_limit_buy(
        self,
        quantity: int,
        price_cents: int,
        stop_price_cents: int,
        order_id: int | None = None,
        account_id: Any = None,
        display_quantity: int | None = None,
    ) -> Order:
        """Stop-limit buy: becomes a GTC limit buy at ``price_cents`` once
        a trade prints at or above ``stop_price_cents``."""
        return self.submit_order(
            Side.BUY,
            quantity,
            price_cents,
            OrderType.STOP_LIMIT,
            TimeInForce.GTC,
            order_id,
            account_id=account_id,
            stop_price_cents=stop_price_cents,
            display_quantity=display_quantity,
        )

    def stop_limit_sell(
        self,
        quantity: int,
        price_cents: int,
        stop_price_cents: int,
        order_id: int | None = None,
        account_id: Any = None,
        display_quantity: int | None = None,
    ) -> Order:
        """Stop-limit sell: becomes a GTC limit sell at ``price_cents``
        once a trade prints at or below ``stop_price_cents``."""
        return self.submit_order(
            Side.SELL,
            quantity,
            price_cents,
            OrderType.STOP_LIMIT,
            TimeInForce.GTC,
            order_id,
            account_id=account_id,
            stop_price_cents=stop_price_cents,
            display_quantity=display_quantity,
        )

    # Cancellation / amend / lookup ---------------------------------------

    def cancel_order(self, order_id: int) -> bool:
        """Cancel a resting order or a pending stop order.

        Returns False if the order is not active (unknown id, already
        filled/cancelled/rejected).
        """
        order = self._orders.get(order_id)
        if order is None or not order.is_active:
            return False
        if order in self._pending_stops:
            self._pending_stops.remove(order)
            order.status = OrderStatus.CANCELLED
            self._event_log.append({"event": "cancel", "order_id": order_id})
            return True
        removed = self._remove_from_book(order)
        if not removed and order.price_cents is not None:
            # Defensive: an active non-stop order should always be in a
            # level.  Treat a missing level as not cancellable.
            return False
        order.status = OrderStatus.CANCELLED
        if order.is_iceberg:
            order.display_remaining = 0
        self._event_log.append({"event": "cancel", "order_id": order_id})
        return True

    def amend_order(
        self,
        order_id: int,
        new_quantity: int | None = None,
        new_price_cents: int | None = None,
        new_stop_price_cents: int | None = None,
    ) -> bool:
        """Amend a resting limit order or a pending stop order.

        ``new_quantity`` is the new *total* quantity and must exceed
        the filled amount.  Quantity decreases keep time priority;
        quantity increases and any price change lose it (fresh sequence,
        back of the level).  A price change matches immediately as a
        taker at the new price, then rests any GTC remainder.  Pending
        stops accept quantity, stop-price and (stop-limit) limit-price
        amends; a stop-price amend that satisfies the trigger condition
        fires the stop at once.  A post-only order amended to a crossing
        price is refused.  Returns False (order unchanged) for unknown
        or terminal orders and for invalid values; amending with no new
        values at all also returns False.
        """
        order = self._orders.get(order_id)
        if order is None or not order.is_active:
            return False
        if new_quantity is None and new_price_cents is None and new_stop_price_cents is None:
            return False
        is_pending_stop = order in self._pending_stops
        if not validate_amend_values(
            filled=order.filled,
            new_quantity=new_quantity,
            new_price_cents=new_price_cents,
            new_stop_price_cents=new_stop_price_cents,
            is_stop=is_pending_stop,
            has_limit_price=order.price_cents is not None,
        ):
            return False
        if is_pending_stop:
            return self._amend_pending_stop(
                order, new_quantity, new_price_cents, new_stop_price_cents
            )
        return self._amend_resting(order, new_quantity, new_price_cents)

    def _amend_pending_stop(
        self,
        order: Order,
        new_quantity: int | None,
        new_price_cents: int | None,
        new_stop_price_cents: int | None,
    ) -> bool:
        quantity_increase = new_quantity is not None and new_quantity > order.quantity
        stop_change = (
            new_stop_price_cents is not None
            and new_stop_price_cents != order.stop_price_cents
        )
        price_change = (
            new_price_cents is not None and new_price_cents != order.price_cents
        )
        if new_quantity is not None:
            order.quantity = new_quantity
            if order.is_iceberg and order.display_quantity is not None:
                order.display_quantity = min(order.display_quantity, new_quantity)
        if new_stop_price_cents is not None:
            order.stop_price_cents = new_stop_price_cents
        if new_price_cents is not None:
            order.price_cents = new_price_cents
        if quantity_increase or stop_change or price_change:
            order.sequence = self._next_sequence
            self._next_sequence += 1
        self._event_log.append(
            {
                "event": "amend",
                "order_id": order.order_id,
                "new_quantity": new_quantity,
                "new_price_cents": new_price_cents,
                "new_stop_price_cents": new_stop_price_cents,
            }
        )
        if order.stop_triggered_by(self._last_trade_price):
            trades_before = len(self._trades)
            self._execute_triggered_stop(order)
            if len(self._trades) > trades_before:
                self._process_stop_triggers()
        return True

    def _amend_resting(
        self,
        order: Order,
        new_quantity: int | None,
        new_price_cents: int | None,
    ) -> bool:
        price_change = new_price_cents is not None and new_price_cents != order.price_cents
        if order.post_only and price_change:
            assert new_price_cents is not None
            if self._price_would_cross(order.side, new_price_cents):
                return False
        quantity_decrease = new_quantity is not None and new_quantity < order.quantity
        quantity_increase = new_quantity is not None and new_quantity > order.quantity

        if not price_change and not quantity_increase:
            # Pure decrease (or same-value amend): keep queue position.
            if new_quantity is not None:
                order.quantity = new_quantity
                if order.is_iceberg:
                    assert order.display_quantity is not None
                    order.display_quantity = min(order.display_quantity, new_quantity)
                    if order.display_remaining is not None:
                        order.display_remaining = min(
                            order.display_remaining, order.remaining
                        )
            self._event_log.append(
                {
                    "event": "amend",
                    "order_id": order.order_id,
                    "new_quantity": new_quantity,
                    "new_price_cents": new_price_cents,
                    "new_stop_price_cents": None,
                }
            )
            return True

        # Priority-losing amend: leave the level, take a fresh sequence.
        self._remove_from_book(order)
        if new_quantity is not None:
            order.quantity = new_quantity
            if order.is_iceberg and order.display_quantity is not None:
                order.display_quantity = min(order.display_quantity, new_quantity)
        if new_price_cents is not None:
            order.price_cents = new_price_cents
        order.sequence = self._next_sequence
        self._next_sequence += 1
        self._event_log.append(
            {
                "event": "amend",
                "order_id": order.order_id,
                "new_quantity": new_quantity,
                "new_price_cents": new_price_cents,
                "new_stop_price_cents": None,
            }
        )

        trades_before = len(self._trades)
        if price_change:
            stp_cancelled = self._match(order)
            if order.remaining == 0:
                order.status = OrderStatus.FILLED
                if order.is_iceberg:
                    order.display_remaining = 0
            elif stp_cancelled:
                order.status = OrderStatus.CANCELLED
                if order.is_iceberg:
                    order.display_remaining = 0
            else:
                order.status = (
                    OrderStatus.OPEN
                    if order.filled == 0
                    else OrderStatus.PARTIALLY_FILLED
                )
                if order.is_iceberg:
                    assert order.display_quantity is not None
                    order.display_remaining = min(
                        order.display_quantity, order.remaining
                    )
                self._rest(order)
            if len(self._trades) > trades_before:
                self._process_stop_triggers()
        else:
            # Same-price increase: back of the same level, slice kept.
            order.status = (
                OrderStatus.OPEN if order.filled == 0 else OrderStatus.PARTIALLY_FILLED
            )
            if order.is_iceberg and order.display_remaining is None:
                assert order.display_quantity is not None
                order.display_remaining = min(order.display_quantity, order.remaining)
            self._rest(order)
        return True

    def get_order(self, order_id: int) -> Order | None:
        return self._orders.get(order_id)

    def trades_for(self, order_id: int) -> list[Trade]:
        return [t for t in self._trades if t.involves(order_id)]

    # Market data ----------------------------------------------------------

    def best_bid(self) -> int | None:
        return self._bid_prices[-1] if self._bid_prices else None

    def best_ask(self) -> int | None:
        return self._ask_prices[0] if self._ask_prices else None

    def spread_cents(self) -> int | None:
        bid, ask = self.best_bid(), self.best_ask()
        if bid is None or ask is None:
            return None
        return ask - bid

    def mid_price_cents(self) -> float | None:
        """Midpoint of best bid/ask, or None when either side is empty."""
        bid, ask = self.best_bid(), self.best_ask()
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2

    def depth(self, levels: int = 10) -> BookSnapshot:
        """Aggregated depth snapshot: total *visible* remaining quantity
        and order count per price level, best price first, at most
        ``levels`` deep.  Iceberg orders contribute only their display
        slice to the quantity."""
        bids = [
            self._level_summary(price, self._bids[price])
            for price in reversed(self._bid_prices[-levels:])
        ] if levels > 0 else []
        asks = [
            self._level_summary(price, self._asks[price])
            for price in self._ask_prices[:levels]
        ] if levels > 0 else []
        return BookSnapshot(bids=bids, asks=asks)

    def visible_quantity_at(self, side: Side, price_cents: int) -> int:
        """Visible quantity resting at one price level (0 if none)."""
        book = self._bids if side is Side.BUY else self._asks
        level = book.get(price_cents)
        if level is None:
            return 0
        return sum(o.visible_quantity for o in level)

    def total_quantity_at(self, side: Side, price_cents: int) -> int:
        """Full remaining quantity at one level, iceberg hidden included."""
        book = self._bids if side is Side.BUY else self._asks
        level = book.get(price_cents)
        if level is None:
            return 0
        return sum(o.remaining for o in level)

    # ------------------------------------------------------------------ #
    # Snapshot / restore
    # ------------------------------------------------------------------ #

    def snapshot_state(self) -> dict[str, Any]:
        """JSON-serializable snapshot of the complete book state.

        Includes every order ever submitted (with iceberg display state
        and stop bookkeeping), all trades, id/sequence counters, the
        last trade price, the STP mode, pending stop ids and the event
        log.  ``OrderBook.restore(snapshot_state())`` rebuilds a book
        that behaves identically for all subsequent operations.
        Account ids must be JSON values (str/int/None) for the snapshot
        to be JSON-serializable; other hashables are stored as-is.
        """
        return {
            "version": 2,
            "stp_mode": self._stp_mode,
            "next_order_id": self._next_order_id,
            "next_trade_id": self._next_trade_id,
            "next_sequence": self._next_sequence,
            "last_trade_price_cents": self._last_trade_price,
            "orders": [order.to_dict() for order in self.all_orders()],
            "trades": [trade.to_dict() for trade in self._trades],
            "pending_stop_ids": [o.order_id for o in self.pending_stops()],
            "event_log": self.event_log,
        }

    @classmethod
    def restore(cls, state: dict[str, Any]) -> "OrderBook":
        """Rebuild a book from :meth:`snapshot_state` output.

        Resting levels are rebuilt in sequence order, which reproduces
        FIFO order exactly (iceberg refills and priority-losing amends
        both take fresh sequence numbers).  Raises ``ValueError`` for a
        malformed or unsupported snapshot.
        """
        if not isinstance(state, dict):
            raise ValueError("snapshot state must be a dict")
        if state.get("version") != 2:
            raise ValueError(f"unsupported snapshot version: {state.get('version')!r}")
        try:
            book = cls(stp_mode=state["stp_mode"])
            orders = [Order.from_dict(item) for item in state["orders"]]
            trades = [Trade.from_dict(item) for item in state["trades"]]
            pending_ids = set(state["pending_stop_ids"])
            book._next_order_id = int(state["next_order_id"])
            book._next_trade_id = int(state["next_trade_id"])
            book._next_sequence = int(state["next_sequence"])
            book._last_trade_price = state["last_trade_price_cents"]
            book._event_log = [dict(e) for e in state["event_log"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"malformed snapshot state: {exc}") from exc

        for order in orders:
            if order.order_id in book._orders:
                raise ValueError(f"duplicate order id in snapshot: {order.order_id}")
            book._orders[order.order_id] = order
        book._trades = trades

        resting = [
            o for o in orders if o.is_active and o.order_id not in pending_ids
        ]
        for order in sorted(resting, key=lambda o: o.sequence):
            if order.price_cents is None:
                raise ValueError(
                    f"resting order {order.order_id} has no price in snapshot"
                )
            book._rest(order)
        for order_id in state["pending_stop_ids"]:
            order = book._orders.get(order_id)
            if order is None or not order.is_pending_stop:
                raise ValueError(f"pending stop {order_id} missing in snapshot")
            book._pending_stops.append(order)
        return book

    # ------------------------------------------------------------------ #
    # Internals: validation, crossing, matching
    # ------------------------------------------------------------------ #

    @staticmethod
    def _level_summary(price: int, level: deque[Order]) -> DepthLevel:
        return DepthLevel(
            price_cents=price,
            quantity=sum(o.visible_quantity for o in level),
            order_count=len(level),
        )

    def _validate(self, order: Order) -> bool:
        return validate_order_fields(order, self._orders)

    def _record_submit(self, order: Order) -> None:
        self._event_log.append(
            {
                "event": "submit",
                "side": order.side.value if isinstance(order.side, Side) else str(order.side),
                "quantity": order.quantity,
                "price_cents": order.price_cents,
                "order_type": (
                    order.order_type.value
                    if isinstance(order.order_type, OrderType)
                    else str(order.order_type)
                ),
                "time_in_force": (
                    order.time_in_force.value
                    if isinstance(order.time_in_force, TimeInForce)
                    else str(order.time_in_force)
                ),
                "order_id": order.order_id,
                "account_id": order.account_id,
                "stop_price_cents": order.stop_price_cents,
                "display_quantity": order.display_quantity,
                "post_only": order.post_only,
            }
        )

    def _crosses(self, taker: Order, maker_price: int) -> bool:
        if taker.order_type is OrderType.MARKET:
            return True
        assert taker.price_cents is not None
        if taker.side is Side.BUY:
            return taker.price_cents >= maker_price
        return taker.price_cents <= maker_price

    def _price_would_cross(self, side: Side, price_cents: int) -> bool:
        if side is Side.BUY:
            ask = self.best_ask()
            return ask is not None and price_cents >= ask
        bid = self.best_bid()
        return bid is not None and price_cents <= bid

    def _would_cross(self, order: Order) -> bool:
        if order.price_cents is None:
            return False
        return self._price_would_cross(order.side, order.price_cents)

    def _opposite(self, side: Side):
        """(book dict, price list, best-first price iterator) for the
        side a taker of ``side`` trades against."""
        if side is Side.BUY:
            return self._asks, self._ask_prices, list(self._ask_prices)
        return self._bids, self._bid_prices, list(reversed(self._bid_prices))

    def _is_self_trade(self, taker: Order, maker: Order) -> bool:
        return self._stp_mode != "none" and accounts_match(
            taker.account_id, maker.account_id
        )

    def _crossable_quantity(self, taker: Order) -> int:
        """Quantity a taker could fill right now, STP-aware.

        Iceberg makers count at full remaining quantity (slices refill
        during matching).  Under ``cancel_maker`` self makers are
        skipped; under ``cancel_taker``/``cancel_both`` counting stops
        at the first self maker in price-time order.
        """
        book, _prices, best_first = self._opposite(taker.side)
        total = 0
        for price in best_first:
            if not self._crosses(taker, price):
                break
            for maker in book[price]:
                if self._is_self_trade(taker, maker):
                    if self._stp_mode == "cancel_maker":
                        continue
                    return total
                total += maker.remaining
                if total >= taker.quantity:
                    return total
        return total

    def _match(self, taker: Order) -> bool:
        """Match a taker against the opposite side.

        Returns True when self-trade prevention cancelled the taker's
        remainder (``cancel_taker`` / ``cancel_both``); the caller must
        then settle the taker as CANCELLED without resting it.
        """
        book, prices, _ = self._opposite(taker.side)
        while taker.remaining > 0 and prices:
            best_price = prices[0] if taker.side is Side.BUY else prices[-1]
            if not self._crosses(taker, best_price):
                break
            level = book[best_price]
            stp_stop = self._match_level(taker, level)
            if not level:
                del book[best_price]
                prices.remove(best_price)
            if stp_stop:
                return True
        return False

    def _match_level(self, taker: Order, level: deque[Order]) -> bool:
        """Consume one price level FIFO.  True = STP stopped the taker."""
        while taker.remaining > 0 and level:
            maker = level[0]  # FIFO: oldest order at this price first
            if self._is_self_trade(taker, maker):
                if self._stp_mode == "cancel_taker":
                    return True
                # cancel_maker / cancel_both: remove the self maker.
                level.popleft()
                maker.status = OrderStatus.CANCELLED
                if maker.is_iceberg:
                    maker.display_remaining = 0
                if self._stp_mode == "cancel_both":
                    return True
                continue
            qty = min(taker.remaining, maker.visible_quantity)
            self._execute_trade(taker, maker, qty)
            if maker.remaining == 0:
                maker.status = OrderStatus.FILLED
                if maker.is_iceberg:
                    maker.display_remaining = 0
                level.popleft()
            else:
                maker.status = OrderStatus.PARTIALLY_FILLED
                if maker.is_iceberg and maker.display_remaining == 0:
                    self._refill_iceberg(maker, level)
        return False

    def _execute_trade(self, taker: Order, maker: Order, qty: int) -> None:
        maker.filled += qty
        taker.filled += qty
        if maker.is_iceberg and maker.display_remaining is not None:
            maker.display_remaining -= qty
        buy_id = taker.order_id if taker.side is Side.BUY else maker.order_id
        sell_id = maker.order_id if taker.side is Side.BUY else taker.order_id
        assert maker.price_cents is not None
        self._trades.append(
            Trade(
                trade_id=self._next_trade_id,
                price_cents=maker.price_cents,  # maker price
                quantity=qty,
                buy_order_id=buy_id,
                sell_order_id=sell_id,
                maker_order_id=maker.order_id,
                taker_order_id=taker.order_id,
            )
        )
        self._next_trade_id += 1
        self._last_trade_price = maker.price_cents

    def _refill_iceberg(self, maker: Order, level: deque[Order]) -> None:
        """Refill a spent display slice and send the order to the back
        of its level with a fresh sequence (priority loss)."""
        assert maker.display_quantity is not None
        maker.display_remaining = min(maker.display_quantity, maker.remaining)
        level.popleft()
        maker.sequence = self._next_sequence
        self._next_sequence += 1
        level.append(maker)

    def _rest(self, order: Order) -> None:
        assert order.price_cents is not None
        book = self._bids if order.side is Side.BUY else self._asks
        prices = self._bid_prices if order.side is Side.BUY else self._ask_prices
        level = book.get(order.price_cents)
        if level is None:
            level = deque()
            book[order.price_cents] = level
            bisect.insort(prices, order.price_cents)
        level.append(order)  # append preserves arrival (time) order

    def _remove_from_book(self, order: Order) -> bool:
        """Remove a resting order from its level.  True if it was there."""
        if order.price_cents is None:
            return False
        book = self._bids if order.side is Side.BUY else self._asks
        prices = self._bid_prices if order.side is Side.BUY else self._ask_prices
        level = book.get(order.price_cents)
        if level is None:
            return False
        try:
            level.remove(order)
        except ValueError:
            return False
        if not level:
            del book[order.price_cents]
            idx = bisect.bisect_left(prices, order.price_cents)
            if idx < len(prices) and prices[idx] == order.price_cents:
                prices.pop(idx)
        return True

    # ------------------------------------------------------------------ #
    # Internals: stop triggering
    # ------------------------------------------------------------------ #

    def _execute_triggered_stop(self, order: Order) -> None:
        """Convert a triggered stop and run it through matching."""
        if order in self._pending_stops:
            self._pending_stops.remove(order)
        order.triggered = True
        order.triggered_stop_price = order.stop_price_cents
        order.original_order_type = order.order_type
        # A triggered stop enters the book as a new order at trigger
        # time: it takes a fresh sequence so time priority (and FIFO
        # order within a level) runs from the trigger, not from the
        # original stop submission.
        order.sequence = self._next_sequence
        self._next_sequence += 1
        if order.order_type is OrderType.STOP_MARKET:
            order.order_type = OrderType.MARKET
        else:
            order.order_type = OrderType.LIMIT

        stp_cancelled = self._match(order)
        if order.remaining == 0:
            order.status = OrderStatus.FILLED
            if order.is_iceberg:
                order.display_remaining = 0
        elif stp_cancelled:
            order.status = OrderStatus.CANCELLED
            if order.is_iceberg:
                order.display_remaining = 0
        elif order.order_type is OrderType.MARKET:
            # Triggered stop-market: unfilled remainder expires.
            order.status = OrderStatus.CANCELLED
        else:  # triggered stop-limit rests like a GTC limit
            order.status = (
                OrderStatus.OPEN if order.filled == 0 else OrderStatus.PARTIALLY_FILLED
            )
            if order.is_iceberg:
                assert order.display_quantity is not None
                order.display_remaining = min(order.display_quantity, order.remaining)
            self._rest(order)

    def _process_stop_triggers(self) -> None:
        """Fire triggered stops one at a time until none remain triggered.

        Ordering per round: buys first (ascending stop price), then
        sells (descending stop price); ties by sequence.  Re-evaluating
        after each execution lets cascades follow the moving last trade
        price deterministically.
        """
        while self._last_trade_price is not None:
            triggered = [
                o for o in self._pending_stops if o.stop_triggered_by(self._last_trade_price)
            ]
            if not triggered:
                return
            triggered.sort(
                key=lambda o: (
                    0 if o.side is Side.BUY else 1,
                    o.stop_price_cents if o.side is Side.BUY else -(o.stop_price_cents or 0),
                    o.sequence,
                )
            )
            self._execute_triggered_stop(triggered[0])


def replay_events(
    events: list[dict[str, Any]], stp_mode: str = "none"
) -> OrderBook:
    """Rebuild a book by replaying an event log.

    Accepts the dicts produced by ``OrderBook.event_log`` (submit /
    cancel / amend).  Replaying a book's own log reproduces its depth,
    trade list, order states and counters exactly, because every
    submission -- including rejects, which consume ids and sequences --
    is recorded.  Unknown event types raise ``ValueError``.
    """
    book = OrderBook(stp_mode=stp_mode)
    for event in events:
        kind = event.get("event")
        if kind == "submit":
            book.submit_order(
                Side(event["side"]),
                event["quantity"],
                price_cents=event.get("price_cents"),
                order_type=OrderType(event["order_type"]),
                time_in_force=TimeInForce(event["time_in_force"]),
                order_id=event.get("order_id"),
                account_id=event.get("account_id"),
                stop_price_cents=event.get("stop_price_cents"),
                display_quantity=event.get("display_quantity"),
                post_only=bool(event.get("post_only", False)),
            )
        elif kind == "cancel":
            book.cancel_order(event["order_id"])
        elif kind == "amend":
            book.amend_order(
                event["order_id"],
                new_quantity=event.get("new_quantity"),
                new_price_cents=event.get("new_price_cents"),
                new_stop_price_cents=event.get("new_stop_price_cents"),
            )
        else:
            raise ValueError(f"unknown event type: {kind!r}")
    return book
