"""OLX.kz marketplace provider adapter (pure logic, no I/O or SQLite)."""

import re
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .base import (
    MalformedListing,
    MalformedResponse,
    NormalizedListing,
    PageResult,
)

API_BASE_URL = "https://www.olx.kz/api/v1/offers/"
PAGE_LIMIT = 50
MAX_OFFSET = 1000
PAGE_OVERLAP = 5
PRICE_RANGE_GAP = "exchange or missing prices outside ranges"

PHOTO_ALLOWED_HOSTS = frozenset({"apollo.olxcdn.com"})
PHOTO_ALLOWED_HOST_SUFFIXES = (".apollo.olxcdn.com",)
PHOTO_MAX_URL_LENGTH = 2048
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

_INT_FILTER_KEYS = {
    "city_id",
    "category_id",
    "photos",
    "filter_float_price:from",
    "filter_float_price:to",
}

_PRICE_BUCKETS = (
    (0, 50000),
    (50000, 150000),
    (150000, 400000),
    (400000, 1000000),
    (1_000_000, 3_000_000),
    (3_000_000, 10_000_000),
    (10_000_000, 2_147_483_647),
)


def _iter_scopes(config: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    cities = [1, None] if config["other_cities"] else [1]
    ranked = config.get("ranked", [])
    for i in range(max(len(config["queries"]), len(config["categories"]), len(ranked))):
        if i < len(config["queries"]):
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, query=config["queries"][i])
        if i < len(ranked):
            filters = {k: v for k, v in ranked[i].items() if v is not None}
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, **filters, sort_by="relevance:desc")
        if i < len(config["categories"]):
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, category_id=config["categories"][i])


def _price_fields(raw: dict[str, Any]) -> dict[str, Any]:
    try:
        params = sorted(raw.get("params") or [], key=lambda x: x["key"])
        prices = [a["value"] for a in params if a["key"] == "price"]
    except (KeyError, TypeError) as exc:
        raise MalformedListing("Invalid params") from exc
    if len(prices) > 1:
        raise MalformedListing("Multiple price fields")
    price = prices[0] if prices and prices[0] is not None else {}
    if not isinstance(price, dict) or any(
        price.get(k) is not None and not isinstance(price[k], str)
        for k in ("currency", "type")
    ):
        raise MalformedListing("Invalid price fields")
    amount = price.get("value")
    if amount is not None and (
        type(amount) not in (float, int) or not 0 <= amount < 2**63
    ):
        raise MalformedListing("Invalid price")
    return dict(
        params=params,
        price=amount,
        currency=price.get("currency"),
        price_type=price.get("type"),
    )


