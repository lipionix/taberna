"""OLX.kz HTTP transport (system curl), response normalization, and photo loading."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from .db import connect, normalize, plan_row, read_access, set_access

API_BASE_URL = "https://www.olx.kz/api/v1/offers/"
ALMATY_CITY_ID = 1
PAGE_LIMIT = 50
MAX_OFFSET = 1000
PAGE_OVERLAP = 5

REQUEST_INTERVAL_SECONDS = 3.0
RETRY_MIN_SECONDS = 60
RETRY_DEFAULT_SECONDS = 300
MIN_CURL_VERSION = (7, 83, 0)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ACCEPT_LANGUAGE = "ru-KZ,ru;q=0.9,kk;q=0.8,en;q=0.7"

PHOTO_ALLOWED_HOSTS = frozenset({"apollo.olxcdn.com"})
PHOTO_ALLOWED_SUFFIXES = (".apollo.olxcdn.com",)
PHOTO_ALLOWED_MIME = frozenset({"image/jpeg", "image/png", "image/webp"})
PHOTO_MAX_URL_LENGTH = 2048
PHOTO_MAX_BYTES = 2_000_000
PHOTO_MAX_TOTAL_BYTES = 5_000_000
PHOTO_DEFAULT_LIMIT = 3
PHOTO_MAX_COUNT = 4
PHOTO_DEFAULT_MAX_DIM = 1024
PHOTO_REQUEST_INTERVAL = 0.5

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_CURL_VER_RE = re.compile(r"curl\s+(\d+)\.(\d+)\.(\d+)")

# Non-overlapping inclusive KZT price buckets (OLX :from and :to are inclusive).
_PRICE_BUCKETS = (
    (0, 49_999),
    (50_000, 149_999),
    (150_000, 399_999),
    (400_000, 999_999),
    (1_000_000, 2_999_999),
    (3_000_000, 9_999_999),
    (10_000_000, 2_147_483_647),
)


class Limited(Exception):
    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class MalformedResponse(ValueError):
    """External response does not match expected JSON shape."""


class MalformedListing(MalformedResponse):
    """Single listing in a page is malformed and can be skipped."""


class PageResult(NamedTuple):
    rows: list[Any]
    total: int
    has_next: bool
    next_offset: int
    promoted_indices: frozenset[int]


class LoadedPhoto(NamedTuple):
    index: int
    mime_type: str
    data: bytes


# Small in-memory photo cache (never persisted to SQLite).
_PHOTO_CACHE_TTL = 900.0
_PHOTO_CACHE_MAX_ITEMS = 32
_PHOTO_CACHE_MAX_BYTES = 20 * 1024 * 1024
_photo_cache: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
_photo_cache_lock = Lock()


def clear_photo_cache() -> None:
    with _photo_cache_lock:
        _photo_cache.clear()


def _get_cached_photo(url: str, max_bytes: int) -> tuple[bytes, str] | None:
    with _photo_cache_lock:
        entry = _photo_cache.get(url)
        if entry is None:
            return None
        expires, data, mime = entry
        if expires <= time.monotonic():
            del _photo_cache[url]
            return None
        if len(data) > max_bytes:
            raise ValueError("Photo exceeds remaining response size limit")
        _photo_cache.move_to_end(url)
        return data, mime


def _put_cached_photo(url: str, data: bytes, mime: str) -> None:
    with _photo_cache_lock:
        _photo_cache[url] = (time.monotonic() + _PHOTO_CACHE_TTL, data, mime)
        _photo_cache.move_to_end(url)
        total = sum(len(v[1]) for v in _photo_cache.values())
        while (
            len(_photo_cache) > _PHOTO_CACHE_MAX_ITEMS or total > _PHOTO_CACHE_MAX_BYTES
        ):
            _, (_, evicted, _) = _photo_cache.popitem(last=False)
            total -= len(evicted)


def fixture_path() -> str | None:
    fixture = os.getenv("TABERNA_FIXTURE")
    if fixture is not None and not fixture.strip():
        raise ValueError("Empty TABERNA_FIXTURE")
    return fixture


def user_agent() -> str:
    custom = os.getenv("TABERNA_USER_AGENT")
    if custom and custom.strip():
        return custom.strip()
    return DEFAULT_USER_AGENT


def curl_info() -> dict[str, Any]:
    """Return curl binary path, parsed version, and compatibility with %header{}."""
    path = shutil.which("curl")
    if not path:
        return {"path": None, "version": None, "ok": False}
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        m = _CURL_VER_RE.search(proc.stdout)
        if not m:
            return {"path": path, "version": None, "ok": False}
        ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return {
            "path": path,
            "version": ".".join(str(v) for v in ver),
            "ok": ver >= MIN_CURL_VERSION,
        }
    except (OSError, subprocess.TimeoutExpired):
        return {"path": path, "version": None, "ok": False}


def _parse_retry_after(raw: bytes, now: float | None = None) -> float:
    base = time.time() if now is None else now
    text = raw.decode("ascii", "replace").strip()
    try:
        deadline = base + int(text)
    except (ValueError, OverflowError):
        try:
            deadline = parsedate_to_datetime(text).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            deadline = base + RETRY_DEFAULT_SECONDS
    return max(base + RETRY_MIN_SECONDS, deadline)


def _parse_iso_ts(value: Any) -> tuple[str | None, float | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = value.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return text, dt.timestamp()
    except ValueError:
        return text, None


def _curl(
    url: str,
    *,
    accept: str = "application/json",
    compressed: bool = True,
    max_filesize: int = 8_000_000,
    max_time: int = 12,
    timeout: int = 20,
) -> tuple[int, bytes, int, bytes, bytes]:
    cmd = [
        "curl",
        "-q",
        "--silent",
        "--globoff",
        "--http2",
        "--proto",
        "=https",
        "--max-time",
        str(max_time),
        "--max-filesize",
        str(max_filesize),
        "--user-agent",
        user_agent(),
        "--header",
        f"Accept: {accept}",
        "--header",
        f"Accept-Language: {ACCEPT_LANGUAGE}",
    ]
    if compressed:
        cmd.append("--compressed")
    cmd.extend(
        [
            "--write-out",
            r"\n%{response_code}\n%{content_type}\n%header{retry-after}",
            "--url",
            url,
        ]
    )
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("curl timed out") from exc
    parts = proc.stdout.rsplit(b"\n", 3)
    if len(parts) != 4:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise OSError(f"curl exit {proc.returncode}: {err or 'malformed output'}")
    body, status_bytes, content_type, retry_bytes = parts
    try:
        code = int(status_bytes)
    except ValueError as exc:
        raise OSError(f"curl exit {proc.returncode}: invalid HTTP status") from exc
    return proc.returncode, body, code, content_type, retry_bytes


def build_scopes(
    queries: list[str],
    categories: list[int],
    other_cities: bool,
    *,
    city_id: int | None = None,
    region_id: int | None = None,
    district_id: int | None = None,
    distance: int | None = None,
) -> list[dict[str, Any]]:
    """Build deduplicated OLX API filter scopes with configurable geography."""
    explicit_geo: dict[str, Any] = {}
    if region_id is not None:
        explicit_geo["region_id"] = region_id
    if city_id is not None:
        explicit_geo["city_id"] = city_id
    if district_id is not None:
        explicit_geo["district_id"] = district_id
    if distance is not None and city_id is not None:
        explicit_geo["distance"] = distance

    if explicit_geo:
        geos: list[dict[str, Any]] = (
            [explicit_geo, {}] if other_cities else [explicit_geo]
        )
    elif other_cities:
        # Whole Kazakhstan in a single pass (no duplicate Almaty sweep).
        geos = [{}]
    else:
        geos = [{"city_id": ALMATY_CITY_ID}]

    raw: list[dict[str, Any]] = []
    for i in range(max(len(queries), len(categories), 0)):
        if i < len(queries):
            for geo in geos:
                raw.append({**geo, "query": queries[i]})
        if i < len(categories):
            for geo in geos:
                raw.append({**geo, "category_id": categories[i]})
    seen: set[str] = set()
    scopes: list[dict[str, Any]] = []
    for f in raw:
        key = urlencode(sorted(f.items()))
        if key not in seen:
            seen.add(key)
            scopes.append(f)
    return scopes


def split_segment(filters: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Split an overflowing OLX segment (offset > 1000) into non-overlapping sub-segments."""
    if "owner_type" not in filters:
        return [{**filters, "owner_type": t} for t in ("private", "business")]
    if "photos" not in filters:
        return [{**filters, "photos": t} for t in (0, 1)]
    lo, hi = "filter_float_price:from", "filter_float_price:to"
    if lo not in filters:
        return [{**filters, lo: a, hi: b} for a, b in _PRICE_BUCKETS]
    start, end = int(filters[lo]), int(filters[hi])
    if end < 2_147_483_647 and end - start > 10_000:
        mid = (start + end) // 2
        return [{**filters, lo: start, hi: mid}, {**filters, lo: mid + 1, hi: end}]
    return []


