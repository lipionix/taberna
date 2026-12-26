"""Shared actions for CLI and MCP."""

import json
import secrets
import time
from functools import lru_cache
from itertools import islice
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveInt,
    model_validator,
)

from . import crawl, market
from .db import connect, dump, emit, one, plan_row

Text = Annotated[str, Field(min_length=1, max_length=500)]


class RankedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: Text
    category_id: PositiveInt | None = None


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
            scope = ("goal", "mode", "other_cities", "categories", "queries", "ranked")
            if all(old["config"].get(k, []) == values[k] for k in scope):
                db.execute(
                    "update items set scope=scope+1 where plan=? and scope=?",
                    (replace, old["revision"]),
                )
            if not db.execute(
                """update plans set config=?,revision=revision+1,baseline=1,full=null,checked=null
                 where id=? and state!='deleted'""",
                (cfg, replace),
            ).rowcount:
                raise ValueError("Unknown plan")
            p = replace
        else:
            p = db.execute("insert into plans(config) values(?)", (cfg,)).lastrowid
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
            raise ValueError("Invalid transition")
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
            """update plans set state=?,paused=?,baseline=case when ?='start' then 1 else baseline end,
            full=null,checked=null where id=?""",
            (state, time.time() if state == "paused" else None, action, plan_id),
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
    unit: Text,
    question: str = "",
    conflict: bool = False,
    photo_checked: bool = False,
    duplicate_of: PositiveInt | None = None,
) -> dict:
    """Save versioned host analysis. Evidence maps fact keys to source quotes. Include all facts, unit and unresolved questions. Only confirm duplicates with evidence."""
    if (
        not evidence
        or not any(evidence.values())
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


@lru_cache(maxsize=2048)
def _assessment(body, config):
    # Only immutable input and output. Reviews, availability, time and marks
    # are applied from the current snapshot on every read.
    return dump(market.assess(json.loads(body), json.loads(config)))


def pool(db, plan, offer_id=None):
    cfg = plan["config"]
    config = dump(cfg)
    predicate = "scope=?" if offer_id is None else "items.id=?"
    rows = db.execute(
        f"""select offers.*,scope,favorite,hidden,note,missing,result,
      coalesce(missing>items.last_seen,0) pending_detail,
      exists(select 1 from reviews r where r.plan=items.plan and r.id=items.id) reviewed
      from items join offers using(id) left join reviews on reviews.id=items.id and reviews.plan=items.plan
      and reviews.version=offers.version and reviews.revision=? where items.plan=? and {predicate}""",
        (
            plan["revision"],
            plan["id"],
            plan["revision"] if offer_id is None else offer_id,
        ),
    )
    for row in rows:
        x = json.loads(row["body"])
        x.update(
            {
                k: row[k]
                for k in (
                    "version",
                    "first_seen",
                    "last_seen",
                    "favorite",
                    "hidden",
                    "note",
                    "missing",
                    "pending_detail",
                )
            }
        )
        if row["result"]:
            a = json.loads(row["result"])
        elif offer_id is None and len(row["body"]) + len(config) <= 16384:
            a = json.loads(_assessment(row["body"], config))
        else:
            a = market.assess(x, cfg)
        x["review_state"] = (
            "current" if row["result"] else "stale" if row["reviewed"] else "unreviewed"
        )
        a.setdefault("photo_checked", False)
        if x["review_state"] == "stale":
            a.update(
                decision="check",
                reason="Изменились условия или карточка",
                question="Повторно проверить характеристики",
            )
        if x["pending_detail"] and a["decision"] == "match":
            a.update(
                decision="check",
                reason="Лот исчез из поиска, карточка пока не проверена",
                question="Объявление ещё актуально?",
            )
        market.apply_location(a, x, cfg)
        if a.get("duplicate_of"):
            a.update(decision="exclude", reason="Подтверждённый дубль")
        if x["status"] in market.UNAVAILABLE:
            a.update(decision="exclude", reason="Недоступно")
        x["in_scope"] = row["scope"] == plan["revision"]
        if not x["in_scope"]:
            a.update(decision="exclude", reason="Из предыдущего поиска")
        x.update(analysis=a, duplicate_of=a.get("duplicate_of"))
        yield x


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
    plan_id: PositiveInt, offer_id: PositiveInt, scenario: ResaleScenario | None = None
) -> dict:
    """Open source fields, photos, history, evidence, seller and comparisons. Optional one-off resale scenario in KZT replaces plan assumptions for this calculation only. Use an explicit basis and full costs, set shipping=0 for pickup."""
    with connect() as db:
        db.execute("begin")
        plan = plan_row(db, plan_id)
        config = plan["config"]
        if scenario is not None:
            if config["mode"] != "resale":
                raise ValueError("Scenario requires a resale plan")
            config = {**config, **scenario.model_dump()}
        x = next(pool(db, plan, offer_id), None)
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
        return dict(
            offer=x,
            revision=plan["revision"],
            history=history,
            reviews=reviews,
            comparison=market.quote(
                x,
                (
                    item
                    for item in pool(db, plan)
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


def _difference(db, ids, other_id):
    other = plan_row(db, other_id)
    base_ids = {
        r[0]
        for r in db.execute(
            "select id from items where plan=? and scope=?",
            (other_id, other["revision"]),
        )
    }
    novel = ids - base_ids
    return novel, dict(
        other_plan=other_id,
        other_revision=other["revision"],
        other_checked=other["checked"],
        common=len(ids) - len(novel),
        only_here=len(novel),
        only_other=len(base_ids - ids),
    )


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
    limit: Annotated[int, Field(ge=1, le=50)] = 10,
    cursor: str | None = None,
    new_to_plan: PositiveInt | None = None,
) -> dict:
    """Stable local snapshot. Use new_to_plan on a control search to see only IDs absent from the specified main plan. Prices and reviews still use the control plan. price_mentions are unverified text, never treated as the listing price. pending includes all not yet reviewed by host. text is optional local full-text search. Pass cursor alone with plan_id for next page."""
    with connect() as db:
        now = time.time()
        db.execute("begin")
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
            if start >= data["total"]:
                raise ValueError("Expired or invalid view. Refresh results.")
        else:
            token = secrets.token_hex(12)
            start = 0
            state = crawl.status(db, plan_id)
            plan = state["plan"]
            run = state["run"] or {}
            if run.get("revision") != plan["revision"]:
                run = {}
            allowed = None
            if text.strip():
                q = " AND ".join(
                    '"' + s.replace('"', '""') + '"*' for s in text.split()
                )
                allowed = {
                    r[0]
                    for r in db.execute(
                        "select rowid from search where search match ?", (q,)
                    )
                }
            rows = list(pool(db, plan))
            overlap = None
            if new_to_plan is not None:
                if new_to_plan == plan_id:
                    raise ValueError("Specify a different plan for comparison")
                novel, overlap = _difference(db, {x["id"] for x in rows}, new_to_plan)
                allowed = novel if allowed is None else allowed & novel
            db.commit()
            by_kind = {}
            for item in rows:
                a = item["analysis"]
                if a["decision"] != "match" or item["duplicate_of"]:
                    continue
                by_kind.setdefault(
                    (a["facts"].get("kind", "generic"), a["unit"]), []
                ).append(item)
            target = market.requested_facts(plan["config"])
            cards = []
            sellers = {}
            counts = {}
            pending = 0
            for x in rows:
                if allowed is not None and x["id"] not in allowed:
                    continue
                a = x["analysis"]
                if not x["hidden"]:
                    decision = a["decision"]
                    counts[decision] = counts.get(decision, 0) + 1
                    pending += x["review_state"] != "current"
                if group == "favorite":
                    if not x["favorite"]:
                        continue
                elif group == "hidden":
                    if not x["hidden"]:
                        continue
                elif x["hidden"]:
                    continue
                if group == "pending" and x["review_state"] == "current":
                    continue
                decision = a["decision"]
                if group == "exclude" and group != decision:
                    continue
                if group in ("match", "unpriced", "remote") and decision != "match":
                    continue
                q = (
                    market.quote(
                        x,
                        by_kind.get((a["facts"].get("kind", "generic"), a["unit"]), ()),
                        plan["config"],
                    )
                    if decision == "match"
                    else {}
                )
                discount = q.get("discount_pct")
                label = decision
                if decision == "match":
                    if x["city_id"] != 1:
                        label = (
                            "remote"
                            if discount
                            and discount > 0
                            and (
                                q["median"] - x["price"]
                                > (plan["config"]["shipping"] or 0)
                                + plan["config"]["costs"]
                            )
                            else "check"
                        )
                        if label == "check":
                            a = dict(
                                a,
                                reason="Экономия с доставкой не подтверждена",
                                question="Возможна ли доставка и сколько она стоит?",
                            )
                    elif discount is None:
                        label = "unpriced"
                if group in ("match", "unpriced", "remote", "check") and group != label:
                    continue
                card = {
                    k: x[k]
                    for k in "id version title city first_seen price currency url review_state favorite missing pending_detail".split()
                }
                variants = {
                    key: list(dict.fromkeys(e["value"] for e in entries))
                    for key, entries in a.get("evidence", {}).items()
                    if x["review_state"] != "current" and a["facts"].get(key) is None
                }
                if x["seller_id"] is not None:
                    sellers[x["id"]] = x["seller_id"]
                cards.append(
                    dict(
                        card,
                        group=label,
                        facts=a["facts"],
                        variants=variants,
                        price_mentions=list(islice(market.price_mentions(x), 5)),
                        price_type=x.get("price_type"),
                        photo_checked=a["photo_checked"],
                        duplicate_of=x["duplicate_of"],
                        unit=a["unit"],
                        reason=a["reason"],
                        question=a["question"],
                        comparison={
                            k: v
                            for k, v in q.items()
                            if k not in ("examples", "criteria")
                        },
                    )
                )

            cards.sort(key=lambda card: market.result_order(card, target))
            first_by_seller = {}
            for card in cards:
                if card["id"] in sellers:
                    first = first_by_seller.setdefault(sellers[card["id"]], card["id"])
                    if first != card["id"]:
                        card["same_seller_as"] = first
            data = dict(
                source="local",
                snapshot=now,
                checked=plan["checked"],
                revision=plan["revision"],
                group=group,
                geography="Almaty + KZ" if plan["config"]["other_cities"] else "Almaty",
                error=run.get("error"),
                unfinished_full=run.get("unfinished_full"),
                coverage=run.get("coverage"),
                remaining=len(run.get("todo", [])),
                gaps=run.get("gaps", []),
                overlap=overlap,
                visible_decisions=counts,
                pending_reviews=pending,
                total=len(cards),
                items=cards,
            )
            db.execute("delete from views where expires<?", (now,))
            if len(cards) > limit:
                db.execute(
                    "insert into views values(?,?,?,?)",
                    (token, plan_id, now + 900, dump(data)),
                )
        data["items"] = data["items"][start : start + limit]
        data["cursor"] = (
            f"{token}:{start + limit}" if start + limit < data["total"] else None
        )
        return data


TOOLS = [plan, plans, watch, sync, status, results, offer, review, mark, events]
