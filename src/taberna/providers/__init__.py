"""Marketplace provider contracts and concrete adapters."""

from .base import (
    MalformedListing,
    MalformedResponse,
    MarketplaceProvider,
    NormalizedListing,
    PageResult,
)
from .olx_kz import OLX_KZ, OlxKzProvider

__all__ = [
    "OLX_KZ",
    "MalformedListing",
    "MalformedResponse",
    "MarketplaceProvider",
    "NormalizedListing",
    "OlxKzProvider",
    "PageResult",
]
