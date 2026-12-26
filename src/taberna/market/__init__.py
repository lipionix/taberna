"""Local, provisional offer analysis and comparable-price calculations.

All evidence comes from the offer. Seller claims are never independently verified.
"""

from .evidence import (
    ALMATY_CITY_ID,
    is_almaty_offer,
    normalize,
    price_mentions,
    requested_facts,
)
from .pricing import PEER_WINDOW_SECONDS, UNAVAILABLE, compare_keys, market_price, quote
from .selection import apply_location, assess, result_order

__all__ = [
    "ALMATY_CITY_ID",
    "PEER_WINDOW_SECONDS",
    "UNAVAILABLE",
    "apply_location",
    "assess",
    "compare_keys",
    "is_almaty_offer",
    "market_price",
    "normalize",
    "price_mentions",
    "quote",
    "requested_facts",
    "result_order",
]
