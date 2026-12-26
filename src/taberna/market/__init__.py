"""Local, provisional offer analysis and comparable-price calculations.

All evidence comes from the offer. Seller claims are never independently verified.
"""

from .evidence import (
    is_home_city_offer,
    normalize,
    price_mentions,
    requested_facts,
)
from .pricing import PEER_WINDOW_SECONDS, UNAVAILABLE, compare_keys, market_price, quote
from .profile import OLX_KZ_PROFILE, MarketProfile, category_id
from .selection import apply_location, assess, result_order

__all__ = [
    "OLX_KZ_PROFILE",
    "PEER_WINDOW_SECONDS",
    "UNAVAILABLE",
    "MarketProfile",
    "apply_location",
    "assess",
    "category_id",
    "compare_keys",
    "is_home_city_offer",
    "market_price",
    "normalize",
    "price_mentions",
    "quote",
    "requested_facts",
    "result_order",
]
