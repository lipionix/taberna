"""On-demand photo fetching for listing inspection without storing binaries in SQLite."""

import json
import os
import time
from typing import NamedTuple

from . import source
from .db import connect, plan_row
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


class LoadedPhoto(NamedTuple):
    index: int
    mime_type: str
    data: bytes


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
        blocked_row = db.execute(
            "select value from settings where key='blocked'"
        ).fetchone()
        blocked = bool(blocked_row and blocked_row[0])
        version = int(row["version"])
        revision = int(plan["revision"])
        raw_photos = json.loads(row["body"]).get("photos") or []

    photos_total = len(raw_photos)
    if indices is None:
        cap = limit if limit is not None else PHOTO_DEFAULT_LIMIT
        requested = list(range(min(cap, photos_total)))
    else:
        requested = list(dict.fromkeys(indices))
        if limit is not None:
            requested = requested[:limit]
        requested = requested[:PHOTO_MAX_COUNT]

    loaded: list[PhotoLoadedItem] = []
    errors: list[PhotoErrorItem] = []
    images: list[LoadedPhoto] = []
    total_bytes = 0
    live_fetches = 0
    limited_error: str | None = None
    is_fixture = os.getenv("TABERNA_FIXTURE") is not None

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
        if not is_fixture and live_fetches > 0:
            time.sleep(source.PHOTO_REQUEST_INTERVAL_SECONDS)
        effective_max = min(PHOTO_MAX_BYTES, remaining_budget)
        try:
            if not is_fixture:
                live_fetches += 1
            data, mime_type = source.fetch_photo(
                url, max_bytes=effective_max, blocked=blocked, provider=provider
            )
        except source.Limited as exc:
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
