"""Provider protocol and shared normalized structures for marketplace adapters."""

from collections.abc import Iterator, Mapping
from typing import Any, NamedTuple, Protocol


class MalformedResponse(ValueError):
    """Raised when an external marketplace response does not match the expected shape."""


class MalformedListing(MalformedResponse):
    """Isolated listing content error, raised before any writes."""


class NormalizedListing(NamedTuple):
    offer: dict[str, Any]
    refresh_time: str | None
    push_time: str | None


class PageResult(NamedTuple):
    raw_rows: list[Any]
    total: int
    has_next: bool
    step: int
    next_offset: int


class MarketplaceProvider(Protocol):
    name: str
    display_name: str
    max_offset: int
    price_range_gap_reason: str | None

    def scopes(self, config: Mapping[str, Any]) -> Iterator[dict[str, Any]]: ...

    def split_segment(
        self, filters: Mapping[str, Any], *, allow_bisect: bool = True
    ) -> tuple[list[dict[str, Any]], str | None]: ...

    def segment_key(self, filters: Mapping[str, Any]) -> str: ...

    def parse_segment_key(self, key: str) -> dict[str, Any] | None: ...

    def build_search_params(
        self, filters: Mapping[str, Any], offset: int
    ) -> dict[str, Any]: ...

    def build_url(
        self, params: Mapping[str, Any], detail: int | None = None
    ) -> str: ...

    def fixture_key(self, params: Mapping[str, Any]) -> str: ...

    def parse_page(self, page: dict[str, Any], offset: int) -> PageResult: ...

    def extract_detail(
        self, page: dict[str, Any], expected_id: int
    ) -> dict[str, Any] | None: ...

    def raw_listing_id(self, raw: Any) -> Any: ...

    def normalize_listing(self, raw: dict[str, Any]) -> NormalizedListing: ...

    def validate_photo_url(self, url: str) -> str: ...

    def resolve_photo_url(
        self, photo: Mapping[str, Any], max_dim: int
    ) -> tuple[str, int | None, int | None]: ...
