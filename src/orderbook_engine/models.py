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

Version 2 additions
-------------------
The v2 model layer keeps every v1 field in its original position and
appends new fields after them, each with a default, so code that
constructed :class:`Order` positionally under v1 keeps working:

* ``account_id`` -- optional account attribution used by self-trade
  prevention.  Any hashable value is accepted (``str`` and ``int`` are
  the documented, JSON-friendly choices); ``None`` means unattributed.
* ``stop_price_cents`` -- trigger price for stop orders.
* ``display_quantity`` / ``display_remaining`` -- iceberg display slice.
  ``display_quantity`` is the configured slice size; ``display_remaining``
  is how much of the current slice is still visible on the book
  (``None`` until an iceberg order first rests).
* ``post_only`` -- the order must rest as a maker or be rejected.
* ``triggered`` / ``triggered_stop_price`` / ``original_order_type`` --
  stop-order conversion bookkeeping.  When a stop triggers, its
  ``order_type`` becomes ``MARKET`` or ``LIMIT`` (it now behaves exactly
  like that order type) while ``original_order_type`` preserves the
  stop type it was submitted as and ``triggered_stop_price`` records the
  stop price that fired.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Side(Enum):
    BUY = "buy"
    SELL = "sell"

    @property
    def opposite(self) -> "Side":
        """The other side of the book."""
        return Side.SELL if self is Side.BUY else Side.BUY

    @classmethod
    def parse(cls, value: "Side | str") -> "Side":
        """Parse a side from a :class:`Side` or a case-insensitive string.

        Raises ``ValueError`` for anything else.  Used by the analytics
        helpers, which accept friendly string inputs.
        """
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            for member in cls:
                if member.value == lowered:
                    return member
        raise ValueError(f"invalid side: {value!r}")


class OrderType(Enum):
    LIMIT = "limit"
    MARKET = "market"
    STOP_MARKET = "stop_market"
    STOP_LIMIT = "stop_limit"

    @property
    def is_stop(self) -> bool:
        """True for the two stop order types."""
        return self in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT)

    @property
    def is_limit_like(self) -> bool:
        """True for order types that carry a limit price."""
        return self in (OrderType.LIMIT, OrderType.STOP_LIMIT)


class TimeInForce(Enum):
    GTC = "GTC"  # Good-Til-Cancelled: unfilled remainder rests on the book
    IOC = "IOC"  # Immediate-Or-Cancel: fill what you can now, cancel the rest
    FOK = "FOK"  # Fill-Or-Kill: fill completely now, or reject entirely


class OrderStatus(Enum):
    OPEN = "open"  # resting on the book (or a pending stop), nothing filled
    PARTIALLY_FILLED = "partially_filled"  # resting, some quantity filled
    FILLED = "filled"  # completely filled
    CANCELLED = "cancelled"  # cancelled (explicitly, or IOC/market remainder)
    REJECTED = "rejected"  # never accepted (invalid, FOK shortfall, no liquidity)

    @property
    def is_terminal(self) -> bool:
        """True once the order can never trade again."""
        return self in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
        )


#: Order types that are stop orders before they trigger.
STOP_ORDER_TYPES = (OrderType.STOP_MARKET, OrderType.STOP_LIMIT)


