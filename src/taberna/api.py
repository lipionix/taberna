"""Shared actions for CLI and MCP."""

import json
import time
from collections.abc import Callable
from typing import Annotated, Literal, cast

from pydantic import Field, NonNegativeFloat, PositiveInt

from . import catalog, crawl, photos
from .db import connect, dump, emit, one, plan_row
from .market import OLX_KZ_PROFILE
from .reviews import save_review, save_review_batch
from .schemas import (
    PHOTO_DEFAULT_MAX_DIM,
    SEEN_IDS_LIMIT,
    Config,
    EventsOut,
    ExtractRule,
    MarkOut,
    OfferOut,
    OfferPhotosOut,
    OffersOut,
    PhotoIndices,
    PhotoLimit,
    PhotoMaxDim,
    PlanId,
    PlanOut,
    PlansOut,
    ResaleScenario,
    ResultsOut,
    ReviewBatchItem,
    ReviewBatchOut,
    ReviewConflict,
    ReviewDecision,
    ReviewDuplicateOf,
    ReviewEvidence,
    ReviewFacts,
    ReviewOut,
    ReviewPhotoChecked,
    ReviewQuestion,
    ReviewReason,
    ReviewRevision,
    ReviewUnit,
    ReviewVersion,
    Rules,
    SeenId,
    StatusOut,
    SyncBudget,
    SyncMode,
    TargetOfferId,
    TargetPlanId,
)
from .types import PlanRow

__all__ = [
    "TOOLS",
    "Config",
    "ExtractRule",
    "ResaleScenario",
    "ReviewBatchItem",
    "Rules",
    "StatusOut",
    "events",
    "mark",
    "offer",
    "offer_photos",
    "offers",
    "plan",
    "plans",
    "results",
    "review",
    "review_batch",
    "status",
    "sync",
    "watch",
]


# Fields whose change invalidates the current plan revision's scope.
SCOPE_FIELDS = ("goal", "mode", "other_cities", "categories", "queries", "ranked")


def plan(
    config: Annotated[
        Config,
        Field(
            description="Full search configuration including scope and optional rules."
        ),
    ],
    replace: Annotated[
        PositiveInt | None,
        Field(
            description="Existing plan ID to replace completely; increments revision and resets baseline."
        ),
    ] = None,
) -> PlanOut:
    """Local write. Create/replace plan; req: config (opt replace). Returns {id, revision, state} (pass id as plan_id). Supply queries, ranked or categories. Almaty default. Intervals in seconds, expenses KZT, bargain percent."""
    if config.mode == "resale" and config.other_cities:
        raise ValueError(f"Resale only in {OLX_KZ_PROFILE.home_city_label}")
    values = config.model_dump()
    cfg = dump(values)
    with connect() as db:
        if replace:
            db.execute("begin immediate")
            old = plan_row(db, replace)
            if old["state"] == "deleted":
                raise ValueError("Unknown plan")
            same_scope = all(
                old["config"].get(k, []) == values[k] for k in SCOPE_FIELDS
            )
            if same_scope:
                db.execute(
                    "update items set scope=scope+1 where plan=? and scope=?",
                    (replace, old["revision"]),
                )
                db.execute(
                    "update runs set revision=revision+1 where plan=? and revision=?",
                    (replace, old["revision"]),
                )
                db.execute(
                    "update plans set config=?,revision=revision+1 where id=?",
                    (cfg, replace),
                )
            else:
                db.execute(
                    """update plans set config=?,revision=revision+1,baseline=1,full=null,checked=null
                     where id=?""",
                    (cfg, replace),
                )
            p = replace
        else:
            p = db.execute("insert into plans(config) values(?)", (cfg,)).lastrowid
            if p is None:
                raise ValueError("Failed to create plan")
        return cast("PlanOut", plan_row(db, p))


