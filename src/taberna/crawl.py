"""Budget-limited resumable OLX.kz crawler and live status verifier."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any

from . import olx
from .db import dump, lock, plan_row, read_access

MAX_TASK_RETRIES = 3


def _save_offer(
    db: sqlite3.Connection, plan_id: int, offer: dict[str, Any], now: float
) -> tuple[str, float | None]:
    """Upsert normalized offer, track version history + FTS5, link to plan.

    Returns ``(outcome, old_price)`` where outcome is ``added``/``updated``/``unchanged``.
    """
    oid = offer["id"]
    photos_json = dump(offer["photos"])
    params_json = dump(offer["params"])
    old = db.execute(
        """SELECT title, description, price, previous_price, currency, price_type,
                  city, district, seller_type, status, url, photos, params, version
           FROM offers WHERE id = ?""",
        (oid,),
    ).fetchone()

    old_price: float | None = None
    if old is None:
        version = 1
        db.execute(
            """INSERT INTO offers(
                id, title, description, price, previous_price, currency, price_type,
                city, city_norm, city_id, region, district, category_id,
                seller_id, seller_type, status, promoted,
                created_time, created_ts, last_refresh_time, refreshed_ts,
                url, photos, params, version, first_seen, last_seen
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                oid,
                offer["title"],
                offer["description"],
                offer["price"],
                offer["previous_price"],
                offer["currency"],
                offer["price_type"],
                offer["city"],
                offer["city_norm"],
                offer["city_id"],
                offer["region"],
                offer["district"],
                offer["category_id"],
                offer["seller_id"],
                offer["seller_type"],
                offer["status"],
                int(offer["promoted"]),
                offer["created_time"],
                offer["created_ts"],
                offer["last_refresh_time"],
                offer["refreshed_ts"],
                offer["url"],
                photos_json,
                params_json,
                version,
                now,
                now,
            ),
        )
        db.execute(
            "INSERT INTO history(offer_id, version, seen_at, price, title, status) VALUES (?,?,?,?,?,?)",
            (oid, version, now, offer["price"], offer["title"], offer["status"]),
        )
        db.execute(
            "INSERT OR REPLACE INTO search(rowid, content) VALUES (?, ?)",
            (oid, olx.search_text(offer)),
        )
        outcome = "added"
    else:
        old_price = old["price"]
        changed = (
            old["title"] != offer["title"]
            or old["description"] != offer["description"]
            or old["price"] != offer["price"]
            or old["currency"] != offer["currency"]
            or old["price_type"] != offer["price_type"]
            or old["status"] != offer["status"]
            or old["params"] != params_json
            or old["photos"] != photos_json
            or old["city"] != offer["city"]
            or old["district"] != offer["district"]
            or old["seller_type"] != offer["seller_type"]
            or old["url"] != offer["url"]
        )
        version = int(old["version"]) + (1 if changed else 0)
        if changed:
            db.execute(
                """UPDATE offers SET
                    title=?, description=?, price=?, previous_price=COALESCE(?, previous_price),
                    currency=?, price_type=?, city=?, city_norm=?, city_id=?,
                    region=?, district=?, category_id=?, seller_id=?, seller_type=?,
                    status=?, promoted=?,
                    created_time=COALESCE(?, created_time),
                    created_ts=COALESCE(?, created_ts),
                    last_refresh_time=COALESCE(?, last_refresh_time),
                    refreshed_ts=COALESCE(?, refreshed_ts),
                    url=?, photos=?, params=?, version=?, last_seen=?
                WHERE id=?""",
                (
                    offer["title"],
                    offer["description"],
                    offer["price"],
                    offer["previous_price"],
                    offer["currency"],
                    offer["price_type"],
                    offer["city"],
                    offer["city_norm"],
                    offer["city_id"],
                    offer["region"],
                    offer["district"],
                    offer["category_id"],
                    offer["seller_id"],
                    offer["seller_type"],
                    offer["status"],
                    int(offer["promoted"]),
                    offer["created_time"],
                    offer["created_ts"],
                    offer["last_refresh_time"],
                    offer["refreshed_ts"],
                    offer["url"],
                    photos_json,
                    params_json,
                    version,
                    now,
                    oid,
                ),
            )
            db.execute(
                "INSERT INTO history(offer_id, version, seen_at, price, title, status) VALUES (?,?,?,?,?,?)",
                (oid, version, now, offer["price"], offer["title"], offer["status"]),
            )
            db.execute(
                "INSERT OR REPLACE INTO search(rowid, content) VALUES (?, ?)",
                (oid, olx.search_text(offer)),
            )
            outcome = "updated"
        else:
            db.execute(
                """UPDATE offers SET
                    last_seen = ?,
                    promoted = ?,
                    previous_price = COALESCE(?, previous_price),
                    created_time = COALESCE(?, created_time),
                    created_ts = COALESCE(?, created_ts),
                    last_refresh_time = COALESCE(?, last_refresh_time),
                    refreshed_ts = COALESCE(?, refreshed_ts)
                WHERE id = ?""",
                (
                    now,
                    int(offer["promoted"]),
                    offer["previous_price"],
                    offer["created_time"],
                    offer["created_ts"],
                    offer["last_refresh_time"],
                    offer["refreshed_ts"],
                    oid,
                ),
            )
            outcome = "unchanged"

    inserted = db.execute(
        "INSERT OR IGNORE INTO plan_items(plan_id, offer_id, first_seen, last_seen) VALUES (?,?,?,?)",
        (plan_id, oid, now, now),
    ).rowcount
    if not inserted:
        db.execute(
            "UPDATE plan_items SET last_seen = ? WHERE plan_id = ? AND offer_id = ?",
            (now, plan_id, oid),
        )
    elif outcome == "unchanged":
        outcome = "added"
    return outcome, old_price


