"""Local, provisional offer analysis and comparable-price calculations.

All evidence comes from the offer. Seller claims are never independently verified.
"""

from .evidence import is_almaty_offer, price_mentions, requested_facts
from .pricing import UNAVAILABLE, market_price, quote
from .selection import apply_location, assess, result_order

__all__ = [
    "UNAVAILABLE",
    "apply_location",
    "assess",
    "is_almaty_offer",
    "market_price",
    "price_mentions",
    "quote",
    "requested_facts",
    "result_order",
]