def watch(
    plan_id: TargetPlanId,
    action: Annotated[
        Literal["start", "pause", "resume", "delete"],
        Field(
            description="State transition: start (once->active), pause (active->paused), resume (paused->active), delete (archive)."
        ),
    ],
) -> PlanOut:
    """Local write. Toggle monitoring; req: plan_id, action (start/pause/resume/delete). Returns {id, state, revision}. History survives deletion."""
    with connect() as db:
        db.execute("begin immediate")
        row = plan_row(db, plan_id)
        expected = {"start": "once", "pause": "active", "resume": "paused"}
        if (
            row["state"] == "deleted"
            or expected.get(action, row["state"]) != row["state"]
        ):
            allowed = [k for k, v in expected.items() if v == row["state"]] + (
                ["delete"] if row["state"] != "deleted" else []
            )
            hint = (
                f"; allowed for state '{row['state']}': {', '.join(allowed)}"
                if allowed
                else ""
            )
            raise ValueError(f"Invalid transition '{action}'{hint}")
        state = dict(start="active", pause="paused", resume="active", delete="deleted")[
            action
        ]
        if action == "resume":
            emit(
                db,
                plan_id,
                "gap",
                {"from": row["paused"], "until": time.time(), "cause": "paused"},
            )
        if state == "active":
            # Start from the front even when the last session stopped mid-page.
            crawl.new_run(db, row, "full")
        db.execute(
            """update plans set state=?,paused=?,
            baseline=case when ?='start' then 1 else baseline end,
            full=case when ?='start' then null else full end,
            checked=case when ?='start' then null else checked end
            where id=?""",
            (
                state,
                time.time() if state == "paused" else None,
                action,
                action,
                action,
                plan_id,
            ),
        )
        return cast("PlanOut", plan_row(db, plan_id))


def plans() -> PlansOut:
    """Local read (0 HTTP), no args. List all saved plans (once, active, paused, deleted). Returns {plans} with scope, pending, favorites, latest gaps, unfinished full run and checked_age_seconds."""
    with connect() as db:
        db.execute("begin")
        return {
            "plans": [
                crawl.plan_summary(db, plan_row(db, x[0]))
                for x in db.execute("select id from plans")
            ]
        }


def read_plan(plan_id: int) -> PlanRow:
    """Internal helper for MCP resource templates."""
    with connect() as db:
        return plan_row(db, plan_id)


def run_sync(
    plan_id: int,
    budget: int = 8,
    mode: str = "resume",
    *,
    progress: Callable[[int, int, str], None] | None = None,
) -> StatusOut:
    """Internal helper for MCP sync tool with progress reporting."""
    with connect() as db:
        return cast(
            "StatusOut",
            crawl.sync(db, plan_id, budget, mode, progress=progress),
        )


def load_offer_photos(
    plan_id: int,
    offer_id: int,
    *,
    indices: list[int] | None = None,
    limit: int | None = None,
    max_dim: int = PHOTO_DEFAULT_MAX_DIM,
) -> tuple[OfferPhotosOut, list[photos.LoadedPhoto]]:
    """Internal helper for MCP offer_photos tool returning metadata and raw images."""
    return photos.load_offer_photos(
        plan_id,
        offer_id,
        indices=indices,
        limit=limit,
        max_dim=max_dim,
    )


def sync(
    plan_id: PlanId,
    budget: SyncBudget = 8,
    mode: SyncMode = "resume",
) -> StatusOut:
    """Network HTTP. Fetch OLX offers; req: plan_id (budget 1..100 def 8, mode resume/full/fresh/retry). Returns {plan, run}. Inspect run.todo, run.gaps, items_in_scope, pending_reviews, and access."""
    return run_sync(plan_id, budget, mode)


def status(
    plan_id: TargetPlanId,
    run_id: Annotated[
        PositiveInt | None,
        Field(description="Optional historical run ID belonging to this plan."),
    ] = None,
) -> StatusOut:
    """Local read (0 HTTP). Plan/run state; req: plan_id (opt run_id). Returns {plan, run, items_in_scope, pending_reviews}. Also returns categories_seen and access (gaps/todo live inside run)."""
    with connect() as db:
        return cast("StatusOut", crawl.status(db, plan_id, run_id))


def events(
    plan_id: TargetPlanId,
    after: Annotated[
        int, Field(description="Return only events with seq greater than this value.")
    ] = 0,
    limit: Annotated[
        int, Field(ge=1, le=100, description="Maximum events to return.")
    ] = 30,
) -> EventsOut:
    """Local read (0 HTTP). Notification queue; req: plan_id (opt after def 0, limit 1..100 def 30). Returns {events, more}. Pass last seq as after. Use offer for full history."""
    with connect() as db:
        plan_row(db, plan_id)
        rows = [
            dict(row, payload=json.loads(row["payload"]))
            for row in db.execute(
                "select * from events where plan=? and seq>? order by seq limit ?",
                (plan_id, after, limit + 1),
            )
        ]
        return dict(events=rows[:limit], more=len(rows) > limit)


