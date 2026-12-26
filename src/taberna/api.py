"""Shared actions for CLI and MCP."""

import json
import re
import secrets
import time
from typing import Annotated, Literal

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
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")


def _compile_safe_regex(pattern: str) -> None:
    if _NESTED_QUANTIFIER.search(pattern):
        raise ValueError(f"Unsafe regex (nested quantifier): '{pattern}'")
    try:
        re.compile(pattern, re.I)
    except re.error as exc:
        raise ValueError(f"Invalid regex '{pattern}': {exc}") from exc


class RankedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: Text
    category_id: PositiveInt | None = None


class ExtractRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: Text
    pattern: Pattern
    value: str | int | float | bool | None = None
    required: bool = False

    @field_validator("pattern")
    @classmethod
    def valid_regex(cls, v: str) -> str:
        _compile_safe_regex(v)
        return v


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    exclude_title: list[Pattern] = Field(default_factory=list, max_length=50)
    exclude_text: list[Pattern] = Field(default_factory=list, max_length=50)
    require_text: list[Pattern] = Field(default_factory=list, max_length=30)
    require_working: bool = False
    extract: list[ExtractRule] = Field(default_factory=list, max_length=30)
    compare_keys: list[Text] = Field(default_factory=list, max_length=20)
    unit_default: Unit = "unknown"
    require_unit: Literal["piece", "kit", "pair", "body"] | None = None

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
    goal: Text
    queries: list[Text] = Field(default_factory=list, max_length=30)
    ranked: list[RankedQuery] = Field(default_factory=list, max_length=30)
    categories: list[PositiveInt] = Field(default_factory=list, max_length=20)
    mode: Literal["personal", "resale"] = "personal"
    criteria: str = ""
    rules: Rules | None = None
    other_cities: bool = False
    shipping: NonNegativeFloat | None = None
    costs: NonNegativeFloat = 0
    resale_price: NonNegativeFloat | None = None
    resale_basis: str = ""
    bargain: float = Field(default=0, ge=0, lt=100)
    alert_checks: bool = Field(
        default=True,
        description="Also notify on uncertain matches. Disabling can miss relevant listings. All remain in results.",
    )
    alerts: list[Literal["new", "drop", "edit"]] = ["new", "drop", "edit"]
    interval: int = Field(default=300, ge=60)
    full_interval: int = Field(default=86400, ge=300)

    @model_validator(mode="after")
    def require_scope(self):
        if not (self.queries or self.ranked or self.categories):
            raise ValueError("Specify queries, ranked or categories")
        if self.full_interval < self.interval:
            raise ValueError("full_interval must be >= interval")
        self.alerts = list(dict.fromkeys(self.alerts))
        return self


def plan(config: Config, replace: PositiveInt | None = None) -> dict:
    """Create a one-off plan or replace its entire configuration. Supply queries, ranked or categories. Queries are separate cross-category searches. Categories are broad OLX IDs. Add ranked queries for relevance-sorted results, optionally within a category. Almaty default. Intervals in seconds, expenses KZT, bargain percent."""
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
        return plan_row(db, p)


def watch(
    plan_id: PositiveInt, action: Literal["start", "pause", "resume", "delete"]
) -> dict:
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
        return plan_row(db, plan_id)


def plans() -> dict:
    """List saved plans including paused and archived searches."""
    with connect() as db:
        return {
            "plans": [plan_row(db, x[0]) for x in db.execute("select id from plans")]
        }


def sync(
    plan_id: PositiveInt,
    budget: Annotated[int, Field(ge=1, le=100)] = 8,
    mode: Literal["resume", "full", "fresh"] = "resume",
) -> dict:
    """Fetch public offers. Resume unfinished pages by default. Full restarts, fresh only checks overlapping first pages. Read todo and gaps."""
    with connect() as db:
        return crawl.sync(db, plan_id, budget, mode)


def status(plan_id: PositiveInt, run_id: PositiveInt | None = None) -> dict:
    """Last observation, request counts, scope, failures and remaining work."""
    with connect() as db:
        return crawl.status(db, plan_id, run_id)


def events(
    plan_id: PositiveInt,
    after: int = 0,
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
) -> dict:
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
    plan_id: PositiveInt,
    offer_id: PositiveInt,
    note: str | None = None,
    favorite: bool | None = None,
    hidden: bool | None = None,
) -> dict:
    """Change only specified personal fields for this search."""
    with connect() as db:
        db.execute(
            "update items set note=coalesce(?,note),favorite=coalesce(?,favorite),hidden=coalesce(?,hidden) where plan=? and id=?",
            (note, favorite, hidden, plan_id, offer_id),
        )
        return one(db, "select * from items where plan=? and id=?", plan_id, offer_id)