@dataclass
class Order:
    """A single order and its live execution state.

    ``filled`` only ever increases. ``remaining`` is derived, never stored,
    so the two can never disagree.

    Field order is part of the v1 compatibility contract: the first nine
    fields are exactly the v1 fields; every v2 field is appended after
    them with a default.
    """

    order_id: int
    side: Side
    order_type: OrderType
    time_in_force: TimeInForce
    quantity: int
    price_cents: int | None = None  # None for market / stop-market orders
    filled: int = 0
    status: OrderStatus = OrderStatus.OPEN
    sequence: int = 0  # arrival sequence number; defines time priority
    # --- v2 fields (appended; all defaulted) ---
    account_id: Any = None  # str | int | None documented; any hashable works
    stop_price_cents: int | None = None
    display_quantity: int | None = None  # iceberg slice size; None = plain
    post_only: bool = False
    triggered: bool = False
    triggered_stop_price: int | None = None
    original_order_type: OrderType | None = None
    display_remaining: int | None = None  # current visible iceberg slice

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled

    @property
    def is_active(self) -> bool:
        """True while the order is resting on the book or pending as a stop."""
        return self.status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED)

    @property
    def is_terminal(self) -> bool:
        """True once the order can never trade again."""
        return self.status.is_terminal

    @property
    def is_stop(self) -> bool:
        """True if this order was submitted as a stop order.

        After triggering, ``order_type`` becomes MARKET/LIMIT, so this
        also consults ``original_order_type``.
        """
        if self.order_type.is_stop:
            return True
        return self.original_order_type is not None and self.original_order_type.is_stop

    @property
    def is_pending_stop(self) -> bool:
        """True while the order is an untriggered stop order."""
        return self.order_type.is_stop and not self.triggered and self.is_active

    @property
    def is_iceberg(self) -> bool:
        """True if this order carries an iceberg display quantity."""
        return self.display_quantity is not None

    @property
    def visible_quantity(self) -> int:
        """Quantity currently visible to the book / depth snapshots.

        For a resting iceberg this is the current display slice; for any
        other order it is the full remaining quantity.  The engine sets
        ``display_remaining`` when an iceberg first rests and maintains
        it from then on, so a resting iceberg always reports its slice.
        """
        if self.display_remaining is not None:
            return self.display_remaining
        return self.remaining

    @property
    def hidden_quantity(self) -> int:
        """Remaining quantity hidden behind the display slice (icebergs)."""
        if not self.is_iceberg:
            return 0
        return max(0, self.remaining - self.visible_quantity)

    @property
    def effective_stop_price(self) -> int | None:
        """Stop price that fired, or the live stop price before triggering."""
        if self.triggered_stop_price is not None:
            return self.triggered_stop_price
        return self.stop_price_cents

    def stop_triggered_by(self, last_trade_price_cents: int | None) -> bool:
        """Whether a trade at ``last_trade_price_cents`` triggers this stop.

        Stop buys trigger when the last trade price is at or above the
        stop price; stop sells trigger when it is at or below.  With no
        trade yet (``None``) nothing triggers.
        """
        if not self.is_pending_stop or last_trade_price_cents is None:
            return False
        assert self.stop_price_cents is not None
        if self.side is Side.BUY:
            return last_trade_price_cents >= self.stop_price_cents
        return last_trade_price_cents <= self.stop_price_cents

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable snapshot of this order (for str/int accounts)."""
        return {
            "order_id": self.order_id,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "time_in_force": self.time_in_force.value,
            "quantity": self.quantity,
            "price_cents": self.price_cents,
            "filled": self.filled,
            "status": self.status.value,
            "sequence": self.sequence,
            "account_id": self.account_id,
            "stop_price_cents": self.stop_price_cents,
            "display_quantity": self.display_quantity,
            "post_only": self.post_only,
            "triggered": self.triggered,
            "triggered_stop_price": self.triggered_stop_price,
            "original_order_type": (
                self.original_order_type.value
                if self.original_order_type is not None
                else None
            ),
            "display_remaining": self.display_remaining,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Order":
        """Rebuild an order from :meth:`to_dict` output.

        Raises ``ValueError``/``KeyError`` on malformed input; callers
        restoring untrusted state should treat that as a corrupt
        snapshot.
        """
        original = data.get("original_order_type")
        return cls(
            order_id=int(data["order_id"]),
            side=Side(data["side"]),
            order_type=OrderType(data["order_type"]),
            time_in_force=TimeInForce(data["time_in_force"]),
            quantity=int(data["quantity"]),
            price_cents=data.get("price_cents"),
            filled=int(data.get("filled", 0)),
            status=OrderStatus(data.get("status", OrderStatus.OPEN.value)),
            sequence=int(data.get("sequence", 0)),
            account_id=data.get("account_id"),
            stop_price_cents=data.get("stop_price_cents"),
            display_quantity=data.get("display_quantity"),
            post_only=bool(data.get("post_only", False)),
            triggered=bool(data.get("triggered", False)),
            triggered_stop_price=data.get("triggered_stop_price"),
            original_order_type=OrderType(original) if original else None,
            display_remaining=data.get("display_remaining"),
        )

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

    @property
    def value_cents(self) -> int:
        """Notional value of the trade in cents (price x quantity)."""
        return self.price_cents * self.quantity

    @property
    def taker_side(self) -> Side:
        """Side of the taker (aggressor) in this trade."""
        return Side.BUY if self.taker_order_id == self.buy_order_id else Side.SELL

    def involves(self, order_id: int) -> bool:
        """True if ``order_id`` is either side of this trade."""
        return order_id in (self.buy_order_id, self.sell_order_id)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable form of this trade."""
        return {
            "trade_id": self.trade_id,
            "price_cents": self.price_cents,
            "quantity": self.quantity,
            "buy_order_id": self.buy_order_id,
            "sell_order_id": self.sell_order_id,
            "maker_order_id": self.maker_order_id,
            "taker_order_id": self.taker_order_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Trade":
        """Rebuild a trade from :meth:`to_dict` output."""
        return cls(
            trade_id=int(data["trade_id"]),
            price_cents=int(data["price_cents"]),
            quantity=int(data["quantity"]),
            buy_order_id=int(data["buy_order_id"]),
            sell_order_id=int(data["sell_order_id"]),
            maker_order_id=int(data["maker_order_id"]),
            taker_order_id=int(data["taker_order_id"]),
        )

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
    """Aggregated quantity resting at one price level.

    ``quantity`` is the *visible* quantity: iceberg orders contribute
    only their current display slice, never their hidden remainder.
    """

    price_cents: int
    quantity: int  # total visible remaining quantity at this price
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

    @property
    def best_bid(self) -> int | None:
        return self.bids[0].price_cents if self.bids else None

    @property
    def best_ask(self) -> int | None:
        return self.asks[0].price_cents if self.asks else None

    @property
    def spread_cents(self) -> int | None:
        bid, ask = self.best_bid, self.best_ask
        if bid is None or ask is None:
            return None
        return ask - bid

    @property
    def mid_price_cents(self) -> float | None:
        bid, ask = self.best_bid, self.best_ask
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2

    @property
    def total_bid_quantity(self) -> int:
        return sum(level.quantity for level in self.bids)

    @property
    def total_ask_quantity(self) -> int:
        return sum(level.quantity for level in self.asks)

    def to_dict(self) -> dict[str, Any]:
        """JSON-serializable form of this snapshot."""
        return {
            "bids": [
                {
                    "price_cents": level.price_cents,
                    "quantity": level.quantity,
                    "order_count": level.order_count,
                }
                for level in self.bids
            ],
            "asks": [
                {
                    "price_cents": level.price_cents,
                    "quantity": level.quantity,
                    "order_count": level.order_count,
                }
                for level in self.asks
            ],
        }
