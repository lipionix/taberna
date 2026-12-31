"""8 clean tools shared by MCP and CLI."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
)

from . import catalog, crawl, olx
from .db import cleanup_orphan_offers, connect, dump, plan_row

Decision = Literal["pending", "match", "check", "exclude"]
SearchDecision = Literal[
    "pending", "match", "check", "exclude", "favorite", "hidden", "all"
]
Unit = Literal["unknown", "piece", "kit", "pair", "body"]
SortOrder = Literal["price_asc", "price_desc", "newest", "oldest", "discovered"]

# Shared parameter type aliases reused by MCP and CLI wrappers.
Budget = Annotated[int, Field(ge=1, le=100)]
VerifyIds = Annotated[list[PositiveInt], Field(min_length=1, max_length=25)] | None
PhotoIndices = Annotated[list[NonNegativeInt], Field(min_length=1, max_length=4)] | None
PhotoLimit = Annotated[int | None, Field(ge=1, le=4)]
PhotoMaxDim = Annotated[int, Field(ge=320, le=1600)]


class ReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offer_id: PositiveInt
    decision: Decision | None = None
    note: str | None = Field(default=None, max_length=2000)
    favorite: bool | None = None
    hidden: bool | None = None
    unit: Unit | None = None
    duplicate_of: PositiveInt | None = None


def plans() -> dict[str, Any]:
    """Local read (0 HTTP). List all saved search plans with item counts and crawl progress."""
    with connect() as db:
        rows = db.execute("SELECT id FROM plans ORDER BY id").fetchall()
        out = []
        for (pid,) in rows:
            p = plan_row(db, int(pid))
            total = db.execute(
                "SELECT COUNT(*) FROM plan_items WHERE plan_id = ? AND hidden = 0",
                (pid,),
            ).fetchone()[0]
            pending = db.execute(
                "SELECT COUNT(*) FROM plan_items WHERE plan_id = ? AND hidden = 0 AND decision = 'pending'",
                (pid,),
            ).fetchone()[0]
            state = p["crawl_state"] or {}
            entry: dict[str, Any] = {
                "id": p["id"],
                "goal": p["goal"],
                "queries": p["queries"],
                "categories": p["categories"],
                "other_cities": p["other_cities"],
                "items": total,
                "pending": pending,
                "remaining_tasks": len(state.get("tasks", [])),
                "failed_tasks": len(state.get("failed_tasks", [])),
                "synced_at": p["synced_at"],
            }
            for geo in ("city_id", "region_id", "district_id", "distance"):
                if p.get(geo) is not None:
                    entry[geo] = p[geo]
            out.append(entry)
        return {"plans": out}


def plan(
    goal: Annotated[str, Field(min_length=1, max_length=300)],
    queries: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]], Field(max_length=30)
    ]
    | None = None,
    categories: Annotated[list[PositiveInt], Field(max_length=20)] | None = None,
    other_cities: bool = False,
    city_id: PositiveInt | None = None,
    region_id: PositiveInt | None = None,
    district_id: PositiveInt | None = None,
    distance: Annotated[int | None, Field(ge=0, le=100)] = None,
    plan_id: PositiveInt | None = None,
    clear_items: bool = False,
) -> dict[str, Any]:
    """Local write. Create or update a search plan. Provide queries and/or categories and optional geo filters."""
    with connect() as db:
        q_list = list(dict.fromkeys(q.strip() for q in (queries or []) if q.strip()))
        c_list = list(dict.fromkeys(categories or []))
        if not q_list and not c_list:
            raise ValueError("Provide at least one query or category ID")
        if not goal.strip():
            raise ValueError("goal is required")

        if plan_id is not None:
            plan_row(db, plan_id)
            db.execute(
                """UPDATE plans SET
                    goal=?, queries=?, categories=?, other_cities=?,
                    city_id=?, region_id=?, district_id=?, distance=?,
                    crawl_state=NULL
                WHERE id=?""",
                (
                    goal.strip(),
                    dump(q_list),
                    dump(c_list),
                    int(other_cities),
                    city_id,
                    region_id,
                    district_id,
                    distance,
                    plan_id,
                ),
            )
            if clear_items:
                db.execute("DELETE FROM plan_items WHERE plan_id = ?", (plan_id,))
                cleanup_orphan_offers(db)
            pid = plan_id
        else:
            cur = db.execute(
                """INSERT INTO plans(
                    goal, queries, categories, other_cities,
                    city_id, region_id, district_id, distance, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    goal.strip(),
                    dump(q_list),
                    dump(c_list),
                    int(other_cities),
                    city_id,
                    region_id,
                    district_id,
                    distance,
                    time.time(),
                ),
            )
            pid = int(cur.lastrowid or 0)

        p = plan_row(db, pid)
        res: dict[str, Any] = {
            "id": p["id"],
            "goal": p["goal"],
            "queries": p["queries"],
            "categories": p["categories"],
            "other_cities": p["other_cities"],
        }
        for geo in ("city_id", "region_id", "district_id", "distance"):
            if p.get(geo) is not None:
                res[geo] = p[geo]
        return res