def _mark_offer_removed(db: sqlite3.Connection, offer_id: int, now: float) -> bool:
    row = db.execute(
        "SELECT title, price, status, version FROM offers WHERE id = ?", (offer_id,)
    ).fetchone()
    if row is None or row["status"] == "removed":
        return False
    version = int(row["version"]) + 1
    db.execute(
        "UPDATE offers SET status = 'removed', version = ?, last_seen = ? WHERE id = ?",
        (version, now, offer_id),
    )
    db.execute(
        "INSERT INTO history(offer_id, version, seen_at, price, title, status) VALUES (?,?,?,?,?,?)",
        (offer_id, version, now, row["price"], row["title"], "removed"),
    )
    return True


def verify_offers(
    db: sqlite3.Connection,
    plan_id: int,
    offer_ids: list[int],
    *,
    budget: int = 15,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Check live status of specific offers via GET /offers/{id}/ (detects sold/removed)."""
    with lock("collector.lock"):
        plan_row(db, plan_id)
        unique_ids = list(dict.fromkeys(offer_ids))
        batch = unique_ids[:budget]
        remaining_ids = unique_ids[budget:]
        checked = updated = removed = 0
        errors: list[dict[str, Any]] = []
        error: str | None = None

        for idx, oid in enumerate(batch):
            exists = db.execute(
                "SELECT 1 FROM plan_items WHERE plan_id = ? AND offer_id = ?",
                (plan_id, oid),
            ).fetchone()
            if exists is None:
                errors.append(
                    {"offer_id": oid, "error": f"Offer {oid} not in plan {plan_id}"}
                )
                continue
            try:
                status, offer = olx.fetch_offer_detail(db, oid)
                now = time.time()
                checked += 1
                if status == "removed":
                    if _mark_offer_removed(db, oid, now):
                        removed += 1
                elif offer is not None:
                    res, _ = _save_offer(db, plan_id, offer, now)
                    if res == "updated":
                        updated += 1
                db.commit()
            except olx.Limited as exc:
                error = str(exc)
                errors.append({"offer_id": oid, "error": error})
                remaining_ids = [*batch[idx:], *remaining_ids]
                break
            except (OSError, olx.MalformedResponse) as exc:
                errors.append({"offer_id": oid, "error": str(exc)})
                continue

            if progress is not None:
                progress(
                    idx + 1,
                    len(batch),
                    f"verified {idx + 1}/{len(batch)} offers",
                )

        return {
            "plan_id": plan_id,
            "verified": checked,
            "updated": updated,
            "removed": removed,
            "remaining_ids": remaining_ids,
            "errors": errors,
            "error": error,
            "access": read_access(db),
        }


def sync_plan(
    db: sqlite3.Connection,
    plan_id: int,
    budget: int = 15,
    reset: bool = False,
    verify_ids: list[int] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    if verify_ids:
        return verify_offers(db, plan_id, verify_ids, budget=budget, progress=progress)

    with lock("collector.lock"):
        plan = plan_row(db, plan_id)
        state: dict[str, Any] = plan["crawl_state"] or {}
        if reset or not state.get("tasks"):
            scopes = olx.build_scopes(
                plan["queries"],
                plan["categories"],
                plan["other_cities"],
                city_id=plan.get("city_id"),
                region_id=plan.get("region_id"),
                district_id=plan.get("district_id"),
                distance=plan.get("distance"),
            )
            state = {
                "tasks": [{"params": s, "offset": 0} for s in scopes],
                "failed_tasks": [],
                "requests": 0,
                "errors": 0,
                "last_error": None,
            }
        else:
            state.setdefault("failed_tasks", [])

        added = updated = skipped = reqs_this_call = 0
        new_offer_ids: list[int] = []
        price_drops: list[dict[str, Any]] = []
        seen_in_run: set[int] = set()
        error: str | None = None
        tasks: list[dict[str, Any]] = state["tasks"]

        for step in range(budget):
            if not tasks:
                break
            task = tasks.pop(0)
            params = task["params"]
            offset = int(task.get("offset", 0))
            state["requests"] += 1
            reqs_this_call += 1

            try:
                page = olx.fetch_page(db, params, offset)
                pr = olx.parse_page(page, offset)
                now = time.time()
                page_skipped = 0
                page_new_in_run = 0
                for row_idx, raw in enumerate(pr.rows):
                    try:
                        normalized = olx.normalize_listing(
                            raw, promoted_override=(row_idx in pr.promoted_indices)
                        )
                    except olx.MalformedListing:
                        page_skipped += 1
                        continue
                    oid = int(normalized["id"])
                    if oid not in seen_in_run:
                        seen_in_run.add(oid)
                        page_new_in_run += 1
                    res, old_price = _save_offer(db, plan_id, normalized, now)
                    if res == "added":
                        added += 1
                        new_offer_ids.append(oid)
                    elif res == "updated":
                        updated += 1
                        new_price = normalized["price"]
                        if (
                            old_price is not None
                            and new_price is not None
                            and 0 < new_price < old_price
                        ):
                            price_drops.append(
                                {
                                    "id": oid,
                                    "title": normalized["title"][:120],
                                    "old_price": old_price,
                                    "new_price": new_price,
                                }
                            )
                skipped += page_skipped
                if pr.rows and page_skipped == len(pr.rows):
                    raise olx.MalformedResponse("All listings on page were malformed")

                # Proactively split overflowing segments at offset=0. OLX caps
                # total_elements/visible_total_count at 1000 when limit > 0, so
                # total >= MAX_OFFSET is the signal that the segment hit the cap.
                proactive_split = (
                    offset == 0
                    and pr.total >= olx.MAX_OFFSET
                    and bool(olx.split_segment(params))
                )
                if proactive_split:
                    for child in olx.split_segment(params):
                        tasks.append({"params": child, "offset": 0})
                else:
                    should_continue = pr.has_next or (
                        len(pr.rows) >= olx.PAGE_LIMIT
                        and page_new_in_run > 0
                        and (pr.total == 0 or pr.next_offset < pr.total)
                    )
                    if should_continue:
                        if offset < pr.next_offset <= olx.MAX_OFFSET:
                            tasks.append({"params": params, "offset": pr.next_offset})
                        elif pr.next_offset > olx.MAX_OFFSET:
                            for child in olx.split_segment(params):
                                tasks.append({"params": child, "offset": 0})

                state["last_error"] = None
                db.execute(
                    "UPDATE plans SET crawl_state = ?, synced_at = ? WHERE id = ?",
                    (dump(state), now, plan_id),
                )
                db.commit()
            except olx.Limited as exc:
                tasks.insert(0, task)
                error = str(exc)
                state["last_error"] = error
                db.execute(
                    "UPDATE plans SET crawl_state = ? WHERE id = ?",
                    (dump(state), plan_id),
                )
                db.commit()
                break
            except OSError as exc:
                error = str(exc)
                state["errors"] += 1
                state["last_error"] = error
                attempts = int(task.get("attempts", 0)) + 1
                task["attempts"] = attempts
                if attempts < MAX_TASK_RETRIES:
                    tasks.insert(0, task)
                else:
                    state["failed_tasks"].append(
                        {"params": params, "offset": offset, "error": error}
                    )
                db.execute(
                    "UPDATE plans SET crawl_state = ? WHERE id = ?",
                    (dump(state), plan_id),
                )
                db.commit()
                break
            except olx.MalformedResponse as exc:
                error = str(exc)
                state["errors"] += 1
                state["last_error"] = error
                state["failed_tasks"].append(
                    {"params": params, "offset": offset, "error": error}
                )
                db.execute(
                    "UPDATE plans SET crawl_state = ? WHERE id = ?",
                    (dump(state), plan_id),
                )
                db.commit()
                break

            if progress is not None:
                progress(
                    step + 1,
                    budget,
                    f"page {step + 1}/{budget}: {len(tasks)} tasks left",
                )

        total_items = db.execute(
            "SELECT COUNT(*) FROM plan_items WHERE plan_id = ?", (plan_id,)
        ).fetchone()[0]
        return {
            "plan_id": plan_id,
            "done": len(tasks) == 0,
            "remaining_tasks": len(tasks),
            "failed_tasks": len(state.get("failed_tasks", [])),
            "requests": reqs_this_call,
            "total_requests": state["requests"],
            "added": added,
            "updated": updated,
            "skipped": skipped,
            "new_offer_ids": new_offer_ids[:50],
            "price_drops": price_drops[:20],
            "items_in_plan": total_items,
            "error": error,
            "access": read_access(db),
        }