def _enforce_rate_limit(db: sqlite3.Connection) -> None:
    """Check blocked/retry flags and pace requests without holding a write lock across sleep."""
    access = read_access(db)
    if access.get("blocked"):
        raise Limited(
            "Access blocked (HTTP 401/403/451). Check OLX terms, then run `taberna unblock`."
        )
    now = time.time()
    if now < access.get("retry", 0):
        raise Limited(
            f"Rate limited; retry after {int(access['retry'])}",
            retry_after=access["retry"],
        )
    wait = access.get("last", 0) + REQUEST_INTERVAL_SECONDS - now
    if db.in_transaction:
        db.commit()
    if wait > 0:
        time.sleep(wait)
    set_access(db, "last", time.time())
    db.commit()


def _handle_http_response(
    db: sqlite3.Connection,
    rc: int,
    body: bytes,
    code: int,
    content_type: bytes,
    retry_bytes: bytes,
    *,
    allow_not_found: bool = False,
) -> dict[str, Any] | None:
    """Handle OLX JSON API status codes consistently for pages and offer details."""
    if allow_not_found and code in (404, 410):
        return None
    is_json = content_type.split(b";")[0].strip().lower() == b"application/json"
    if code in (401, 403, 451):
        set_access(db, "blocked", 1.0)
        db.commit()
        raise Limited(
            f"Access blocked (HTTP {code}). Check OLX terms, then run `taberna unblock`."
        )
    if 300 <= code < 400 or (code == 200 and not rc and not is_json):
        deadline = time.time() + RETRY_DEFAULT_SECONDS
        set_access(db, "retry", deadline)
        db.commit()
        reason = f"HTTP {code}" if code != 200 else "non-JSON response"
        raise Limited(
            f"Transient block ({reason}; retry after {int(deadline)})",
            retry_after=deadline,
        )
    if code == 429:
        deadline = _parse_retry_after(retry_bytes)
        set_access(db, "retry", deadline)
        db.commit()
        raise Limited(
            f"Rate limited (HTTP 429; retry after {int(deadline)})",
            retry_after=deadline,
        )
    if rc:
        raise OSError(f"curl exit {rc} (HTTP {code})")
    if code != 200:
        raise OSError(f"HTTP {code}")
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MalformedResponse(f"Invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise MalformedResponse("Response root must be a JSON object")
    return parsed


def _lookup_fixture_page(
    data: Mapping[str, Any], filters: Mapping[str, Any], offset: int
) -> Any:
    """Look up a page in a test fixture by canonical filter key, query/category, or '*'."""
    canonical = urlencode(sorted((k, v) for k, v in filters.items()))
    fallback_key = str(filters.get("query", filters.get("category_id", "")))
    bucket = data.get(canonical)
    if bucket is None:
        bucket = data.get(fallback_key)
    if bucket is None:
        bucket = data.get("*", {})
    if isinstance(bucket, str):
        return bucket
    if isinstance(bucket, Mapping):
        return bucket.get(str(offset), {"data": []})
    return {"data": []}


def fetch_page(
    db: sqlite3.Connection, filters: Mapping[str, Any], offset: int
) -> dict[str, Any]:
    params = {
        **filters,
        "limit": PAGE_LIMIT,
        "offset": offset,
        "sort_by": filters.get("sort_by", "created_at:desc"),
    }
    fixture = fixture_path()
    if fixture is not None:
        data = json.loads(Path(fixture).read_text(encoding="utf-8"))
        entry = _lookup_fixture_page(data, filters, offset)
        if isinstance(entry, str):
            raise OSError(entry)
        if isinstance(entry, dict) and "__http_error__" in entry:
            code = int(entry["__http_error__"])
            ct = str(entry.get("content_type", "application/json")).encode("ascii")
            ra = str(entry.get("retry_after", "")).encode("ascii")
            body = str(entry.get("body", "")).encode("utf-8")
            _handle_http_response(db, 0, body, code, ct, ra)
        return entry

    _enforce_rate_limit(db)
    url = API_BASE_URL + "?" + urlencode(params)
    rc, body, code, content_type, retry_bytes = _curl(url)
    parsed = _handle_http_response(db, rc, body, code, content_type, retry_bytes)
    assert parsed is not None
    return parsed


def fetch_offer_detail(
    db: sqlite3.Connection, offer_id: int
) -> tuple[str, dict[str, Any] | None]:
    """Fetch a single offer by ID from OLX.kz to verify live status (200 vs 404/410)."""
    fixture = fixture_path()
    if fixture is not None:
        data = json.loads(Path(fixture).read_text(encoding="utf-8"))
        details = data.get("offer_details", {})
        entry = details.get(str(offer_id))
        if entry is None:
            return "removed", None
        if isinstance(entry, str):
            if entry in ("404", "410", "removed"):
                return "removed", None
            raise OSError(entry)
        if isinstance(entry, dict) and "__http_error__" in entry:
            code = int(entry["__http_error__"])
            ct = str(entry.get("content_type", "application/json")).encode("ascii")
            ra = str(entry.get("retry_after", "")).encode("ascii")
            parsed = _handle_http_response(
                db, 0, b"", code, ct, ra, allow_not_found=True
            )
            if parsed is None:
                return "removed", None
        raw = entry.get("data", entry) if isinstance(entry, dict) else entry
        return "ok", normalize_listing(raw)

    _enforce_rate_limit(db)
    url = f"{API_BASE_URL}{offer_id}/"
    rc, body, code, content_type, retry_bytes = _curl(url)
    parsed = _handle_http_response(
        db, rc, body, code, content_type, retry_bytes, allow_not_found=True
    )
    if parsed is None:
        return "removed", None
    raw = parsed.get("data")
    if not isinstance(raw, dict):
        raise MalformedResponse("Missing data object in offer detail")
    return "ok", normalize_listing(raw)


def parse_page(page: Mapping[str, Any], offset: int) -> PageResult:
    rows = page.get("data")
    if not isinstance(rows, list):
        raise MalformedResponse("Missing data array")
    meta = page.get("metadata") or {}
    if not isinstance(meta, dict):
        raise MalformedResponse("Invalid metadata")
    total = 0
    for field in ("visible_total_count", "total_elements"):
        val = meta.get(field)
        if val is not None:
            if type(val) is not int or val < 0:
                raise MalformedResponse(f"Invalid {field}")
            total = max(total, val)
    source = meta.get("source")
    promoted_raw = source.get("promoted") if isinstance(source, dict) else None
    promoted_indices = frozenset(
        i for i in (promoted_raw or ()) if type(i) is int and i >= 0
    )

    links = page.get("links") or {}
    next_link = (
        (links.get("next") or {}).get("href") if isinstance(links, dict) else None
    )
    if next_link:
        if not isinstance(next_link, str):
            raise MalformedResponse("Invalid next link")
        try:
            next_offset = int(parse_qs(urlsplit(next_link).query)["offset"][0])
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise MalformedResponse("Invalid next link offset") from exc
    else:
        step = min(PAGE_LIMIT, len(rows)) or PAGE_LIMIT
        next_offset = offset + (step - PAGE_OVERLAP if step > PAGE_OVERLAP else step)
    return PageResult(
        rows=rows,
        total=total,
        has_next=bool(next_link),
        next_offset=next_offset,
        promoted_indices=promoted_indices,
    )


def normalize_listing(raw: Any, *, promoted_override: bool = False) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MalformedResponse("Listing must be an object")
    offer_id = raw.get("id")
    if type(offer_id) is not int or not 0 < offer_id < 2**63:
        raise MalformedResponse("Invalid listing ID")
    status = raw.get("status")
    title = raw.get("title")
    if not isinstance(status, str) or not status or not isinstance(title, str):
        raise MalformedListing("Missing status or title")

    description = raw.get("description") or ""
    if not isinstance(description, str):
        raise MalformedListing("Invalid description")

    location = raw.get("location") or {}
    city_obj = location.get("city") or {} if isinstance(location, dict) else {}
    city = city_obj.get("name") or "" if isinstance(city_obj, dict) else ""
    if not isinstance(city, str):
        city = ""
    city_id = city_obj.get("id") if isinstance(city_obj, dict) else None
    if city_id is not None and type(city_id) is not int:
        raise MalformedListing("Invalid city_id")

    region_obj = location.get("region") or {} if isinstance(location, dict) else {}
    region = region_obj.get("name") or "" if isinstance(region_obj, dict) else ""
    if not isinstance(region, str):
        region = ""

    district_obj = location.get("district") or {} if isinstance(location, dict) else {}
    district = district_obj.get("name") or "" if isinstance(district_obj, dict) else ""
    if not isinstance(district, str):
        district = ""

    cat = raw.get("category")
    category_id = (
        cat.get("id") if isinstance(cat, dict) and type(cat.get("id")) is int else None
    )

    user = raw.get("user") or {}
    raw_seller = user.get("id") if isinstance(user, dict) else None
    seller_id = (
        str(raw_seller)
        if isinstance(raw_seller, (int, str)) and not isinstance(raw_seller, bool)
        else None
    )

    business = raw.get("business")
    seller_type = (
        ("business" if business else "private") if isinstance(business, bool) else None
    )

    promo = raw.get("promotion")
    promoted = promoted_override or (
        isinstance(promo, dict)
        and any(
            bool(promo.get(k))
            for k in (
                "highlighted",
                "urgent",
                "top_ad",
                "b2c_ad_page",
                "premium_ad_page",
            )
        )
    )

    created_time, created_ts = _parse_iso_ts(raw.get("created_time"))
    last_refresh_time, refreshed_ts = _parse_iso_ts(raw.get("last_refresh_time"))

    raw_params = raw.get("params") or []
    if not isinstance(raw_params, list):
        raise MalformedListing("Invalid params")
    params: list[dict[str, Any]] = []
    price_val: float | None = None
    previous_price: float | None = None
    currency: str | None = None
    price_type: str | None = None
    for p in raw_params:
        if not isinstance(p, dict) or "key" not in p:
            raise MalformedListing("Malformed param entry")
        if p["key"] == "price":
            pv = p.get("value") or {}
            if isinstance(pv, dict):
                amt = pv.get("value")
                if amt is not None and type(amt) in (int, float) and 0 <= amt < 2**63:
                    price_val = float(amt)
                prev = pv.get("previous_value")
                if prev is not None and type(prev) in (int, float) and 0 < prev < 2**63:
                    previous_price = float(prev)
                if isinstance(pv.get("currency"), str):
                    currency = pv["currency"]
                if isinstance(pv.get("type"), str):
                    price_type = normalize(pv["type"])
        else:
            params.append(
                {"key": p["key"], "name": p.get("name"), "value": p.get("value")}
            )

    raw_photos = raw.get("photos") or []
    if not isinstance(raw_photos, list):
        raise MalformedListing("Invalid photos")
    photos = [
        {k: ph.get(k) for k in ("id", "link", "width", "height")}
        for ph in raw_photos
        if isinstance(ph, dict)
    ]

    return {
        "id": offer_id,
        "title": title,
        "description": description,
        "price": price_val,
        "previous_price": previous_price,
        "currency": currency,
        "price_type": price_type,
        "city": city,
        "city_norm": normalize(city),
        "city_id": city_id,
        "region": region,
        "district": district,
        "category_id": category_id,
        "seller_id": seller_id,
        "seller_type": seller_type,
        "status": status,
        "promoted": promoted,
        "created_time": created_time,
        "created_ts": created_ts,
        "last_refresh_time": last_refresh_time,
        "refreshed_ts": refreshed_ts,
        "url": raw.get("url") if isinstance(raw.get("url"), str) else None,
        "photos": photos,
        "params": params,
    }


def search_text(offer: Mapping[str, Any]) -> str:
    """Build normalized FTS5 content string from title, description, location, and params."""
    parts: list[str] = [normalize(offer.get("title") or "")]
    desc = offer.get("description") or ""
    if desc:
        parts.append(normalize(desc))
    for loc in ("city", "district"):
        val = offer.get(loc) or ""
        if val:
            parts.append(normalize(val))
    for p in offer.get("params") or ():
        val = p.get("value")
        if isinstance(val, dict):
            for k in ("label", "key", "value"):
                if isinstance(val.get(k), (str, int, float)):
                    parts.append(normalize(str(val[k])))
        elif isinstance(val, (str, int, float)):
            parts.append(normalize(str(val)))
    return " ".join(part for part in parts if part)


def detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_photo_url(url: str) -> str:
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
        raise ValueError("Invalid photo URL host")
    if not all(_DNS_LABEL_RE.match(label) for label in host.split(".")):
        raise ValueError("Invalid photo URL hostname")
    if host not in PHOTO_ALLOWED_HOSTS and not any(
        host.endswith(s) for s in PHOTO_ALLOWED_SUFFIXES
    ):
        raise ValueError(f"Disallowed photo host: {host}")
    if (
        not parsed.path.startswith("/")
        or parsed.fragment
        or ".." in unquote(parsed.path).split("/")
    ):
        raise ValueError("Invalid photo URL path")
    return url


def resolve_photo_url(
    photo: Mapping[str, Any], max_dim: int
) -> tuple[str, int | None, int | None]:
    link = photo.get("link")
    if not isinstance(link, str) or not link:
        raise ValueError("Missing photo link")
    orig_w, orig_h = photo.get("width"), photo.get("height")
    valid = type(orig_w) is int and type(orig_h) is int and orig_w > 0 and orig_h > 0
    if "{width}" in link or "{height}" in link:
        if valid:
            if max(orig_w, orig_h) <= max_dim:
                w, h = orig_w, orig_h
            else:
                scale = max_dim / max(orig_w, orig_h)
                w, h = max(1, round(orig_w * scale)), max(1, round(orig_h * scale))
        else:
            w = h = max_dim
        url = link.replace("{width}", str(w)).replace("{height}", str(h))
        return validate_photo_url(url), w, h
    return (
        validate_photo_url(link),
        (orig_w if valid else None),
        (orig_h if valid else None),
    )


def _validate_image(body: bytes, content_type: str, max_bytes: int) -> str:
    if not body:
        raise MalformedResponse("Empty photo response")
    if len(body) > max_bytes:
        raise ValueError(f"Photo exceeds size limit ({len(body)} > {max_bytes})")
    header_mime = content_type.split(";", 1)[0].strip().lower()
    if header_mime == "image/jpg":
        header_mime = "image/jpeg"
    if header_mime and header_mime not in PHOTO_ALLOWED_MIME:
        raise MalformedResponse(f"Unsupported photo content type: {header_mime}")
    detected = detect_image_mime(body)
    if detected is None:
        raise MalformedResponse("Invalid image data")
    return detected


def fetch_photo(
    url: str, *, max_bytes: int = PHOTO_MAX_BYTES, blocked: bool = False
) -> tuple[bytes, str]:
    validate_photo_url(url)
    fixture = fixture_path()
    if fixture is not None:
        data = json.loads(Path(fixture).read_text(encoding="utf-8"))
        photos_map = data.get("photos", {})
        entry = photos_map.get(url, photos_map.get("*"))
        if entry is None:
            raise OSError("Photo not found in fixture")
        if isinstance(entry, str):
            raise OSError(entry)
        raw = base64.b64decode(entry["data"], validate=True)
        return raw, _validate_image(raw, str(entry.get("mime_type") or ""), max_bytes)
    if blocked:
        raise Limited("Access blocked. Check OLX terms, then run `taberna unblock`.")
    rc, body, code, ct, retry_bytes = _curl(
        url,
        accept="image/jpeg, image/png, image/webp",
        compressed=False,
        max_filesize=max_bytes,
    )
    if code == 429:
        deadline = _parse_retry_after(retry_bytes)
        raise Limited(
            f"Photo CDN rate limited (HTTP 429; retry after {int(deadline)})",
            retry_after=deadline,
        )
    if 300 <= code < 400:
        raise OSError(f"Photo redirect blocked (HTTP {code})")
    if rc == 63:
        raise ValueError(f"Photo exceeds size limit ({max_bytes} bytes)")
    if rc != 0 or code != 200:
        raise OSError(f"Photo fetch failed (curl={rc}, HTTP={code})")
    return body, _validate_image(body, ct.decode("ascii", "replace"), max_bytes)


def load_offer_photos(
    plan_id: int,
    offer_id: int,
    *,
    indices: list[int] | None = None,
    limit: int | None = None,
    max_dim: int = PHOTO_DEFAULT_MAX_DIM,
) -> tuple[dict[str, Any], list[LoadedPhoto]]:
    with connect() as db:
        plan_row(db, plan_id)
        row = db.execute(
            "SELECT o.photos FROM plan_items pi JOIN offers o ON o.id = pi.offer_id "
            "WHERE pi.plan_id = ? AND pi.offer_id = ?",
            (plan_id, offer_id),
        ).fetchone()
        if row is None:
            raise ValueError(f"Offer {offer_id} not found in plan {plan_id}")
        access = read_access(db)
        blocked = bool(access.get("blocked"))
        retry_until = access.get("retry", 0.0)
        raw_photos: list[dict[str, Any]] = json.loads(row["photos"])

    photos_total = len(raw_photos)
    if indices is None:
        cap = limit if limit is not None else PHOTO_DEFAULT_LIMIT
        requested = list(range(min(cap, photos_total)))
    else:
        requested = list(dict.fromkeys(indices))
        if limit is not None:
            requested = requested[:limit]
        requested = requested[:PHOTO_MAX_COUNT]

    loaded: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    images: list[LoadedPhoto] = []
    total_bytes = 0
    live_fetches = 0
    is_fixture = fixture_path() is not None
    limited_msg = (
        f"Rate limited; retry after {int(retry_until)}"
        if not is_fixture and not blocked and time.time() < retry_until
        else None
    )

    for idx in requested:
        if not 0 <= idx < photos_total:
            errors.append(
                {
                    "index": idx,
                    "error": f"Index {idx} out of range ({photos_total} photos)",
                }
            )
            continue
        if limited_msg:
            errors.append({"index": idx, "error": limited_msg})
            continue
        remaining = PHOTO_MAX_TOTAL_BYTES - total_bytes
        if remaining <= 0:
            errors.append(
                {"index": idx, "error": "Total photo response size limit exceeded"}
            )
            continue
        try:
            url, w, h = resolve_photo_url(raw_photos[idx], max_dim)
            eff_max = min(PHOTO_MAX_BYTES, remaining)
            use_cache = not is_fixture and not blocked
            cached = _get_cached_photo(url, eff_max) if use_cache else None
            if cached is not None:
                data, mime = cached
            else:
                if not is_fixture and live_fetches:
                    time.sleep(PHOTO_REQUEST_INTERVAL)
                live_fetches += 1
                data, mime = fetch_photo(url, max_bytes=eff_max, blocked=blocked)
                if use_cache:
                    _put_cached_photo(url, data, mime)
        except Limited as exc:
            if exc.retry_after is not None:
                with connect() as db:
                    set_access(db, "retry", exc.retry_after)
            limited_msg = str(exc)
            errors.append({"index": idx, "error": limited_msg})
            continue
        except (ValueError, OSError) as exc:
            errors.append({"index": idx, "error": str(exc)})
            continue

        total_bytes += len(data)
        loaded.append(
            {
                "index": idx,
                "url": url,
                "mime_type": mime,
                "width": w,
                "height": h,
                "bytes": len(data),
            }
        )
        images.append(LoadedPhoto(idx, mime, data))

    meta = {
        "plan_id": plan_id,
        "offer_id": offer_id,
        "photos_total": photos_total,
        "loaded": loaded,
        "errors": errors,
        "total_bytes": total_bytes,
    }
    return meta, images