def mark(
    plan_id: TargetPlanId,
    offer_id: TargetOfferId,
    note: Annotated[
        str | None, Field(description="Personal note to save (leave null to keep).")
    ] = None,
    favorite: Annotated[
        bool | None, Field(description="Favorite flag (leave null to keep).")
    ] = None,
    hidden: Annotated[
        bool | None, Field(description="Hidden flag (leave null to keep).")
    ] = None,
) -> MarkOut:
    """Local write. Personal flags; req: plan_id, offer_id (opt note, favorite, hidden). Returns updated item row. Changes only specified personal fields for this search."""
    with connect() as db:
        cur = db.execute(
            "update items set note=coalesce(?,note),favorite=coalesce(?,favorite),hidden=coalesce(?,hidden) where plan=? and id=?",
            (note, favorite, hidden, plan_id, offer_id),
        )
        if cur.rowcount == 0:
            other_plans = [
                row[0]
                for row in db.execute(
                    "select distinct plan from items where id=? order by plan",
                    (offer_id,),
                ).fetchall()
            ]
            if other_plans:
                plans_list = ", ".join(str(p) for p in other_plans)
                raise ValueError(
                    f"Not found: offer {offer_id} in plan {plan_id} "
                    f"(exists in plan(s): {plans_list})"
                )
            raise ValueError(f"Not found: offer {offer_id} in plan {plan_id}")
        return cast(
            "MarkOut",
            one(db, "select * from items where plan=? and id=?", plan_id, offer_id),
        )


def review(
    plan_id: PlanId,
    offer_id: TargetOfferId,
    version: ReviewVersion,
    revision: ReviewRevision,
    decision: ReviewDecision,
    reason: ReviewReason,
    facts: ReviewFacts,
    evidence: ReviewEvidence,
    unit: ReviewUnit,
    question: ReviewQuestion = "",
    conflict: ReviewConflict = False,
    photo_checked: ReviewPhotoChecked = False,
    duplicate_of: ReviewDuplicateOf = None,
) -> ReviewOut:
    """Local write; req: plan_id, offer_id, version, revision, decision, reason, facts, evidence, unit. Returns saved review. Optional: question (req if check), conflict, photo_checked (true ONLY after offer_photos), duplicate_of. Prefer review_batch for multiple items."""
    item = ReviewBatchItem(
        offer_id=offer_id,
        version=version,
        revision=revision,
        decision=decision,
        reason=reason,
        facts=facts,
        evidence=evidence,
        unit=unit,
        question=question,
        conflict=conflict,
        photo_checked=photo_checked,
        duplicate_of=duplicate_of,
    )
    with connect() as db:
        db.execute("begin immediate")
        return save_review(db, plan_id, item)


def review_batch(
    plan_id: PlanId,
    items: Annotated[
        list[ReviewBatchItem],
        Field(
            min_length=1,
            max_length=25,
            description="Up to 25 reviews. Invalid items report errors without rolling back valid ones.",
        ),
    ],
) -> ReviewBatchOut:
    """Local batch write; req: plan_id, items (1..25 reviews). Returns {saved, errors, saved_count, error_count}. Invalid items report errors without rolling back valid ones. Set photo_checked=true only after inspecting images via offer_photos."""
    with connect() as db:
        db.execute("begin immediate")
        return save_review_batch(db, plan_id, items)


def offer(
    plan_id: TargetPlanId,
    offer_id: TargetOfferId,
    scenario: Annotated[
        ResaleScenario | None,
        Field(
            description=(
                "One-off resale scenario (config.mode='resale' only); requires resale_price (KZT), "
                "non-empty resale_basis, and costs (KZT). bargain is a percent 0..<100 (not KZT). "
                "Does not modify the plan."
            )
        ),
    ] = None,
    include_history: Annotated[
        bool,
        Field(
            description="Include full version snapshots in history; false returns history_count only."
        ),
    ] = False,
) -> OfferOut:
    """Local read (0 HTTP). Full listing; req: plan_id, offer_id (opt scenario, include_history). Returns {offer, comparison}. Also returns revision, photos_total, same_seller, reviews (capped with *_total). Use offer_photos for images; offers for batch triage."""
    with connect() as db:
        return catalog.offer_detail(db, plan_id, offer_id, scenario, include_history)


def offer_photos(
    plan_id: TargetPlanId,
    offer_id: TargetOfferId,
    indices: PhotoIndices = None,
    limit: PhotoLimit = None,
    max_dim: PhotoMaxDim = PHOTO_DEFAULT_MAX_DIM,
) -> OfferPhotosOut:
    """Network HTTP. Fetch images; req: plan_id, offer_id (limit 1..4, indices, max_dim 320..1600). Returns {loaded, errors}. Default limit 3. Call selectively on finalists/uncertain lots, not the whole pending queue. MCP returns metadata + ImageContent blocks; CLI prints metadata only."""
    meta, _images = photos.load_offer_photos(
        plan_id,
        offer_id,
        indices=indices,
        limit=limit,
        max_dim=max_dim,
    )
    return meta


