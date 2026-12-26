"""Assemble a consistent local view. Filters never shrink the pool of price peers."""

import json
from collections.abc import Iterator
from functools import lru_cache
from itertools import islice
from sqlite3 import Connection

from . import crawl, market
from .db import dump, plan_row


@lru_cache(maxsize=2048)
def _assessment(body: str, config: str) -> str:
    # Only immutable input and output. Reviews, availability, time and marks
    # are applied from the current snapshot on every read.
    return dump(market.assess(json.loads(body), json.loads(config)))


def pool(db: Connection, plan: dict, offer_id: int | None = None) -> Iterator[dict]:
    cfg = plan["config"]
    config = dump(cfg)
    predicate = "scope=?" if offer_id is None else "items.id=?"
    rows = db.execute(
        f"""select offers.*,scope,favorite,hidden,note,missing,result,
      coalesce(missing>items.last_seen,0) pending_detail,
      exists(select 1 from reviews r where r.plan=items.plan and r.id=items.id) reviewed
      from items join offers using(id) left join reviews on reviews.id=items.id and reviews.plan=items.plan
      and reviews.version=offers.version and reviews.revision=? where items.plan=? and {predicate}""",  # noqa: S608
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


def _difference(db: Connection, ids: set[int], other_id: int) -> tuple[set[int], dict]:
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


def _comparable_key(analysis: dict) -> tuple[str, str]:
    return analysis["facts"].get("kind", "generic"), analysis["unit"]


def _classify(item: dict, comparison: dict, config: dict) -> tuple[str, dict]:
    analysis = item["analysis"]
    if analysis["decision"] != "match":
        return analysis["decision"], analysis
    discount = comparison["discount_pct"]
    if item["city_id"] == 1:
        return ("unpriced" if discount is None else "match"), analysis
    costs = (config["shipping"] or 0) + config["costs"]
    if discount and discount > 0 and comparison["median"] - item["price"] > costs:
        return "remote", analysis
    return "check", dict(
        analysis,
        reason="Экономия с доставкой не подтверждена",
        question="Возможна ли доставка и сколько она стоит?",
    )


def _card(item: dict, label: str, analysis: dict, comparison: dict) -> dict:
    fields = (
        "id",
        "version",
        "title",
        "city",
        "first_seen",
        "price",
        "currency",
        "url",
        "review_state",
        "favorite",
        "missing",
        "pending_detail",
    )
    variants = {
        key: list(dict.fromkeys(e["value"] for e in entries))
        for key, entries in analysis.get("evidence", {}).items()
        if item["review_state"] != "current" and analysis["facts"].get(key) is None
    }
    return {
        **{k: item[k] for k in fields},
        "group": label,
        "facts": analysis["facts"],
        "variants": variants,
        "price_mentions": list(islice(market.price_mentions(item), 5)),
        "price_type": item.get("price_type"),
        "photo_checked": analysis["photo_checked"],
        "duplicate_of": item["duplicate_of"],
        "unit": analysis["unit"],
        "reason": analysis["reason"],
        "question": analysis["question"],
        "comparison": {
            k: v for k, v in comparison.items() if k not in ("examples", "criteria")
        },
    }


def _visible(item: dict, group: str) -> bool:
    if group == "favorite":
        return bool(item["favorite"])
    if group == "hidden":
        return bool(item["hidden"])
    if item["hidden"]:
        return False
    if group == "pending":
        return item["review_state"] != "current"
    if group == "exclude":
        return item["analysis"]["decision"] == "exclude"
    if group in ("match", "unpriced", "remote"):
        return item["analysis"]["decision"] == "match"
    return True


_EMPTY_COMPARISON: dict[str, object] = {
    "count": 0,
    "median": None,
    "range": None,
    "discount_pct": None,
    "reason": "",
    "warnings": [],
}


def _cards(
    rows: list[dict], config: dict, group: str, allowed: set[int] | None
) -> tuple[list[dict], dict[str, int], int]:
    peers: dict[tuple[str, str], list[dict]] = {}
    for item in rows:
        analysis = item["analysis"]
        if analysis["decision"] == "match" and not item["duplicate_of"]:
            peers.setdefault(_comparable_key(analysis), []).append(item)

    target = market.requested_facts(config)
    cards = []
    sellers = {}
    counts = {}
    pending = 0
    for item in rows:
        if allowed is not None and item["id"] not in allowed:
            continue
        analysis = item["analysis"]
        decision = analysis["decision"]
        if not item["hidden"]:
            counts[decision] = counts.get(decision, 0) + 1
            pending += item["review_state"] != "current"
        if not _visible(item, group):
            continue
        comparison: dict = (
            market.quote(item, peers.get(_comparable_key(analysis), []), config)
            if decision == "match"
            else dict(_EMPTY_COMPARISON)
        )
        label, analysis = _classify(item, comparison, config)
        if group in ("match", "unpriced", "remote", "check") and group != label:
            continue
        if item["seller_id"] is not None:
            sellers[item["id"]] = item["seller_id"]
        cards.append(_card(item, label, analysis, comparison))

    cards.sort(key=lambda card: market.result_order(card, target))
    first_by_seller = {}
    for card in cards:
        if card["id"] in sellers:
            first = first_by_seller.setdefault(sellers[card["id"]], card["id"])
            if first != card["id"]:
                card["same_seller_as"] = first
    return cards, counts, pending


def snapshot(
    db: Connection,
    plan_id: int,
    group: str,
    text: str,
    new_to_plan: int | None,
    now: float,
) -> dict:
    if new_to_plan == plan_id:
        raise ValueError("Specify a different plan for comparison")
    # Load both plans under one read transaction, release it before computing prices.
    with db:
        db.execute("begin")
        state = crawl.status(db, plan_id)
        plan = state["plan"]
        run = state["run"] or {}
        if run.get("revision") != plan["revision"]:
            run = {}
        allowed = None
        if text.strip():
            query = " AND ".join(
                '"' + s.replace('"', '""') + '"*' for s in text.split()
            )
            allowed = {
                r[0]
                for r in db.execute(
                    "select rowid from search where search match ?", (query,)
                )
            }
        rows = list(pool(db, plan))
        overlap = None
        if new_to_plan is not None:
            novel, overlap = _difference(db, {item["id"] for item in rows}, new_to_plan)
            allowed = novel if allowed is None else allowed & novel

    cards, counts, pending = _cards(rows, plan["config"], group, allowed)
    return dict(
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
