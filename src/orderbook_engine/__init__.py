"""orderbook-engine: a zero-dependency limit order book matching engine.

Quick start::

    from orderbook_engine import OrderBook

    book = OrderBook()
    book.limit_sell(quantity=10, price_cents=10000)
    order = book.limit_buy(quantity=4, price_cents=10000)
    print(order.status, book.trades)
"""

from .book import OrderBook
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

__version__ = "1.0.0"

__all__ = [
    "BookSnapshot",
    "DepthLevel",
    "Order",
    "OrderBook",
    "OrderStatus",
    "OrderType",
    "Side",
    "TimeInForce",
    "Trade",
    "__version__",
]
