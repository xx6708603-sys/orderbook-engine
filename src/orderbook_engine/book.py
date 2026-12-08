"""Limit order book matching engine.

Matching rules
--------------
* Price-time priority: an incoming (taker) order matches the best-priced
  resting (maker) orders first; within one price level, orders fill in
  arrival order (FIFO).
* Trade price is the maker's price.
* Limit orders only trade at prices at least as good as their limit.
* Market orders trade at any available price and never rest.
* GTC limit remainders rest on the book; IOC remainders are cancelled;
  FOK orders either fill completely or are rejected with no trades at all
  and the book left untouched.

Data structures (zero dependencies)
-----------------------------------
Each side is ``dict[price_cents, deque[Order]]`` plus a sorted list of
price levels maintained with :mod:`bisect`.  The deque gives O(1) FIFO
matching at the best level; the sorted price list gives O(log n) level
lookup and ordered depth snapshots.  Cancellation removes one order from
its level deque and drops the level when it empties.
"""

from __future__ import annotations

import bisect
from collections import deque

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


class OrderBook:
    """A single-symbol limit order book with price-time priority matching."""

    def __init__(self) -> None:
        self._bids: dict[int, deque[Order]] = {}
        self._asks: dict[int, deque[Order]] = {}
        self._bid_prices: list[int] = []  # ascending; best bid is last
        self._ask_prices: list[int] = []  # ascending; best ask is first
        self._orders: dict[int, Order] = {}  # every order ever submitted
        self._trades: list[Trade] = []
        self._next_order_id = 1
        self._next_trade_id = 1
        self._next_sequence = 1

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def submit_order(
        self,
        side: Side,
        quantity: int,
        price_cents: int | None = None,
        order_type: OrderType = OrderType.LIMIT,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
    ) -> Order:
        """Submit an order, match it, and return it with its final status.

        Invalid orders are not raised as exceptions; they come back with
        ``status == REJECTED`` and never touch the book, mirroring how an
        exchange reports a reject on the order itself.  Trades produced by
        this submission are appended to :attr:`trades`; use
        :meth:`trades_for` to fetch just this order's fills.
        """
        if order_id is None:
            order_id = self._next_order_id
            self._next_order_id += 1
        elif order_id >= self._next_order_id:
            self._next_order_id = order_id + 1

        order = Order(
            order_id=order_id,
            side=side,
            order_type=order_type,
            time_in_force=time_in_force,
            quantity=quantity,
            price_cents=price_cents,
            sequence=self._next_sequence,
        )
        self._next_sequence += 1

        if not self._validate(order):
            order.status = OrderStatus.REJECTED
            # Keep the first order with a given id; a duplicate-id reject
            # must not overwrite the original order's record.
            self._orders.setdefault(order.order_id, order)
            return order

        self._orders[order.order_id] = order

        # FOK: prove the whole quantity is crossable before trading once,
        # so a shortfall rejects cleanly with the book untouched.
        if time_in_force is TimeInForce.FOK:
            if self._crossable_quantity(order) < order.quantity:
                order.status = OrderStatus.REJECTED
                return order

        self._match(order)

        if order.remaining == 0:
            order.status = OrderStatus.FILLED
        elif order.order_type is OrderType.MARKET:
            # Market orders never rest. No liquidity at all is a reject;
            # a partial fill leaves a cancelled remainder.
            order.status = (
                OrderStatus.REJECTED if order.filled == 0 else OrderStatus.CANCELLED
            )
        elif time_in_force is TimeInForce.IOC:
            order.status = OrderStatus.CANCELLED
        elif time_in_force is TimeInForce.FOK:
            # Unreachable if _crossable_quantity is correct (FOK either
            # rejected above or filled completely); kept as a safety net.
            order.status = OrderStatus.REJECTED  # pragma: no cover
        else:  # GTC limit: rest the remainder
            order.status = (
                OrderStatus.OPEN if order.filled == 0 else OrderStatus.PARTIALLY_FILLED
            )
            self._rest(order)
        return order

    # Convenience wrappers -------------------------------------------------

    def limit_buy(
        self,
        quantity: int,
        price_cents: int,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
    ) -> Order:
        return self.submit_order(
            Side.BUY, quantity, price_cents, OrderType.LIMIT, time_in_force, order_id
        )

    def limit_sell(
        self,
        quantity: int,
        price_cents: int,
        time_in_force: TimeInForce = TimeInForce.GTC,
        order_id: int | None = None,
    ) -> Order:
        return self.submit_order(
            Side.SELL, quantity, price_cents, OrderType.LIMIT, time_in_force, order_id
        )

    def market_buy(
        self,
        quantity: int,
        time_in_force: TimeInForce = TimeInForce.IOC,
        order_id: int | None = None,
    ) -> Order:
        return self.submit_order(
            Side.BUY, quantity, None, OrderType.MARKET, time_in_force, order_id
        )

    def market_sell(
        self,
        quantity: int,
        time_in_force: TimeInForce = TimeInForce.IOC,
        order_id: int | None = None,
    ) -> Order:
        return self.submit_order(
            Side.SELL, quantity, None, OrderType.MARKET, time_in_force, order_id
        )

    # Cancellation / lookup ------------------------------------------------

    def cancel_order(self, order_id: int) -> bool:
        """Cancel a resting order. Returns False if it is not resting
        (unknown id, already filled/cancelled/rejected)."""
        order = self._orders.get(order_id)
        if order is None or not order.is_active:
            return False
        book = self._bids if order.side is Side.BUY else self._asks
        prices = self._bid_prices if order.side is Side.BUY else self._ask_prices
        level = book.get(order.price_cents)  # type: ignore[arg-type]
        if level is not None:
            try:
                level.remove(order)
            except ValueError:  # pragma: no cover - defensive
                pass
            if not level:
                del book[order.price_cents]  # type: ignore[arg-type]
                idx = bisect.bisect_left(prices, order.price_cents)  # type: ignore[arg-type]
                if idx < len(prices) and prices[idx] == order.price_cents:
                    prices.pop(idx)
        order.status = OrderStatus.CANCELLED
        return True

    def get_order(self, order_id: int) -> Order | None:
        return self._orders.get(order_id)

    @property
    def trades(self) -> list[Trade]:
        """All trades ever executed, in execution order (a copy)."""
        return list(self._trades)

    def trades_for(self, order_id: int) -> list[Trade]:
        return [
            t
            for t in self._trades
            if t.buy_order_id == order_id or t.sell_order_id == order_id
        ]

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

    def depth(self, levels: int = 10) -> BookSnapshot:
        """Aggregated depth snapshot: total remaining quantity and order
        count per price level, best price first, at most ``levels`` deep."""
        bids = [
            self._level_summary(price, self._bids[price])
            for price in reversed(self._bid_prices[-levels:])
        ] if levels > 0 else []
        asks = [
            self._level_summary(price, self._asks[price])
            for price in self._ask_prices[:levels]
        ] if levels > 0 else []
        return BookSnapshot(bids=bids, asks=asks)

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    @staticmethod
    def _level_summary(price: int, level: deque[Order]) -> DepthLevel:
        return DepthLevel(
            price_cents=price,
            quantity=sum(o.remaining for o in level),
            order_count=len(level),
        )

    def _validate(self, order: Order) -> bool:
        if not isinstance(order.quantity, int) or isinstance(order.quantity, bool):
            return False
        if order.quantity <= 0:
            return False
        if order.order_type is OrderType.LIMIT:
            if (
                not isinstance(order.price_cents, int)
                or isinstance(order.price_cents, bool)
                or order.price_cents <= 0
            ):
                return False
        else:  # market orders must not carry a price
            if order.price_cents is not None:
                return False
        if order.order_id in self._orders:
            return False
        return True

    def _crosses(self, taker: Order, maker_price: int) -> bool:
        if taker.order_type is OrderType.MARKET:
            return True
        assert taker.price_cents is not None
        if taker.side is Side.BUY:
            return taker.price_cents >= maker_price
        return taker.price_cents <= maker_price

    def _opposite(self, side: Side):
        """(book dict, price list, best-first price iterator) for the
        side a taker of ``side`` trades against."""
        if side is Side.BUY:
            return self._asks, self._ask_prices, list(self._ask_prices)
        return self._bids, self._bid_prices, list(reversed(self._bid_prices))

    def _crossable_quantity(self, taker: Order) -> int:
        book, _prices, best_first = self._opposite(taker.side)
        total = 0
        for price in best_first:
            if not self._crosses(taker, price):
                break
            total += sum(o.remaining for o in book[price])
            if total >= taker.quantity:
                break
        return total

    def _match(self, taker: Order) -> None:
        book, prices, _ = self._opposite(taker.side)
        while taker.remaining > 0 and prices:
            best_price = prices[0] if taker.side is Side.BUY else prices[-1]
            if not self._crosses(taker, best_price):
                break
            level = book[best_price]
            while taker.remaining > 0 and level:
                maker = level[0]  # FIFO: oldest order at this price first
                qty = min(taker.remaining, maker.remaining)
                maker.filled += qty
                taker.filled += qty
                buy_id = taker.order_id if taker.side is Side.BUY else maker.order_id
                sell_id = maker.order_id if taker.side is Side.BUY else taker.order_id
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
                if maker.remaining == 0:
                    maker.status = OrderStatus.FILLED
                    level.popleft()
                else:
                    maker.status = OrderStatus.PARTIALLY_FILLED
            if not level:
                del book[best_price]
                prices.remove(best_price)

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