def delete_plan(plan_id: PositiveInt) -> dict[str, Any]:
    """Destructive local write. Permanently delete a search plan, its reviews, and orphaned offers."""
    with connect() as db:
        plan_row(db, plan_id)
        db.execute("DELETE FROM plan_items WHERE plan_id = ?", (plan_id,))
        db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
        orphans = cleanup_orphan_offers(db)
        return {"deleted": plan_id, "orphans_removed": orphans}


def run_sync(
    plan_id: int,
    budget: int = 15,
    reset: bool = False,
    verify_ids: list[int] | None = None,
    *,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    with connect() as db:
        return crawl.sync_plan(
            db,
            plan_id,
            budget=budget,
            reset=reset,
            verify_ids=verify_ids,
            progress=progress,
        )


def sync(
    plan_id: PositiveInt,
    budget: Budget = 15,
    reset: bool = False,
    verify_ids: VerifyIds = None,
) -> dict[str, Any]:
    """Network HTTP. Fetch next `budget` pages from OLX.kz for a plan, or verify live status of up to `budget` specific `verify_ids` (detects sold/removed)."""
    return run_sync(plan_id, budget=budget, reset=reset, verify_ids=verify_ids)


def search(
    plan_id: PositiveInt,
    query: Annotated[str, Field(max_length=200)] = "",
    queries: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=100)]],
        Field(min_length=1, max_length=20),
    ]
    | None = None,
    decision: SearchDecision | None = None,
    min_price: NonNegativeFloat | None = None,
    max_price: NonNegativeFloat | None = None,
    include_unpriced: bool = False,
    city: Annotated[str | None, Field(max_length=100)] = None,
    category_id: PositiveInt | None = None,
    seller_type: Literal["private", "business"] | None = None,
    exclude_plan_id: PositiveInt | None = None,
    sort: SortOrder = "price_asc",
    limit: Annotated[int, Field(ge=1, le=50)] = 20,
    offset: NonNegativeInt = 0,
) -> dict[str, Any]:
    """Local read (0 HTTP). Filter and paginate listings in SQLite/FTS5 with scoped 90-day peer median."""
    with connect() as db:
        return catalog.search_plan(
            db,
            plan_id,
            query=query,
            queries=queries,
            decision=decision,
            min_price=min_price,
            max_price=max_price,
            include_unpriced=include_unpriced,
            city=city,
            category_id=category_id,
            seller_type=seller_type,
            exclude_plan_id=exclude_plan_id,
            sort=sort,
            limit=limit,
            offset=offset,
        )


def offers(
    plan_id: PositiveInt,
    offer_ids: Annotated[list[PositiveInt], Field(min_length=1, max_length=25)],
    query: Annotated[str, Field(max_length=200)] = "",
    resale_price: Annotated[float | None, Field(gt=0)] = None,
    costs: NonNegativeFloat = 0.0,
    shipping: NonNegativeFloat = 0.0,
    min_profit: NonNegativeFloat = 0.0,
    max_description_chars: Annotated[
        int, Field(ge=100, le=10_000)
    ] = catalog.DEFAULT_MAX_DESC_CHARS,
) -> dict[str, Any]:
    """Local read (0 HTTP). Load descriptions (bounded), params, price history, peer examples (optionally scoped by `query`), and optional resale math for 1..25 listings."""
    with connect() as db:
        return catalog.get_offers(
            db,
            plan_id,
            offer_ids,
            query=query,
            resale_price=resale_price,
            costs=costs,
            shipping=shipping,
            min_profit=min_profit,
            max_description_chars=max_description_chars,
        )


def photos(
    plan_id: PositiveInt,
    offer_id: PositiveInt,
    indices: PhotoIndices = None,
    limit: PhotoLimit = None,
    max_dim: PhotoMaxDim = olx.PHOTO_DEFAULT_MAX_DIM,
) -> dict[str, Any]:
    """Network HTTP. Fetch 1..4 verified OLX CDN photos in memory (returns images in MCP; use --save-dir in CLI to save files)."""
    meta, _images = olx.load_offer_photos(
        plan_id, offer_id, indices=indices, limit=limit, max_dim=max_dim
    )
    return meta


def review(
    plan_id: PositiveInt,
    items: Annotated[list[ReviewItem], Field(min_length=1, max_length=50)],
) -> dict[str, Any]:
    """Local write. Save decisions (match/check/exclude/pending), notes, favorites, hidden, unit, or duplicate_of for 1..50 listings."""
    with connect() as db:
        return catalog.save_reviews(
            db, plan_id, [i.model_dump(exclude_unset=True) for i in items]
        )


TOOLS = [plans, plan, delete_plan, sync, search, offers, photos, review]
