"""Shared actions for CLI and MCP."""

import json
import re
import secrets
import time
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from . import catalog, crawl, market
from .db import connect, dump, emit, one, plan_row

Text = Annotated[str, Field(min_length=1, max_length=500)]
Pattern = Annotated[str, Field(min_length=1, max_length=200)]
Unit = Literal["unknown", "piece", "kit", "pair", "body"]
FactValue = str | int | float | bool | None
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")
_OFFER_LIST_LIMIT = 20
_OFFER_REVIEWS_LIMIT = 10


class EvidenceItem(TypedDict):
    quote: Annotated[
        str,
        Field(description="Exact quote from title, description, or params."),
    ]
    source: NotRequired[
        Annotated[
            str,
            Field(description="Origin field such as title, description, or param key."),
        ]
    ]
    value: NotRequired[
        Annotated[FactValue, Field(description="Normalized value backed by the quote.")]
    ]


EvidenceValue = str | EvidenceItem | list[str | EvidenceItem]


class PlanOut(TypedDict):
    id: int
    config: dict[str, Any]
    state: str
    revision: int
    baseline: int
    full: float | None
    checked: float | None
    paused: float | None


class PlansOut(TypedDict):
    plans: list[PlanOut]


class StatusOut(TypedDict):
    plan: PlanOut
    run: Any
    categories_seen: list[dict[str, Any]]
    access: dict[str, Any]


class EventsOut(TypedDict):
    events: list[dict[str, Any]]
    more: bool


class MarkOut(TypedDict):
    plan: int
    id: int
    first_seen: float
    last_seen: float
    scope: int
    favorite: int
    hidden: int
    note: str
    missing: float | None


class ReviewOut(TypedDict):
    decision: str
    reason: str
    facts: dict[str, FactValue]
    evidence: dict[str, EvidenceValue]
    unit: Unit
    question: str
    conflict: bool
    photo_checked: bool
    duplicate_of: int | None


class OfferOut(TypedDict):
    offer: dict[str, Any]
    revision: int
    history_count: int
    reviews: list[dict[str, Any]]
    reviews_total: int
    comparison: dict[str, Any]
    same_seller: list[dict[str, Any]]
    same_seller_total: int
    possible_reposts: list[dict[str, Any]]
    possible_reposts_total: int
    sources: list[dict[str, Any]]
    updates: list[dict[str, Any]]
    updates_total: int
    photos_total: int
    unavailable_after_seconds: float | None
    gaps: list[dict[str, Any]]
    history: NotRequired[list[dict[str, Any]]]


class OffersOut(TypedDict):
    revision: int
    offers: list[dict[str, Any]]
    missing: list[int]


class ReviewBatchOut(TypedDict):
    saved: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    saved_count: int
    error_count: int


class ResultsOut(TypedDict):
    source: str
    snapshot: float
    checked: float | None
    revision: int
    group: str
    geography: str
    error: str | None
    unfinished_full: int | None
    remaining: int
    overlap: Any
    visible_decisions: dict[str, int]
    pending_reviews: int
    categories_seen: list[dict[str, Any]]
    total: int
    items: list[dict[str, Any]]
    page_size: int
    offset: int
    remaining_items: int
    truncated: bool
    cursor: str | None
    coverage: NotRequired[dict[str, Any] | None]
    gaps: NotRequired[list[Any]]
    coverage_summary: NotRequired[Any]


def _compile_safe_regex(pattern: str) -> None:
    if _NESTED_QUANTIFIER.search(pattern):
        raise ValueError(f"Unsafe regex (nested quantifier): '{pattern}'")
    try:
        re.compile(pattern, re.I)
    except re.error as exc:
        raise ValueError(f"Invalid regex '{pattern}': {exc}") from exc


class RankedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: Text = Field(description="Search text sorted by OLX relevance.")
    category_id: PositiveInt | None = Field(
        default=None, description="Optional OLX category ID to scope the ranked search."
    )


class ExtractRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: Text = Field(description="Fact key stored in analysis.facts and evidence.")
    pattern: Pattern = Field(
        description="Case-insensitive regex. If value is omitted, capture group 1 (or the full match) is stored uppercased."
    )
    value: FactValue = Field(
        default=None,
        description="Fixed value assigned on match; overrides pattern capture group.",
    )
    required: bool = Field(
        default=False,
        description="If true, listings without this extracted fact are held in check.",
    )

    @field_validator("pattern")
    @classmethod
    def valid_regex(cls, v: str) -> str:
        _compile_safe_regex(v)
        return v


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    exclude_title: list[Pattern] = Field(
        default_factory=list,
        max_length=50,
        description="Case-insensitive regexes excluding listings by title.",
    )
    exclude_text: list[Pattern] = Field(
        default_factory=list,
        max_length=50,
        description="Case-insensitive regexes excluding listings by full text.",
    )
    require_text: list[Pattern] = Field(
        default_factory=list,
        max_length=30,
        description="Regexes that must all match the listing text.",
    )
    require_working: bool = Field(
        default=False,
        description="Require explicit working-condition wording before matching.",
    )
    extract: list[ExtractRule] = Field(
        default_factory=list,
        max_length=30,
        description="Declarative regex rules to extract normalized facts.",
    )
    compare_keys: list[Text] = Field(
        default_factory=list,
        max_length=20,
        description="Fact keys used (alongside unit) to group comparable price peers.",
    )
    unit_default: Unit = Field(
        default="unknown",
        description="Default selling unit when listing text does not specify one.",
    )
    require_unit: Literal["piece", "kit", "pair", "body"] | None = Field(
        default=None,
        description="Exclude or hold listings whose detected unit differs.",
    )

    @field_validator("exclude_title", "exclude_text", "require_text")
    @classmethod
    def valid_regex_list(cls, items: list[str]) -> list[str]:
        for pat in items:
            _compile_safe_regex(pat)
        return items


class Config(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    goal: Text = Field(description="Concise description of the target product or need.")
    queries: list[Text] = Field(
        default_factory=list,
        max_length=30,
        description="Separate cross-category OLX search queries (newest first).",
    )
    ranked: list[RankedQuery] = Field(
        default_factory=list,
        max_length=30,
        description="Relevance-sorted queries (optionally scoped to a category) to find older listings.",
    )
    categories: list[PositiveInt] = Field(
        default_factory=list,
        max_length=20,
        description="Broad OLX category IDs to scan directly.",
    )
    mode: Literal["personal", "resale"] = Field(
        default="personal",
        description="personal allows other cities; resale is restricted to Almaty.",
    )
    criteria: str = Field(
        default="",
        description="Human-readable decisive criteria shown in context.",
    )
    rules: Rules | None = Field(
        default=None,
        description="Optional declarative category rules (filters, regex extractors, compare keys, units).",
    )
    other_cities: bool = Field(
        default=False,
        description="Include cities outside Almaty (personal mode only).",
    )
    shipping: NonNegativeFloat | None = Field(
        default=None,
        description="Expected shipping cost in KZT; set 0 for local pickup.",
    )
    costs: NonNegativeFloat = Field(
        default=0,
        description="Additional non-shipping expenses in KZT (inspection, accessories, fees).",
    )
    resale_price: NonNegativeFloat | None = Field(
        default=None,
        description="Assumed resale exit price in KZT (resale mode).",
    )
    resale_basis: str = Field(
        default="",
        description="Evidence or rationale backing resale_price.",
    )
    bargain: float = Field(
        default=0,
        ge=0,
        lt=100,
        description="Expected negotiation discount percent (0 to <100).",
    )
    alert_checks: bool = Field(
        default=True,
        description="Also notify on uncertain matches. Disabling can miss relevant listings. All remain in results.",
    )
    alerts: list[Literal["new", "drop", "edit"]] = Field(
        default=["new", "drop", "edit"],
        description="Event kinds emitted by monitoring.",
    )
    interval: int = Field(
        default=300,
        ge=60,
        description="Fresh check interval in seconds (>=60).",
    )
    full_interval: int = Field(
        default=86400,
        ge=300,
        description="Full crawl interval in seconds (>=interval and >=300).",
    )

    @model_validator(mode="after")
    def require_scope(self):
        if not (self.queries or self.ranked or self.categories):
            raise ValueError("Specify queries, ranked or categories")
        if self.full_interval < self.interval:
            raise ValueError("full_interval must be >= interval")
        self.alerts = list(dict.fromkeys(self.alerts))
        return self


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
    """Create a one-off plan or replace its entire configuration. Supply queries, ranked or categories. Almaty default. Intervals in seconds, expenses KZT, bargain percent."""
    if config.mode == "resale" and config.other_cities:
        raise ValueError("Resale only in Almaty")
    values = config.model_dump()
    cfg = dump(values)
    with connect() as db:
        if replace:
            db.execute("begin immediate")
            old = plan_row(db, replace)
            if old["state"] == "deleted":
                raise ValueError("Unknown plan")
            scope = ("goal", "mode", "other_cities", "categories", "queries", "ranked")
            if all(old["config"].get(k, []) == values[k] for k in scope):
                db.execute(
                    "update items set scope=scope+1 where plan=? and scope=?",
                    (replace, old["revision"]),
                )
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
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
    action: Annotated[
        Literal["start", "pause", "resume", "delete"],
        Field(
            description="State transition: start (once->active), pause (active->paused), resume (paused->active), delete (archive)."
        ),
    ],
) -> PlanOut:
    """Explicitly enable, pause, resume or remove monitoring. History survives deletion."""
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
    """List saved plans including paused and archived searches."""
    with connect() as db:
        return cast(
            "PlansOut",
            {"plans": [plan_row(db, x[0]) for x in db.execute("select id from plans")]},
        )


