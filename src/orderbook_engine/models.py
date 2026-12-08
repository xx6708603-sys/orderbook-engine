"""Core data types for the order book engine.

Price representation
--------------------
Prices are integer cents (``price_cents``), e.g. ``10000`` means 100.00.
Quantities are positive integers (units / lots).

Why integer cents instead of ``float`` or ``Decimal``?

* ``float`` cannot represent most decimal prices exactly (0.1 + 0.2 != 0.3),
  which would make price comparisons and trade prices nondeterministic.
* ``Decimal`` is exact but slower, needs context/rounding configuration,
  and makes hashing/sorting keys heavier.
* Integer cents are exact, fast to compare/sort/hash, and match how real
  exchanges think: prices live on a discrete tick grid.  To use a finer
  tick, scale the integer (e.g. use 1/10000 units); the engine is agnostic
  to the scale as long as every price uses the same one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(Enum):
    LIMIT = "limit"
    MARKET = "market"


class TimeInForce(Enum):
    GTC = "GTC"  # Good-Til-Cancelled: unfilled remainder rests on the book
    IOC = "IOC"  # Immediate-Or-Cancel: fill what you can now, cancel the rest
    FOK = "FOK"  # Fill-Or-Kill: fill completely now, or reject entirely


class OrderStatus(Enum):
    OPEN = "open"  # resting on the book, nothing filled yet
    PARTIALLY_FILLED = "partially_filled"  # resting, some quantity filled
    FILLED = "filled"  # completely filled
    CANCELLED = "cancelled"  # cancelled (explicitly, or IOC/market remainder)
    REJECTED = "rejected"  # never accepted (invalid, FOK shortfall, no liquidity)


@dataclass
class Order:
    """A single order and its live execution state.

    ``filled`` only ever increases. ``remaining`` is derived, never stored,
    so the two can never disagree.
    """

    order_id: int
    side: Side
    order_type: OrderType
    time_in_force: TimeInForce
    quantity: int
    price_cents: int | None = None  # None for market orders
    filled: int = 0
    status: OrderStatus = OrderStatus.OPEN
    sequence: int = 0  # arrival sequence number; defines time priority

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled

    @property
    def is_active(self) -> bool:
        """True while the order is resting on the book."""
        return self.status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED)

    def __repr__(self) -> str:  # compact, stable output for examples/logs
        price = "-" if self.price_cents is None else str(self.price_cents)
        return (
            f"Order(id={self.order_id}, side={self.side.value}, "
            f"type={self.order_type.value}, tif={self.time_in_force.value}, "
            f"price_cents={price}, qty={self.quantity}, filled={self.filled}, "
            f"status={self.status.value})"
        )


@dataclass(frozen=True)
class Trade:
    """One execution between a resting (maker) and an incoming (taker) order.

    The trade price is always the maker's (resting order's) price.
    """

    trade_id: int
    price_cents: int
    quantity: int
    buy_order_id: int
    sell_order_id: int
    maker_order_id: int
    taker_order_id: int

    def __repr__(self) -> str:
        return (
            f"Trade(id={self.trade_id}, price_cents={self.price_cents}, "
            f"qty={self.quantity}, buy_order_id={self.buy_order_id}, "
            f"sell_order_id={self.sell_order_id}, "
            f"maker_order_id={self.maker_order_id}, "
            f"taker_order_id={self.taker_order_id})"
        )


@dataclass(frozen=True)
class DepthLevel:
    """Aggregated quantity resting at one price level."""

    price_cents: int
    quantity: int  # total remaining quantity at this price
    order_count: int  # number of resting orders at this price

    def __repr__(self) -> str:
        return (
            f"DepthLevel(price_cents={self.price_cents}, "
            f"qty={self.quantity}, orders={self.order_count})"
        )


@dataclass
class BookSnapshot:
    """Aggregated depth snapshot, best price first on each side."""

    bids: list[DepthLevel] = field(default_factory=list)
    asks: list[DepthLevel] = field(default_factory=list)