class OlxKzProvider:
    name: str = "olx_kz"
    display_name: str = "OLX"
    max_offset: int = MAX_OFFSET
    price_range_gap_reason: str | None = PRICE_RANGE_GAP

    def scopes(self, config: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        seen: set[str] = set()
        for filters in _iter_scopes(config):
            key = urlencode(filters)
            if key not in seen:
                seen.add(key)
                yield filters

    def split_segment(
        self, filters: Mapping[str, Any], *, allow_bisect: bool = True
    ) -> tuple[list[dict[str, Any]], str | None]:
        if "owner_type" not in filters:
            return [dict(filters, owner_type=t) for t in ("private", "business")], None
        if "photos" not in filters:
            return [dict(filters, photos=t) for t in (0, 1)], None
        lo, hi = "filter_float_price:from", "filter_float_price:to"
        if lo not in filters:
            children = [{**filters, lo: a, hi: b} for a, b in _PRICE_BUCKETS]
            return children, self.price_range_gap_reason
        start, end = filters[lo], filters[hi]
        if allow_bisect and end < 2_147_483_647 and end - start > 10000:
            mid = (start + end) // 2
            return (
                [{**filters, lo: start, hi: mid}, {**filters, lo: mid, hi: end}],
                None,
            )
        return [], None

    def segment_key(self, filters: Mapping[str, Any]) -> str:
        return urlencode(filters)

    def parse_segment_key(self, key: str) -> dict[str, Any] | None:
        parsed = parse_qs(key, keep_blank_values=False)
        if not parsed:
            return None
        filters: dict[str, Any] = {}
        for k, vals in parsed.items():
            v = vals[0]
            filters[k] = int(v) if k in _INT_FILTER_KEYS and v.isdecimal() else v
        return filters

    def build_search_params(
        self, filters: Mapping[str, Any], offset: int
    ) -> dict[str, Any]:
        return dict(
            filters,
            limit=PAGE_LIMIT,
            offset=offset,
            sort_by=filters.get("sort_by", "created_at:desc"),
        )

    def build_url(self, params: Mapping[str, Any], detail: int | None = None) -> str:
        return API_BASE_URL + (f"{detail}/" if detail else "?" + urlencode(params))

    def fixture_key(self, params: Mapping[str, Any]) -> str:
        return str(params.get("query", str(params.get("category_id", ""))))

    def parse_page(self, page: dict[str, Any], offset: int) -> PageResult:
        rows = page.get("data")
        if not isinstance(rows, list):
            raise MalformedResponse("Malformed results")
        meta = page.get("metadata") or {}
        if not isinstance(meta, dict):
            raise MalformedResponse("Invalid metadata")
        total = 0
        for field in ("visible_total_count", "total_elements"):
            reported = meta.get(field)
            if reported is None:
                continue
            if type(reported) is not int or reported < 0:
                raise MalformedResponse("Invalid count")
            total = max(total, reported)
        links = page.get("links") or {}
        if not isinstance(links, dict) or not isinstance(links.get("next") or {}, dict):
            raise MalformedResponse("Invalid links")
        link = (links.get("next") or {}).get("href")
        source = meta.get("source") or {}
        if not isinstance(source, dict):
            raise MalformedResponse("Invalid source")
        organic = source.get("organic")
        if organic is not None and not isinstance(organic, list):
            raise MalformedResponse("Invalid organic positions")
        step = min(PAGE_LIMIT, len(organic) if organic else len(rows)) or PAGE_LIMIT
        if link:
            if not isinstance(link, str):
                raise MalformedResponse("Invalid next link")
            try:
                next_offset = int(parse_qs(urlsplit(link).query)["offset"][0])
            except (KeyError, IndexError, ValueError, TypeError) as exc:
                raise MalformedResponse("Invalid next link") from exc
        else:
            # Small tails need to advance past the last result even without totals.
            next_offset = offset + (
                step - PAGE_OVERLAP if step > PAGE_OVERLAP else step
            )
        return PageResult(rows, total, bool(link), step, next_offset)

    def extract_detail(
        self, page: dict[str, Any], expected_id: int
    ) -> dict[str, Any] | None:
        raw = page["data"]
        if raw is None:
            return None
        if not isinstance(raw, dict) or raw.get("id") != expected_id:
            raise MalformedResponse("Unexpected offer ID")
        return raw

    def raw_listing_id(self, raw: Any) -> Any:
        return raw.get("id") if isinstance(raw, dict) else None

    def normalize_listing(self, raw: dict[str, Any]) -> NormalizedListing:
        if not isinstance(raw, dict):
            raise MalformedResponse("Listing must be an object")
        try:
            i = raw["id"]
        except KeyError as exc:
            raise MalformedResponse("Missing listing ID") from exc
        if type(i) is not int or not 0 < i < 2**63:
            raise MalformedResponse("Invalid ID")
        if not raw.get("status") or not isinstance(raw.get("title"), str):
            raise MalformedListing("Missing listing fields")
        fields = "id title description url status category created_time offer_type"
        obj: dict[str, Any] = {k: raw.get(k) for k in fields.split()}
        obj.update(
            title=raw.get("title") or "", description=raw.get("description") or ""
        )
        location = raw.get("location") or {}
        if not isinstance(location, dict) or not isinstance(
            location.get("city") or {}, dict
        ):
            raise MalformedResponse("Invalid city")
        city = location.get("city") or {}
        user = raw.get("user") or {}
        photos = raw.get("photos") or []
        if (
            not isinstance(user, dict)
            or not isinstance(photos, list)
            or not all(isinstance(x, dict) for x in photos)
        ):
            raise MalformedListing("Invalid seller or photos")
        obj.update(
            city=city.get("name") or "",
            city_id=city.get("id"),
            location={
                k: v for k, v in location.items() if k in ["region", "city", "district"]
            },
            seller_id=user.get("id"),
            photos=[
                {k: x.get(k) for k in ("id", "link", "width", "height")} for x in photos
            ],
        )
        for key in ("title", "description", "city", "url", "status", "created_time"):
            if obj[key] is not None and not isinstance(obj[key], str):
                raise MalformedListing("Invalid listing field")
        if obj["seller_id"] is not None and type(obj["seller_id"]) not in (int, str):
            raise MalformedListing("Invalid seller")
        business = raw.get("business")
        if business is not None and type(business) is not bool:
            raise MalformedListing("Invalid business flag")
        obj["seller_type"] = (
            ("business" if business else "private")
            if isinstance(business, bool)
            else None
        )
        for key in ("last_refresh_time", "pushup_time"):
            if raw.get(key) is not None and not isinstance(raw[key], str):
                raise MalformedResponse("Invalid listing timestamp")
        if obj["city_id"] is not None and type(obj["city_id"]) is not int:
            raise MalformedResponse("Invalid city")
        obj.update(_price_fields(raw))
        return NormalizedListing(
            offer=obj,
            refresh_time=raw.get("last_refresh_time"),
            push_time=raw.get("pushup_time"),
        )

    def validate_photo_url(self, url: str) -> str:
        if not isinstance(url, str) or not (1 <= len(url) <= PHOTO_MAX_URL_LENGTH):
            raise ValueError("Invalid photo URL length")
        if (
            any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in url)
            or "{" in url
            or "}" in url
        ):
            raise ValueError("Invalid characters in photo URL")
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            raise ValueError("Photo URL must use https")
        host = parsed.hostname
        if host is None or parsed.netloc.lower() not in (host, f"{host}:443"):
            raise ValueError("Invalid photo URL host or authority")
        if not all(_DNS_LABEL_RE.match(label) for label in host.split(".")):
            raise ValueError("Invalid photo URL hostname")
        if host not in PHOTO_ALLOWED_HOSTS and not any(
            host.endswith(suffix) for suffix in PHOTO_ALLOWED_HOST_SUFFIXES
        ):
            raise ValueError(f"Disallowed photo host: {host}")
        if not parsed.path.startswith("/"):
            raise ValueError("Invalid photo URL path")
        if parsed.fragment:
            raise ValueError("Photo URL fragment is not allowed")
        if ".." in unquote(parsed.path).split("/"):
            raise ValueError("Path traversal in photo URL is not allowed")
        return url

    def resolve_photo_url(
        self, photo: Mapping[str, Any], max_dim: int
    ) -> tuple[str, int | None, int | None]:
        link = photo.get("link") if isinstance(photo, Mapping) else None
        if not isinstance(link, str) or not link:
            raise ValueError("Missing photo link")
        orig_w = photo.get("width")
        orig_h = photo.get("height")
        valid_dims = (
            type(orig_w) is int and type(orig_h) is int and orig_w > 0 and orig_h > 0
        )
        if "{width}" in link or "{height}" in link:
            if valid_dims:
                if max(orig_w, orig_h) <= max_dim:
                    w, h = orig_w, orig_h
                else:
                    scale = max_dim / max(orig_w, orig_h)
                    w = max(1, round(orig_w * scale))
                    h = max(1, round(orig_h * scale))
            else:
                w = h = max_dim
            url = link.replace("{width}", str(w)).replace("{height}", str(h))
            out_w, out_h = w, h
        else:
            url = link
            out_w, out_h = (orig_w, orig_h) if valid_dims else (None, None)
        return self.validate_photo_url(url), out_w, out_h


OLX_KZ = OlxKzProvider()