def sync(
    plan_id: Annotated[PositiveInt, Field(description="Plan ID.")],
    budget: Annotated[
        int,
        Field(ge=1, le=100, description="Max HTTP requests in this call."),
    ] = 8,
    mode: Annotated[
        Literal["resume", "full", "fresh", "retry"],
        Field(
            description="resume unfinished; full restart; fresh overlapping first pages; retry unresolved segments."
        ),
    ] = "resume",
) -> StatusOut:
    """Fetch public OLX offers. Inspect todo and gaps in the returned run."""
    with connect() as db:
        return cast("StatusOut", crawl.sync(db, plan_id, budget, mode))


def status(
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
    run_id: Annotated[
        PositiveInt | None,
        Field(description="Optional historical run ID belonging to this plan."),
    ] = None,
) -> StatusOut:
    """Last observation, request counts, scope, failures and remaining work."""
    with connect() as db:
        return cast("StatusOut", crawl.status(db, plan_id, run_id))


def events(
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
    after: Annotated[
        int, Field(description="Return only events with seq greater than this value.")
    ] = 0,
    limit: Annotated[
        int, Field(ge=1, le=100, description="Maximum events to return.")
    ] = 30,
) -> EventsOut:
    """Local notification queue. Pass last seq as after. Use offer for history."""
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
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
    offer_id: Annotated[PositiveInt, Field(description="Target listing ID.")],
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
    """Change only specified personal fields for this search."""
    with connect() as db:
        db.execute(
            "update items set note=coalesce(?,note),favorite=coalesce(?,favorite),hidden=coalesce(?,hidden) where plan=? and id=?",
            (note, favorite, hidden, plan_id, offer_id),
        )
        return cast(
            "MarkOut",
            one(db, "select * from items where plan=? and id=?", plan_id, offer_id),
        )


def _has_quote(val: object) -> bool:
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, dict):
        return bool(str(val.get("quote") or "").strip())
    if isinstance(val, list):
        return any(_has_quote(item) for item in val)
    return False


def _validate_review(
    decision: str,
    reason: str,
    facts: dict[str, FactValue],
    evidence: dict[str, EvidenceValue],
    unit: str,
    question: str,
    conflict: bool,
) -> None:
    if not evidence or not any(_has_quote(v) for v in evidence.values()):
        raise ValueError("Provide evidence with at least one non-empty quote")
    if not unit.strip():
        raise ValueError("Unit must not be empty")
    if not reason.strip():
        raise ValueError("Reason must not be empty")
    if conflict and decision != "check":
        raise ValueError("Conflicts require decision='check'")
    if decision == "check" and not question.strip():
        raise ValueError("Missing seller question")
    if facts.get("price_unit") not in (None, "unknown", unit):
        raise ValueError("Unit conflicts with price_unit")


