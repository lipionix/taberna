"""Validation and persistence for versioned host reviews."""

import json
import sqlite3
import time
from typing import Any

from .db import dump, one, plan_row
from .schemas import ReviewBatchItem, ReviewBatchOut, ReviewOut


def _has_quote(val: object) -> bool:
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, dict):
        return bool(str(val.get("quote") or "").strip())
    if isinstance(val, list):
        return any(_has_quote(item) for item in val)
    return False


def _validate_review(item: ReviewBatchItem) -> None:
    if not item.evidence or not any(_has_quote(v) for v in item.evidence.values()):
        raise ValueError("Provide evidence with at least one non-empty quote")
    if not item.unit.strip():
        raise ValueError("Unit must not be empty")
    if not item.reason.strip():
        raise ValueError("Reason must not be empty")
    if item.conflict and item.decision != "check":
        raise ValueError(
            "Conflicts require decision='check' (set decision='check' and provide a seller question)"
        )
    if item.decision == "check" and not item.question.strip():
        raise ValueError("Missing seller question (required when decision='check')")
    if item.facts.get("price_unit") not in (None, "unknown", item.unit):
        raise ValueError(
            f"Unit conflicts with price_unit ('{item.unit}' vs '{item.facts.get('price_unit')}'); align unit and facts.price_unit"
        )


def save_review(
    db: sqlite3.Connection, plan_id: int, item: ReviewBatchItem
) -> ReviewOut:
    _validate_review(item)
    result: ReviewOut = {
        "decision": item.decision,
        "reason": item.reason,
        "facts": item.facts,
        "evidence": item.evidence,
        "unit": item.unit,
        "question": item.question,
        "conflict": item.conflict,
        "photo_checked": item.photo_checked,
        "duplicate_of": item.duplicate_of,
    }
    row = one(
        db,
        "select version,body,scope from items join offers using(id) where plan=? and id=?",
        plan_id,
        item.offer_id,
    )
    actual_version = row["version"]
    actual_revision = plan_row(db, plan_id)["revision"]
    if (actual_version, actual_revision) != (item.version, item.revision):
        raise ValueError(
            f"Version conflict. Expected version={actual_version}, revision={actual_revision}; "
            "reopen offer and reassess."
        )
    if row["scope"] != item.revision:
        raise ValueError("Outside current search")
    if item.photo_checked and not json.loads(row["body"])["photos"]:
        raise ValueError("No photos")
    if item.duplicate_of:
        if item.duplicate_of == item.offer_id:
            raise ValueError("Self duplicate")
        one(
            db,
            "select id from items where plan=? and id=? and scope=?",
            plan_id,
            item.duplicate_of,
            item.revision,
        )
        if db.execute(
            """select 1 from reviews r join offers o using(id,version)
            where r.plan=? and r.revision=? and (
                (r.id=? and json_extract(r.result,'$.duplicate_of') is not null)
                or json_extract(r.result,'$.duplicate_of')=?
            ) limit 1""",
            (plan_id, item.revision, item.duplicate_of, item.offer_id),
        ).fetchone():
            raise ValueError("Link duplicates directly to one original")
    db.execute(
        "insert or replace into reviews values(?,?,?,?,?,?)",
        (
            plan_id,
            item.offer_id,
            item.revision,
            item.version,
            time.time(),
            dump(result),
        ),
    )
    return result


def save_review_batch(
    db: sqlite3.Connection, plan_id: int, items: list[ReviewBatchItem]
) -> ReviewBatchOut:
    saved: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        sp = f"rb_{idx}"
        db.execute(f"savepoint {sp}")
        try:
            save_review(db, plan_id, item)
            db.execute(f"release savepoint {sp}")
            saved.append({"offer_id": item.offer_id, "decision": item.decision})
        except ValueError as exc:
            db.execute(f"rollback to savepoint {sp}")
            db.execute(f"release savepoint {sp}")
            errors.append({"offer_id": item.offer_id, "error": str(exc)})
    return {
        "saved": saved,
        "errors": errors,
        "saved_count": len(saved),
        "error_count": len(errors),
    }