def offers(
    plan_id: PlanId,
    offer_ids: Annotated[
        list[PositiveInt],
        Field(min_length=1, max_length=25, description="Up to 25 listing IDs."),
    ],
    include_details: Annotated[
        bool,
        Field(description="Include description and params (true by default)."),
    ] = True,
) -> OffersOut:
    """Local batch read (0 HTTP); req: plan_id, offer_ids (1..25, include_details=true). Returns {revision, offers, missing}. Each offer includes analysis, comparison, and photos_total (no photo URLs; use offer_photos for finalists)."""
    with connect() as db:
        return catalog.offers_batch(db, plan_id, offer_ids, include_details)


def results(
    plan_id: TargetPlanId,
    group: Annotated[
        Literal[
            "all",
            "match",
            "unpriced",
            "check",
            "exclude",
            "pending",
            "favorite",
            "hidden",
            "remote",
        ],
        Field(
            description="Start with pending for a diverse queue of active listings without a current review (15 by default, automatic exclusions last). match requires a price comparison."
        ),
    ] = "all",
    text: Annotated[
        str,
        Field(
            description="Local FTS5 prefix filter. Search title variants separately; avoid boolean OR."
        ),
    ] = "",
    limit: Annotated[
        int | None,
        Field(
            ge=1,
            le=50,
            description="Items per page (15 for pending, otherwise 10, or the saved cursor page size).",
        ),
    ] = None,
    cursor: Annotated[
        str | None,
        Field(
            description="Pagination cursor from previous response. Omit filters or repeat the exact same filters."
        ),
    ] = None,
    new_to_plan: Annotated[
        PositiveInt | None,
        Field(
            description="On a control plan, return only IDs absent from this main plan ID."
        ),
    ] = None,
    min_price: Annotated[
        NonNegativeFloat | None,
        Field(description="Minimum listing price in KZT (applied after peer pricing)."),
    ] = None,
    max_price: Annotated[
        NonNegativeFloat | None,
        Field(description="Maximum listing price in KZT (applied after peer pricing)."),
    ] = None,
    category_id: Annotated[
        PositiveInt | None,
        Field(description="Filter by OLX category ID (applied after peer pricing)."),
    ] = None,
    exclude_arranged: Annotated[
        bool,
        Field(description="Exclude listings with arranged/negotiable price_type."),
    ] = False,
    sort: Annotated[
        Literal["default", "price_asc", "price_desc", "newest", "discount"],
        Field(description="Sort order applied after peer pricing."),
    ] = "default",
    compact: Annotated[
        bool,
        Field(
            description="True (default) returns coverage_summary and legacy compact pending cards. False returns full cards, coverage and gaps; incompatible with view=brief."
        ),
    ] = True,
    include_unpriced: Annotated[
        bool,
        Field(
            description="Include listings with price=null when min_price/max_price is set."
        ),
    ] = False,
    view: Annotated[
        Literal["brief"] | None,
        Field(
            description="Use brief for low-context scanning across all groups. Omit to inherit the cursor view or use legacy output. Load selected IDs with offers."
        ),
    ] = None,
    seen_ids: Annotated[
        list[SeenId] | None,
        Field(
            max_length=SEEN_IDS_LIMIT,
            description="Optional IDs already read, skipped after peer pricing. At most 1000; report seen_excluded. Prefer cursor for ordinary pagination.",
        ),
    ] = None,
) -> ResultsOut:
    """Local read (0 HTTP); req: plan_id, limit 1..50. Scan with view=brief; use offers for details. Continue with cursor. Check remaining_items, coverage_summary and unpriced_excluded. Filters do not shrink the peer pool. Price mentions are unverified."""
    with connect() as db:
        return catalog.results_page(
            db,
            plan_id,
            group=group,
            text=text,
            limit=limit,
            cursor=cursor,
            new_to_plan=new_to_plan,
            min_price=min_price,
            max_price=max_price,
            include_unpriced=include_unpriced,
            category_id=category_id,
            exclude_arranged=exclude_arranged,
            sort=sort,
            compact=compact,
            view=view,
            seen_ids=seen_ids,
        )


TOOLS = [
    plan,
    plans,
    watch,
    sync,
    status,
    results,
    offer,
    offer_photos,
    offers,
    review,
    review_batch,
    mark,
    events,
]