def _save_review(
    db: Any,
    plan_id: int,
    offer_id: int,
    version: int,
    revision: int,
    decision: str,
    reason: str,
    facts: dict[str, FactValue],
    evidence: dict[str, EvidenceValue],
    unit: str,
    question: str,
    conflict: bool,
    photo_checked: bool,
    duplicate_of: int | None,
) -> dict[str, Any]:
    _validate_review(decision, reason, facts, evidence, unit, question, conflict)
    result = dict(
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
    row = one(
        db,
        "select version,body,scope from items join offers using(id) where plan=? and id=?",
        plan_id,
        offer_id,
    )
    if (row["version"], plan_row(db, plan_id)["revision"]) != (version, revision):
        raise ValueError("Version conflict. Reopen offer and reassess.")
    if row["scope"] != revision:
        raise ValueError("Outside current search")
    if photo_checked and not json.loads(row["body"])["photos"]:
        raise ValueError("No photos")
    if duplicate_of:
        if duplicate_of == offer_id:
            raise ValueError("Self duplicate")
        one(
            db,
            "select id from items where plan=? and id=? and scope=?",
            plan_id,
            duplicate_of,
            revision,
        )
        if db.execute(
            """select 1 from reviews r join offers o using(id,version)
            where r.plan=? and r.revision=? and (
                (r.id=? and json_extract(r.result,'$.duplicate_of') is not null)
                or json_extract(r.result,'$.duplicate_of')=?
            ) limit 1""",
            (plan_id, revision, duplicate_of, offer_id),
        ).fetchone():
            raise ValueError("Link duplicates directly to one original")
    db.execute(
        "insert or replace into reviews values(?,?,?,?,?,?)",
        (plan_id, offer_id, revision, version, time.time(), dump(result)),
    )
    return result


class ReviewBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offer_id: PositiveInt = Field(description="Listing ID.")
    version: PositiveInt = Field(description="Version from offer/offers.")
    revision: PositiveInt = Field(description="Revision from offer/offers.")
    decision: Literal["match", "exclude", "check"] = Field(
        description="Verdict; must be 'check' when conflict=true."
    )
    reason: Text = Field(description="Explanation.")
    facts: dict[str, FactValue] = Field(
        description="Facts; known price_unit must match unit."
    )
    evidence: dict[str, EvidenceValue] = Field(
        description="Fact key -> quote string, {quote, source?, value?}, or list."
    )
    unit: Unit = Field(description="Selling unit.")
    question: str = Field(default="", description="Required if decision='check'.")
    conflict: bool = Field(default=False, description="True if sources disagree.")
    photo_checked: bool = Field(default=False, description="True if photos inspected.")
    duplicate_of: PositiveInt | None = Field(
        default=None, description="Original listing ID in same revision."
    )


def review(
    plan_id: Annotated[PositiveInt, Field(description="Plan ID.")],
    offer_id: Annotated[PositiveInt, Field(description="Listing ID.")],
    version: Annotated[PositiveInt, Field(description="Version from offer.")],
    revision: Annotated[PositiveInt, Field(description="Revision from offer.")],
    decision: Annotated[
        Literal["match", "exclude", "check"],
        Field(description="Verdict; must be 'check' when conflict=true."),
    ],
    reason: Annotated[Text, Field(description="Explanation.")],
    facts: Annotated[
        dict[str, FactValue],
        Field(description="Facts; known price_unit must match unit."),
    ],
    evidence: Annotated[
        dict[str, EvidenceValue],
        Field(
            description="Fact key -> quote string, {quote, source?, value?}, or list."
        ),
    ],
    unit: Annotated[Unit, Field(description="Selling unit.")],
    question: Annotated[str, Field(description="Required if decision='check'.")] = "",
    conflict: Annotated[bool, Field(description="True if sources disagree.")] = False,
    photo_checked: Annotated[
        bool, Field(description="True if photos inspected.")
    ] = False,
    duplicate_of: Annotated[
        PositiveInt | None,
        Field(description="Original listing ID in same revision."),
    ] = None,
) -> ReviewOut:
    """Save versioned host analysis with quoted evidence."""
    with connect() as db:
        db.execute("begin immediate")
        result = _save_review(
            db,
            plan_id,
            offer_id,
            version,
            revision,
            decision,
            reason,
            facts,
            evidence,
            unit,
            question,
            conflict,
            photo_checked,
            duplicate_of,
        )
        return cast("ReviewOut", result)


def review_batch(
    plan_id: Annotated[PositiveInt, Field(description="Plan ID.")],
    items: Annotated[
        list[ReviewBatchItem],
        Field(
            min_length=1,
            max_length=25,
            description="Up to 25 reviews. Invalid items report errors without rolling back valid ones.",
        ),
    ],
) -> ReviewBatchOut:
    """Save multiple versioned host reviews in one call."""
    saved: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    with connect() as db:
        db.execute("begin immediate")
        for idx, item in enumerate(items):
            sp = f"rb_{idx}"
            db.execute(f"savepoint {sp}")
            try:
                _save_review(
                    db,
                    plan_id,
                    item.offer_id,
                    item.version,
                    item.revision,
                    item.decision,
                    item.reason,
                    item.facts,
                    item.evidence,
                    item.unit,
                    item.question,
                    item.conflict,
                    item.photo_checked,
                    item.duplicate_of,
                )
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


class ResaleScenario(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    resale_price: Annotated[
        float, Field(gt=0, description="Assumed exit price in KZT.")
    ]
    resale_basis: Text = Field(
        description="Explicit rationale or comparable basis for resale_price."
    )
    costs: NonNegativeFloat = Field(description="Full non-shipping costs in KZT.")
    shipping: NonNegativeFloat | None = Field(
        default=None, description="Shipping cost in KZT; set 0 for pickup."
    )
    bargain: float = Field(
        default=0,
        ge=0,
        lt=100,
        description="Expected negotiation discount percent (0 to <100).",
    )
    minimum_profit: NonNegativeFloat = Field(
        default=0, description="Target minimum net profit in KZT."
    )


def offer(
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
    offer_id: Annotated[PositiveInt, Field(description="Target listing ID.")],
    scenario: Annotated[
        ResaleScenario | None,
        Field(
            description="One-off resale scenario in KZT (resale plans only); does not modify the plan."
        ),
    ] = None,
    include_history: Annotated[
        bool,
        Field(
            description="Include full version snapshots in history; false returns history_count only."
        ),
    ] = False,
) -> OfferOut:
    """Open source fields, photos, evidence, seller and comparisons. Heavy lists (same_seller, updates, photos, reviews) are capped with *_total counts."""
    with connect() as db:
        db.execute("begin")
        plan = plan_row(db, plan_id)
        config = plan["config"]
        if scenario is not None:
            if config["mode"] != "resale":
                raise ValueError("Scenario requires a resale plan")
            config = {**config, **scenario.model_dump()}
        x = next(catalog.pool(db, plan, offer_id), None)
        if not x:
            raise ValueError("Not found")

        def read(sql, *args):
            return [dict(r) for r in db.execute(sql, args)]

        history = read("select * from history where id=? order by version", offer_id)
        for h in history:
            h["body"] = json.loads(h["body"])

        seller_total = db.execute(
            "select count(*) from offers where json_extract(body,'$.seller_id')=? and id!=?",
            (x["seller_id"], offer_id),
        ).fetchone()[0]
        seller = read(
            """select id,json_extract(body,'$.title') title,json_extract(body,'$.url') url from offers
            where json_extract(body,'$.seller_id')=? and id!=?
            order by last_seen desc, id desc limit ?""",
            x["seller_id"],
            offer_id,
            _OFFER_LIST_LIMIT,
        )
        repost_total = db.execute(
            """select count(*) from offers
            where json_extract(body,'$.seller_id')=? and id!=? and json_extract(body,'$.title')=?""",
            (x["seller_id"], offer_id, x["title"]),
        ).fetchone()[0]
        reposts = [
            dict(r, basis="same seller and title")
            for r in read(
                """select id,json_extract(body,'$.title') title,json_extract(body,'$.url') url from offers
                where json_extract(body,'$.seller_id')=? and id!=? and json_extract(body,'$.title')=?
                order by last_seen desc, id desc limit ?""",
                x["seller_id"],
                offer_id,
                x["title"],
                _OFFER_LIST_LIMIT,
            )
        ]

        reviews_total = db.execute(
            "select count(*) from reviews where id=? and plan=?",
            (offer_id, plan_id),
        ).fetchone()[0]
        reviews = read(
            "select * from reviews where id=? and plan=? order by at desc limit ?",
            offer_id,
            plan_id,
            _OFFER_REVIEWS_LIMIT,
        )
        for r in reviews:
            r["result"] = json.loads(r["result"])

        updates_total = db.execute(
            "select count(*) from updates where id=?", (offer_id,)
        ).fetchone()[0]
        updates = read(
            "select * from updates where id=? order by rowid desc limit ?",
            offer_id,
            _OFFER_LIST_LIMIT,
        )
        updates.reverse()

        photos = x.get("photos") or []
        photos_total = len(photos)
        if photos_total > _OFFER_LIST_LIMIT:
            x = {**x, "photos": photos[:_OFFER_LIST_LIMIT]}

        end = next(
            (h["seen"] for h in history if h["body"]["status"] in market.UNAVAILABLE),
            None,
        )
        payload: dict[str, Any] = dict(
            offer=x,
            revision=plan["revision"],
            history_count=len(history),
            reviews=reviews,
            reviews_total=reviews_total,
            comparison=market.quote(
                x,
                (
                    item
                    for item in catalog.pool(db, plan)
                    if item["analysis"]["decision"] == "match"
                ),
                config,
            ),
            same_seller=seller,
            same_seller_total=seller_total,
            possible_reposts=reposts,
            possible_reposts_total=repost_total,
            sources=read(
                "select segment,min(seen) first_seen from hits join runs on hits.run=runs.id where hits.id=? and plan=? group by segment",
                offer_id,
                plan_id,
            ),
            updates=updates,
            updates_total=updates_total,
            photos_total=photos_total,
            unavailable_after_seconds=end - x["first_seen"] if end else None,
            gaps=read(
                "select payload from events where plan=? and kind='gap' and at>=?",
                plan_id,
                x["first_seen"],
            ),
        )
        if include_history:
            payload["history"] = history
        return cast("OfferOut", payload)


def offers(
    plan_id: Annotated[PositiveInt, Field(description="Plan ID.")],
    offer_ids: Annotated[
        list[PositiveInt],
        Field(min_length=1, max_length=25, description="Up to 25 listing IDs."),
    ],
    include_details: Annotated[
        bool,
        Field(description="Include description and params (true by default)."),
    ] = True,
) -> OffersOut:
    """Compact batch view of multiple offers for reviewing queues."""
    unique_ids = list(dict.fromkeys(offer_ids))
    found: list[dict[str, Any]] = []
    missing: list[int] = []
    with connect() as db:
        db.execute("begin")
        plan = plan_row(db, plan_id)
        config = plan["config"]
        matches = [
            item
            for item in catalog.pool(db, plan)
            if item["analysis"]["decision"] == "match"
        ]
        for oid in unique_ids:
            x = next(catalog.pool(db, plan, oid), None)
            if not x:
                missing.append(oid)
                continue
            category = x.get("category")
            entry: dict[str, Any] = {
                "id": x["id"],
                "version": x["version"],
                "revision": plan["revision"],
                "title": x["title"],
                "price": x["price"],
                "currency": x["currency"],
                "price_type": x.get("price_type"),
                "city": x["city"],
                "url": x["url"],
                "category_id": category.get("id")
                if isinstance(category, dict)
                else None,
                "photos_total": len(x.get("photos") or []),
                "review_state": x["review_state"],
                "in_scope": x["in_scope"],
                "pending_detail": x["pending_detail"],
                "missing": x["missing"],
                "analysis": x["analysis"],
                "comparison": market.quote(x, matches, config),
            }
            if include_details:
                entry["description"] = x["description"]
                entry["params"] = x["params"]
            found.append(entry)
        return {"revision": plan["revision"], "offers": found, "missing": missing}


def results(
    plan_id: Annotated[PositiveInt, Field(description="Target plan ID.")],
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
            description="Result bucket. pending includes all listings not yet reviewed by host."
        ),
    ] = "all",
    text: Annotated[
        str, Field(description="Optional local FTS5 full-text filter.")
    ] = "",
    limit: Annotated[
        int | None,
        Field(
            ge=1,
            le=50,
            description="Items per page (defaults to 10 or cursor's page_size).",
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
            description="true (default) returns coverage_summary; false returns full coverage and gaps."
        ),
    ] = True,
) -> ResultsOut:
    """Stable local snapshot. Filters and sort apply after peer pricing so comparables stay intact. price_mentions are unverified text, never treated as the listing price."""
    request_filters = dict(
        group=group,
        text=text,
        new_to_plan=new_to_plan,
        min_price=min_price,
        max_price=max_price,
        category_id=category_id,
        exclude_arranged=exclude_arranged,
        sort=sort,
    )
    has_filters = (
        group != "all"
        or text != ""
        or new_to_plan is not None
        or min_price is not None
        or max_price is not None
        or category_id is not None
        or exclude_arranged
        or sort != "default"
    )
    with connect() as db:
        now = time.time()
        if cursor:
            token, _, offset = cursor.partition(":")
            if not offset.isdecimal() or len(offset) > 10:
                raise ValueError("Expired or invalid view. Refresh results.")
            start = int(offset)
            row = db.execute(
                "select body from views where token=? and plan=? and expires>?",
                (token, plan_id, now),
            ).fetchone()
            if not row:
                raise ValueError("Expired or invalid view. Refresh results.")
            data = json.loads(row[0])
            saved_filters = data.pop("filters", None)
            if has_filters and request_filters != saved_filters:
                raise ValueError(
                    "Cursor filters do not match the saved view. Omit filters or call results without cursor."
                )
            if start >= data["total"]:
                raise ValueError("Expired or invalid view. Refresh results.")
            page_size = limit if limit is not None else data.get("page_size", 10)
        else:
            token = secrets.token_hex(12)
            start = 0
            page_size = limit or 10
            data = catalog.snapshot(
                db,
                plan_id,
                group,
                text,
                new_to_plan,
                now,
                min_price=min_price,
                max_price=max_price,
                category_id=category_id,
                exclude_arranged=exclude_arranged,
                sort=sort,
            )
            data["page_size"] = page_size
            data["filters"] = request_filters
            db.execute("delete from views where expires<?", (now,))
            if data["total"] > page_size:
                db.execute(
                    "insert into views values(?,?,?,?)",
                    (token, plan_id, now + 900, dump(data)),
                )
            data.pop("filters", None)
        items = data["items"][start : start + page_size]
        end = start + len(items)
        remaining_items = max(0, data["total"] - end)
        data["items"] = items
        data["offset"] = start
        data["page_size"] = page_size
        data["remaining_items"] = remaining_items
        data["truncated"] = remaining_items > 0
        data["cursor"] = f"{token}:{end}" if remaining_items > 0 else None
        if compact:
            coverage = data.pop("coverage", None)
            gaps = data.pop("gaps", [])
            data["coverage_summary"] = (
                {
                    "run_id": coverage.get("run_id"),
                    "search_ids": coverage.get("search_ids"),
                    "gaps_count": len(gaps),
                    "remaining": data.get("remaining", 0),
                }
                if isinstance(coverage, dict)
                else None
            )
        return cast("ResultsOut", data)


TOOLS = [
    plan,
    plans,
    watch,
    sync,
    status,
    results,
    offer,
    offers,
    review,
    review_batch,
    mark,
    events,
]
