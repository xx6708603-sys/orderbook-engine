"""Input validation helpers shared by the engine and analytics.

The engine never raises for a bad *order*: invalid submissions come
back with ``status == REJECTED`` (v1 contract, preserved in v2).  The
helpers here therefore return booleans or ``None``-able results instead
of raising, except for programmer errors in the analytics layer where
``ValueError`` is the documented behaviour.

Booleans are rejected wherever an integer is required: in Python
``isinstance(True, int)`` is true, and a quantity of ``True`` is a bug
in the caller, not an order for one lot.
"""

from __future__ import annotations

from typing import Any

from .models import Order, OrderType, Side, TimeInForce

#: Self-trade prevention modes accepted by ``OrderBook(stp_mode=...)``.
STP_MODES = ("none", "cancel_taker", "cancel_maker", "cancel_both")


def is_int(value: Any) -> bool:
    """True for genuine integers (booleans excluded)."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_positive_int(value: Any) -> bool:
    """True for integers strictly greater than zero."""
    return is_int(value) and value > 0


def is_valid_account_id(value: Any) -> bool:
    """True if ``value`` can serve as an account id.

    ``None`` (unattributed) is always valid.  Any other value must be
    hashable so accounts can be compared and grouped; ``str`` and
    ``int`` are the documented choices because they survive JSON
    snapshots unchanged.
    """
    if value is None:
        return True
    try:
        hash(value)
    except TypeError:
        return False
    return True


def accounts_match(first: Any, second: Any) -> bool:
    """True if two account ids denote the same attributed account.

    Unattributed orders (``None``) never match anything, including each
    other: two anonymous orders are not a self-trade.
    """
    if first is None or second is None:
        return False
    return bool(first == second)


def validate_stp_mode(mode: Any) -> str:
    """Return ``mode`` if it is a known STP mode, else raise ValueError.

    STP mode is engine configuration, not order input, so a bad value
    is a construction-time programmer error and raises immediately.
    """
    if mode not in STP_MODES:
        raise ValueError(
            f"invalid stp_mode {mode!r}; expected one of {', '.join(STP_MODES)}"
        )
    return str(mode)


def validate_order_fields(order: Order, existing_ids: Any) -> bool:
    """Full field validation for a freshly built order.

    ``existing_ids`` is any container supporting ``in`` (the engine
    passes its order registry).  Returns True when the order may enter
    matching / resting / pending-stop handling.

    Rules, in order:

    * side, order type and time-in-force must be the real enums;
    * quantity must be a positive integer;
    * ``post_only`` must be a bool, and is only meaningful on plain
      LIMIT orders (market and stop orders carrying it are rejected);
    * ``display_quantity`` (iceberg) must be a positive integer no
      larger than the order quantity, and is only allowed on LIMIT and
      STOP_LIMIT orders;
    * LIMIT needs a positive integer price and no stop price;
    * MARKET needs neither price nor stop price;
    * STOP_MARKET needs a positive stop price, no limit price, and GTC;
    * STOP_LIMIT needs both prices positive, and GTC;
    * the account id must be hashable (or None);
    * the order id must not duplicate an existing order.
    """
    if not isinstance(order.side, Side):
        return False
    if not isinstance(order.order_type, OrderType):
        return False
    if not isinstance(order.time_in_force, TimeInForce):
        return False
    if not is_positive_int(order.quantity):
        return False
    if not isinstance(order.post_only, bool):
        return False
    if not is_valid_account_id(order.account_id):
        return False

    if order.display_quantity is not None:
        if not is_positive_int(order.display_quantity):
            return False
        if order.display_quantity > order.quantity:
            return False
        if order.order_type not in (OrderType.LIMIT, OrderType.STOP_LIMIT):
            return False

    if order.post_only and order.order_type is not OrderType.LIMIT:
        return False

    if order.order_type is OrderType.LIMIT:
        if not is_positive_int(order.price_cents):
            return False
        if order.stop_price_cents is not None:
            return False
    elif order.order_type is OrderType.MARKET:
        if order.price_cents is not None:
            return False
        if order.stop_price_cents is not None:
            return False
    elif order.order_type is OrderType.STOP_MARKET:
        if order.price_cents is not None:
            return False
        if not is_positive_int(order.stop_price_cents):
            return False
        if order.time_in_force is not TimeInForce.GTC:
            return False
    elif order.order_type is OrderType.STOP_LIMIT:
        if not is_positive_int(order.price_cents):
            return False
        if not is_positive_int(order.stop_price_cents):
            return False
        if order.time_in_force is not TimeInForce.GTC:
            return False

    if order.order_id in existing_ids:
        return False
    return True


def validate_amend_values(
    *,
    filled: int,
    new_quantity: Any,
    new_price_cents: Any,
    new_stop_price_cents: Any,
    is_stop: bool,
    has_limit_price: bool,
) -> bool:
    """Validate raw amend parameters before any state changes.

    A new total quantity must exceed the already-filled quantity (an
    amend cannot un-fill trades, and amending down to exactly the
    filled amount is refused rather than silently filling the order).
    Price values, when supplied, must be positive integers; a stop
    price may only be amended on stop orders, and a limit price only
    on orders that have one.
    """
    if new_quantity is not None:
        if not is_int(new_quantity):
            return False
        if new_quantity <= filled:
            return False
    if new_price_cents is not None:
        if not has_limit_price:
            return False
        if not is_positive_int(new_price_cents):
            return False
    if new_stop_price_cents is not None:
        if not is_stop:
            return False
        if not is_positive_int(new_stop_price_cents):
            return False
    return True


def require_positive_int(value: Any, name: str) -> int:
    """Analytics-side guard: raise ValueError unless value is a positive int."""
    if not is_positive_int(value):
        raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return int(value)


def require_non_negative_int(value: Any, name: str) -> int:
    """Analytics-side guard: raise ValueError unless value is an int >= 0."""
    if not is_int(value) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, got {value!r}")
    return int(value)