def review(
    plan_id: PositiveInt,
    offer_id: PositiveInt,
    version: PositiveInt,
    revision: PositiveInt,
    decision: Literal["match", "exclude", "check"],
    reason: Text,
    facts: dict[str, str | int | float | bool | None],
    evidence: dict,
    unit: Unit,
    question: str = "",
    conflict: bool = False,
    photo_checked: bool = False,
    duplicate_of: PositiveInt | None = None,
) -> dict:
    """Save versioned host analysis. Evidence maps fact keys to source quotes. Include all facts, unit and unresolved questions. Only confirm duplicates with evidence."""

    def _has_quote(val: object) -> bool:
        if isinstance(val, str):
            return bool(val.strip())
        if isinstance(val, dict):
            return bool(str(val.get("quote") or "").strip())
        if isinstance(val, list):
            return any(_has_quote(item) for item in val)
        return False

    if (
        not evidence
        or not any(_has_quote(v) for v in evidence.values())
        or not unit.strip()
        or not reason.strip()
        or (conflict and decision != "check")
    ):
        raise ValueError("Provide evidence; conflicts require check")
    if decision == "check" and not question.strip():
        raise ValueError("Missing seller question")
    if facts.get("price_unit") not in (None, "unknown", unit):
        raise ValueError("Unit conflicts with price_unit")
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
    with connect() as db:
        db.execute("begin immediate")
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


class ResaleScenario(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    resale_price: Annotated[float, Field(gt=0)]
    resale_basis: Text
    costs: NonNegativeFloat
    shipping: NonNegativeFloat | None = None
    bargain: float = Field(default=0, ge=0, lt=100)
    minimum_profit: NonNegativeFloat = 0


def offer(
    plan_id: PositiveInt,
    offer_id: PositiveInt,
    scenario: ResaleScenario | None = None,
    include_history: bool = False,
) -> dict:
    """Open source fields, photos, evidence, seller and comparisons. Optional history snapshots via include_history=true. Optional one-off resale scenario in KZT replaces plan assumptions for this calculation only. Use an explicit basis and full costs, set shipping=0 for pickup."""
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
        seller = read(
            """select id,json_extract(body,'$.title') title,json_extract(body,'$.url') url from offers
            where json_extract(body,'$.seller_id')=? and id!=?""",
            x["seller_id"],
            offer_id,
        )
        reviews = read("select * from reviews where id=? and plan=?", offer_id, plan_id)
        for r in reviews:
            r["result"] = json.loads(r["result"])
        end = next(
            (h["seen"] for h in history if h["body"]["status"] in market.UNAVAILABLE),
            None,
        )
        payload = dict(
            offer=x,
            revision=plan["revision"],
            history_count=len(history),
            reviews=reviews,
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
            possible_reposts=[
                dict(s, basis="same seller and title")
                for s in seller
                if s["title"] == x["title"]
            ],
            sources=read(
                "select segment,min(seen) first_seen from hits join runs on hits.run=runs.id where hits.id=? and plan=? group by segment",
                offer_id,
                plan_id,
            ),
            updates=read("select * from updates where id=?", offer_id),
            unavailable_after_seconds=end - x["first_seen"] if end else None,
            gaps=read(
                "select payload from events where plan=? and kind='gap' and at>=?",
                plan_id,
                x["first_seen"],
            ),
        )
        if include_history:
            payload["history"] = history
        return payload


def results(
    plan_id: PositiveInt,
    group: Literal[
        "all",
        "match",
        "unpriced",
        "check",
        "exclude",
        "pending",
        "favorite",
        "hidden",
        "remote",
    ] = "all",
    text: str = "",
    limit: Annotated[int, Field(ge=1, le=50)] | None = None,
    cursor: str | None = None,
    new_to_plan: PositiveInt | None = None,
    min_price: NonNegativeFloat | None = None,
    max_price: NonNegativeFloat | None = None,
    category_id: PositiveInt | None = None,
    exclude_arranged: bool = False,
    sort: Literal["default", "price_asc", "price_desc", "newest", "discount"] = (
        "default"
    ),
    compact: bool = True,
) -> dict:
    """Stable local snapshot. Each item has group (match, unpriced, remote, check, exclude), category_id and a normalized comparison dict. Filters (min_price, max_price, category_id, exclude_arranged) and sort apply after peer pricing so comparables stay intact. Use new_to_plan on a control search to see only IDs absent from the specified main plan. compact=true (default) returns coverage_summary instead of full coverage/gaps. price_mentions are unverified text, never treated as the listing price. pending includes all not yet reviewed by host. text is optional local full-text search. Pass cursor with plan_id for next page (page_size is preserved)."""
    with connect() as db:
        now = time.time()
        if cursor:
            if (
                group != "all"
                or text != ""
                or new_to_plan is not None
                or min_price is not None
                or max_price is not None
                or category_id is not None
                or exclude_arranged
                or sort != "default"
            ):
                raise ValueError("Do not combine filters or sort with cursor")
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
            db.execute("delete from views where expires<?", (now,))
            if data["total"] > page_size:
                db.execute(
                    "insert into views values(?,?,?,?)",
                    (token, plan_id, now + 900, dump(data)),
                )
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
        return data


TOOLS = [plan, plans, watch, sync, status, results, offer, review, mark, events]
