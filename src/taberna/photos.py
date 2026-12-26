"""On-demand photo fetching for listing inspection without storing binaries in SQLite."""

import json
import time
from collections import OrderedDict
from threading import Lock
from typing import NamedTuple

from . import source
from .db import connect, plan_row, read_access, set_access
from .providers import OLX_KZ, MarketplaceProvider
from .schemas import (
    PHOTO_DEFAULT_LIMIT,
    PHOTO_DEFAULT_MAX_DIM,
    PHOTO_MAX_BYTES,
    PHOTO_MAX_COUNT,
    PHOTO_MAX_TOTAL_BYTES,
    OfferPhotosOut,
    PhotoErrorItem,
    PhotoLoadedItem,
)

_BUDGET_ERROR = (
    "Total photo response size limit exceeded; request fewer photos or smaller max_dim"
)


_CACHE_TTL = 900
_CACHE_COUNT = 32
_CACHE_BYTES = 20 * 1024 * 1024
_cache: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
_cache_lock = Lock()


def clear_photo_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _cached_photo(url: str, max_bytes: int) -> tuple[bytes, str] | None:
    with _cache_lock:
        entry = _cache.get(url)
        if entry is None:
            return None
        expires, data, mime = entry
        if expires <= time.monotonic():
            del _cache[url]
            return None
        if len(data) > max_bytes:
            raise ValueError(_BUDGET_ERROR)
        _cache.move_to_end(url)
        return data, mime


def _cache_photo(url: str, data: bytes, mime: str) -> None:
    with _cache_lock:
        _cache[url] = (time.monotonic() + _CACHE_TTL, data, mime)
        _cache.move_to_end(url)
        size = sum(len(entry[1]) for entry in _cache.values())
        while len(_cache) > _CACHE_COUNT or size > _CACHE_BYTES:
            _, (_, evicted, _) = _cache.popitem(last=False)
            size -= len(evicted)


class LoadedPhoto(NamedTuple):
    index: int
    mime_type: str
    data: bytes


def _requested_indices(
    photos_total: int, indices: list[int] | None, limit: int | None
) -> list[int]:
    if indices is None:
        cap = limit if limit is not None else PHOTO_DEFAULT_LIMIT
        return list(range(min(cap, photos_total)))
    requested = list(dict.fromkeys(indices))
    if limit is not None:
        requested = requested[:limit]
    return requested[:PHOTO_MAX_COUNT]


def _save_retry_after(deadline: float) -> None:
    with connect() as db:
        set_access(db, "retry", deadline)


def load_offer_photos(
    plan_id: int,
    offer_id: int,
    *,
    indices: list[int] | None = None,
    limit: int | None = None,
    max_dim: int = PHOTO_DEFAULT_MAX_DIM,
    provider: MarketplaceProvider = OLX_KZ,
) -> tuple[OfferPhotosOut, list[LoadedPhoto]]:
    with connect() as db:
        db.execute("begin")
        plan = plan_row(db, plan_id)
        row = db.execute(
            "select version, body from items join offers using(id) where plan=? and id=?",
            (plan_id, offer_id),
        ).fetchone()
        if row is None:
            raise ValueError(f"Not found: offer {offer_id} in plan {plan_id}")
        access = read_access(db)
        blocked = bool(access.get("blocked"))
        retry_until = access.get("retry", 0)
        version = int(row["version"])
        revision = int(plan["revision"])
        raw_photos = json.loads(row["body"]).get("photos") or []

    photos_total = len(raw_photos)
    requested = _requested_indices(photos_total, indices, limit)

    loaded: list[PhotoLoadedItem] = []
    errors: list[PhotoErrorItem] = []
    images: list[LoadedPhoto] = []
    total_bytes = 0
    live_fetches = 0
    is_fixture = source.fixture_path() is not None
    limited_error: str | None = (
        f"Retry after {retry_until}"
        if not is_fixture and not blocked and time.time() < retry_until
        else None
    )

    for idx in requested:
        if idx < 0 or idx >= photos_total:
            errors.append(
                {
                    "index": idx,
                    "id": None,
                    "error": f"Photo index {idx} out of range (listing has {photos_total} photos)",
                }
            )
            continue
        photo = raw_photos[idx]
        photo_id = photo.get("id") if isinstance(photo, dict) else None
        if limited_error is not None:
            errors.append({"index": idx, "id": photo_id, "error": limited_error})
            continue
        remaining_budget = PHOTO_MAX_TOTAL_BYTES - total_bytes
        if remaining_budget <= 0:
            errors.append({"index": idx, "id": photo_id, "error": _BUDGET_ERROR})
            continue
        try:
            url, width, height = provider.resolve_photo_url(photo, max_dim)
        except ValueError as exc:
            errors.append({"index": idx, "id": photo_id, "error": str(exc)})
            continue
        effective_max = min(PHOTO_MAX_BYTES, remaining_budget)
        use_cache = not is_fixture and not blocked
        try:
            cached = _cached_photo(url, effective_max) if use_cache else None
            if cached is not None:
                data, mime_type = cached
            else:
                if not is_fixture:
                    if live_fetches:
                        time.sleep(source.PHOTO_REQUEST_INTERVAL_SECONDS)
                    live_fetches += 1
                data, mime_type = source.fetch_photo(
                    url, max_bytes=effective_max, blocked=blocked, provider=provider
                )
                if use_cache:
                    _cache_photo(url, data, mime_type)
        except source.Limited as exc:
            if exc.retry_after is not None:
                _save_retry_after(exc.retry_after)
            limited_error = str(exc)
            errors.append({"index": idx, "id": photo_id, "error": limited_error})
            continue
        except (ValueError, OSError) as exc:
            msg = str(exc)
            if effective_max < PHOTO_MAX_BYTES and "size limit" in msg:
                msg = _BUDGET_ERROR
            errors.append({"index": idx, "id": photo_id, "error": msg})
            continue

        total_bytes += len(data)
        loaded.append(
            {
                "index": idx,
                "id": photo_id,
                "url": url,
                "mime_type": mime_type,
                "width": width,
                "height": height,
                "bytes": len(data),
            }
        )
        images.append(LoadedPhoto(idx, mime_type, data))

    meta: OfferPhotosOut = {
        "plan_id": plan_id,
        "offer_id": offer_id,
        "version": version,
        "revision": revision,
        "photos_total": photos_total,
        "requested_indices": requested,
        "loaded": loaded,
        "errors": errors,
        "loaded_count": len(loaded),
        "error_count": len(errors),
        "total_bytes": total_bytes,
    }
    return meta, images
