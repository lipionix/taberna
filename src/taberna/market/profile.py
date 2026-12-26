"""Market-specific constants decoupled from domain logic and stored offers."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MarketProfile:
    home_city_ids: frozenset[int]
    home_city_names: frozenset[str]
    currency_codes: frozenset[str]
    fixed_price_types: frozenset[str]
    negotiable_price_types: frozenset[str]
    exchange_price_types: frozenset[str]
    stop_words: frozenset[str]
    home_city_label: str
    all_regions_label: str

    def is_negotiable(self, price_type: str | None) -> bool:
        return (
            price_type is not None
            and price_type.casefold() in self.negotiable_price_types
        )

    def is_exchange(self, price_type: str | None) -> bool:
        return (
            price_type is not None
            and price_type.casefold() in self.exchange_price_types
        )

    def is_currency(self, currency: object) -> bool:
        if not isinstance(currency, str):
            return False
        return currency.upper() in {c.upper() for c in self.currency_codes}


OLX_KZ_PROFILE = MarketProfile(
    home_city_ids=frozenset({1}),
    home_city_names=frozenset(
        {"алматы", "алма ата", "almaty", "alma ata", "almaty city", "алматы қаласы"}
    ),
    currency_codes=frozenset({"KZT", "₸"}),
    fixed_price_types=frozenset({"fixed", "price"}),
    negotiable_price_types=frozenset({"arranged"}),
    exchange_price_types=frozenset({"exchange"}),
    stop_words=frozenset({"алматы"}),
    home_city_label="Almaty",
    all_regions_label="Almaty + KZ",
)


def category_id(offer: Mapping[str, Any]) -> int | None:
    cat = offer.get("category")
    return cat.get("id") if isinstance(cat, dict) else None
