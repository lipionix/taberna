"""Assemble a consistent local view. Filters never shrink the pool of price peers."""

import json
import secrets
import time
from collections import Counter
from collections.abc import Iterator, Mapping
from functools import lru_cache
from itertools import islice
from sqlite3 import Connection
from typing import Any, cast

from . import crawl, market
from .db import dump, plan_row
from .market import OLX_KZ_PROFILE, MarketProfile
from .market import category_id as offer_category_id
from .market.queue import BATCH, brief, card_hints, order_pending
from .market.selection import NUMERIC_UNCONFIRMED
from .schemas import (
    OFFER_LIST_LIMIT,
    OFFER_REVIEWS_LIMIT,
    SEEN_IDS_LIMIT,
    VIEW_TTL_SECONDS,
    OfferOut,
    OffersOut,
    ResaleScenario,
    ResultsOut,
)


@lru_cache(maxsize=2048)
def _assessment(body: str, config: str, profile: MarketProfile = OLX_KZ_PROFILE) -> str:
    # Only immutable input and output. Reviews, availability, time and marks
    # are applied from the current snapshot on every read.
    return dump(market.assess(json.loads(body), json.loads(config), profile=profile))


def pool(
    db: Connection,
    plan: Mapping[str, Any],
    offer_id: int | None = None,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
    offer_ids: list[int] | None = None,
) -> Iterator[dict]:
    cfg = plan["config"]
    config = dump(cfg)
    params: list[Any] = [plan["revision"], plan["id"]]
    if offer_ids is not None:
        if not offer_ids:
            return
        placeholders = ",".join("?" for _ in offer_ids)
        predicate = f"items.id in ({placeholders})"
        params.extend(offer_ids)
    elif offer_id is None:
        predicate = "scope=?"
        params.append(plan["revision"])
    else:
        predicate = "items.id=?"
        params.append(offer_id)
    rows = db.execute(
        f"""select offers.*,scope,favorite,hidden,note,missing,result,
      coalesce(missing>items.last_seen,0) pending_detail,
      exists(select 1 from reviews r where r.plan=items.plan and r.id=items.id) reviewed
      from items join offers using(id) left join reviews on reviews.id=items.id and reviews.plan=items.plan
      and reviews.version=offers.version and reviews.revision=? where items.plan=? and {predicate}""",  # noqa: S608
        params,
    )
    unresolved_details = None
    for row in rows:
        raw_body = json.loads(row["body"])
        x = dict(raw_body)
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
        elif (
            offer_id is None
            and offer_ids is None
            and len(row["body"]) + len(config) <= 65536
        ):
            a = json.loads(_assessment(row["body"], config, profile))
        else:
            a = market.assess(raw_body, cfg, profile=profile)
        x["review_state"] = (
            "current" if row["result"] else "stale" if row["reviewed"] else "unreviewed"
        )
        a.setdefault("photo_checked", False)
        if x["review_state"] == "stale" and a["decision"] != "exclude":
            a.update(
                decision="check",
                reason="Разбор устарел после изменения карточки или условий поиска",
                question="Повторно проверить характеристики",
            )
        if x["pending_detail"] and a["decision"] != "exclude":
            if unresolved_details is None:
                unresolved_details = {
                    key
                    for (key,) in db.execute(
                        """select distinct segment.key from runs, json_each(runs.segments) segment
                           where runs.plan=? and runs.revision=? and runs.mode in ('full','retry')
                           and runs.id >= (select max(id) from runs where plan=? and revision=? and mode='full')
                           and segment.key like 'detail/%' and json_extract(segment.value,'$.state')='unresolved'""",
                        (plan["id"], plan["revision"], plan["id"], plan["revision"]),
                    )
                }
            key = f"detail/{x['id']}"
            if key in unresolved_details:
                a.update(
                    decision="check",
                    reason=f"Не удалось проверить карточку {key}. Повторите sync в режиме retry",
                    question="Объявление ещё актуально?",
                )
            elif a["decision"] == "match":
                a.update(
                    decision="check",
                    reason="Лот исчез из поиска, карточка пока не проверена",
                    question="Объявление ещё актуально?",
                )
        market.apply_location(a, x, cfg, profile=profile)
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


def _comparable_key(
    analysis: dict, compare_keys: tuple[str, ...], category_id: int | None = None
) -> tuple:
    facts = analysis["facts"]
    return (
        category_id,
        analysis["unit"],
        tuple(facts.get(k) for k in compare_keys),
    )


def _location_names(item: Mapping[str, Any]) -> dict[str, str]:
    loc = item.get("location")
    if not isinstance(loc, dict):
        return {}
    out: dict[str, str] = {}
    for key in ("region", "district"):
        entry = loc.get(key)
        if isinstance(entry, dict):
            name = entry.get("name")
            if isinstance(name, str) and name.strip():
                out[key] = name.strip()
    return out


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
        **_location_names(item),
        "category_id": offer_category_id(item),
        "group": label,
        "decision": analysis["decision"],
        "facts": analysis["facts"],
        "variants": variants,
        "price_mentions": list(islice(market.price_mentions(item), 5)),
        "price_type": item.get("price_type"),
        "seller_type": item.get("seller_type"),
        "photos_total": len(item.get("photos") or ()),
        "description_len": len((item.get("description") or "").strip()),
        "photo_checked": analysis["photo_checked"],
        "duplicate_of": item["duplicate_of"],
        "unit": analysis["unit"],
        "reason": analysis["reason"],
        "question": analysis["question"],
        "comparison": {k: v for k, v in comparison.items() if k != "examples"},
    }


def _scan_card(card: dict, *, profile: MarketProfile) -> dict:
    """Return bounded first-pass signals without changing the ranked snapshot."""
    result = {k: card[k] for k in ("id", "price", "group")}
    result["title"] = card["title"][:100]
    if card.get("city"):
        result["city"] = card["city"]
    if card.get("currency") and not profile.is_currency(card["currency"]):
        result["currency"] = card["currency"]
    if market.sortable_price(card, profile=profile) is None:
        result["unpriced"] = True
    if card.get("photos_total"):
        result["photos_total"] = card["photos_total"]
    result.update(card_hints(card, profile=profile))
    if card.get("priority") and card["priority"] != "relevance":
        result["priority"] = card["priority"]
    if card["group"] in ("check", "exclude") or card.get("pending_detail"):
        if card.get("reason") == NUMERIC_UNCONFIRMED:
            result["numeric_specs_unconfirmed"] = True
        elif card.get("reason"):
            result["reason"] = card["reason"][:80]
    comparison = card["comparison"]
    if comparison.get("discount_pct") is not None:
        result["discount_pct"] = comparison["discount_pct"]
    if comparison.get("warnings"):
        result["warnings"] = [w[:100] for w in comparison["warnings"]]
    return result


def _pending(item: dict) -> bool:
    return (
        item["review_state"] != "current" and item["status"] not in market.UNAVAILABLE
    )


def _visible(item: dict, group: str) -> bool:
    if group == "favorite":
        return bool(item["favorite"])
    if group == "hidden":
        return bool(item["hidden"])
    if item["hidden"]:
        return False
    if group == "pending":
        return _pending(item)
    if group == "exclude":
        return item["analysis"]["decision"] == "exclude"
    if group in ("match", "unpriced", "remote"):
        return item["analysis"]["decision"] == "match"
    return True


_COMPACT_RESALE_KEYS = (
    "shipping_limit",
    "shipping_limit_after_costs",
    "break_even_resale",
    "break_even_purchase",
    "max_purchase",
    "profit",
    "bargain_profit",
    "net_savings",
)

_EMPTY_COMPARISON: dict[str, object] = {
    "count": 0,
    "median": None,
    "range": None,
    "discount_pct": None,
    "reason": "Сравнение рассчитывается только для подходящих лотов (decision=match)",
    "warnings": [],
}


def _sort_key(
    card: dict,
    target: dict,
    sort: str,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple:
    if sort == "price_asc":
        sortable = market.sortable_price(card, profile=profile)
        return (
            sortable is None,
            sortable if sortable is not None else float("inf"),
            -card["first_seen"],
            card["id"],
        )
    if sort == "price_desc":
        sortable = market.sortable_price(card, profile=profile)
        return (
            sortable is None,
            -(sortable if sortable is not None else 0),
            -card["first_seen"],
            card["id"],
        )
    if sort == "newest":
        return (-card["first_seen"], card["id"])
    if sort == "discount":
        discount = card["comparison"].get("discount_pct")
        return (
            discount is None,
            -(discount or 0),
            market.result_order(card, target, profile=profile),
        )
    return market.result_order(card, target, profile=profile)


def _annotate_sellers(
    cards: list[dict],
    sellers: dict[int, object],
    plan_seller_counts: Counter[object],
) -> None:
    first_by_seller: dict[object, int] = {}
    for card in cards:
        sid = sellers.get(card["id"])
        if sid is not None:
            first = first_by_seller.setdefault(sid, card["id"])
            if first != card["id"]:
                card["same_seller_as"] = first
            if plan_seller_counts[sid] > 1:
                card["same_seller_count"] = plan_seller_counts[sid]


def _unpriced_visible(
    item: dict, group: str, *, profile: MarketProfile = OLX_KZ_PROFILE
) -> bool:
    if not _visible(item, group):
        return False
    decision = item["analysis"]["decision"]
    if group in ("match", "remote"):
        return False
    if group == "unpriced":
        return decision == "match" and market.is_home_city_offer(item, profile)
    if group == "check":
        return decision == "check" or (
            decision == "match" and not market.is_home_city_offer(item, profile)
        )
    return True


def _cards(
    rows: list[dict],
    config: dict,
    group: str,
    allowed: set[int] | None,
    min_price: float | None = None,
    max_price: float | None = None,
    category_id: int | None = None,
    exclude_arranged: bool = False,
    sort: str = "default",
    include_unpriced: bool = False,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[list[dict], dict[str, int], int, int]:
    compare_keys = market.compare_keys(config)
    same_cat = bool((config.get("rules") or {}).get("compare_same_category"))
    peers: dict[tuple, list[dict]] = {}
    for item in rows:
        analysis = item["analysis"]
        if analysis["decision"] == "match" and not item["duplicate_of"]:
            peers.setdefault(
                _comparable_key(
                    analysis,
                    compare_keys,
                    offer_category_id(item) if same_cat else None,
                ),
                [],
            ).append(item)

    target = market.requested_facts(config)
    cards = []
    sellers = {}
    counts = {}
    pending = 0
    unpriced_excluded = 0
    for item in rows:
        if allowed is not None and item["id"] not in allowed:
            continue
        eff_price = market.sortable_price(item, profile=profile)
        cat_id = offer_category_id(item)
        if category_id is not None and cat_id != category_id:
            continue
        if exclude_arranged and profile.is_negotiable(item.get("price_type")):
            continue
        if eff_price is None:
            if not include_unpriced and (
                min_price is not None or max_price is not None
            ):
                unpriced_excluded += _unpriced_visible(item, group, profile=profile)
                continue
        elif (min_price is not None and eff_price < min_price) or (
            max_price is not None and eff_price > max_price
        ):
            continue
        analysis = item["analysis"]
        decision = analysis["decision"]
        if not item["hidden"]:
            counts[decision] = counts.get(decision, 0) + 1
            pending += _pending(item)
        if not _visible(item, group):
            continue
        comparison: dict = (
            market.quote(
                item,
                peers.get(
                    _comparable_key(
                        analysis,
                        compare_keys,
                        offer_category_id(item) if same_cat else None,
                    ),
                    [],
                ),
                config,
                profile=profile,
            )
            if decision == "match"
            else dict(_EMPTY_COMPARISON)
        )
        label, analysis = market.classify_offer(
            item, comparison, config, profile=profile
        )
        if group in ("match", "unpriced", "remote", "check") and group != label:
            continue
        card = _card(item, label, analysis, comparison)
        if item["seller_id"] is not None:
            sellers[item["id"]] = item["seller_id"]
        cards.append(card)

    plan_seller_counts = Counter(
        item["seller_id"]
        for item in rows
        if item["seller_id"] is not None and item["status"] not in market.UNAVAILABLE
    )
    if group == "pending" and sort == "default":
        cards = order_pending(cards, rows, config, target, profile=profile)
    else:
        cards.sort(key=lambda card: _sort_key(card, target, sort, profile=profile))
    _annotate_sellers(cards, sellers, plan_seller_counts)
    return cards, counts, pending, unpriced_excluded


def snapshot(
    db: Connection,
    plan_id: int,
    group: str,
    text: str,
    new_to_plan: int | None,
    now: float,
    min_price: float | None = None,
    max_price: float | None = None,
    category_id: int | None = None,
    exclude_arranged: bool = False,
    sort: str = "default",
    include_unpriced: bool = False,
    seen_ids: list[int] | None = None,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> dict:
    if new_to_plan == plan_id:
        raise ValueError("Specify a different plan for comparison")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ValueError("min_price must be <= max_price")
    # Load both plans under one read transaction without committing an outer tx.
    if not db.in_transaction:
        db.execute("begin")
    state = crawl.status(db, plan_id)
    plan = state["plan"]
    run = state["run"] or {}
    if run.get("revision") != plan["revision"]:
        run = {}
    allowed = None
    normalized_text = market.normalize(text)
    if normalized_text.strip():
        query = " AND ".join(
            '"' + s.replace('"', '""') + '"*' for s in normalized_text.split()
        )
        allowed = {
            r[0]
            for r in db.execute(
                "select rowid from search where search match ?", (query,)
            )
        }
    rows = list(pool(db, plan, profile=profile))
    overlap = None
    if new_to_plan is not None:
        novel, overlap = _difference(db, {item["id"] for item in rows}, new_to_plan)
        allowed = novel if allowed is None else allowed & novel

    cards, counts, pending, unpriced_excluded = _cards(
        rows,
        plan["config"],
        group,
        allowed,
        min_price=min_price,
        max_price=max_price,
        include_unpriced=include_unpriced,
        category_id=category_id,
        exclude_arranged=exclude_arranged,
        sort=sort,
        profile=profile,
    )
    seen_excluded = 0
    if seen_ids is not None:
        seen = set(seen_ids)
        filtered = [card for card in cards if card["id"] not in seen]
        seen_excluded = len(cards) - len(filtered)
        cards = filtered
    data = dict(
        source="local",
        snapshot=now,
        checked=plan["checked"],
        unpriced_excluded=unpriced_excluded,
        revision=plan["revision"],
        group=group,
        geography=profile.all_regions_label
        if plan["config"]["other_cities"]
        else profile.home_city_label,
        error=run.get("error"),
        unfinished_full=run.get("unfinished_full"),
        coverage=run.get("coverage"),
        remaining=len(run.get("todo", [])),
        gaps=run.get("gaps", []),
        overlap=overlap,
        visible_decisions=counts,
        pending_reviews=pending,
        categories_seen=state["categories_seen"],
        total=len(cards),
        items=cards,
    )
    if seen_ids is not None:
        data["seen_excluded"] = seen_excluded
    return data


def _find_reposts(
    db: Connection,
    plan_id: int,
    revision: int,
    offer_id: int,
    x: Mapping[str, Any],
    same_seller_rows: list[dict[str, Any]],
) -> tuple[int, list[dict[str, Any]]]:
    norm_title = market.norm_repost_title(x["title"])
    norm_desc = " ".join(market.normalize(x.get("description") or "").split())
    seen: set[int] = set()
    all_reposts: list[dict[str, Any]] = []

    def _add(row: Mapping[str, Any], basis: str) -> None:
        rid = row["id"]
        if rid not in seen:
            seen.add(rid)
            all_reposts.append(
                {
                    "id": rid,
                    "title": row["title"],
                    "url": row["url"],
                    "basis": basis,
                }
            )

    for row in same_seller_rows:
        if row["title"] == x["title"]:
            _add(row, "same seller and title")
        elif norm_title and market.norm_repost_title(row["title"] or "") == norm_title:
            _add(row, "same seller, normalized title")

    cross_rows = db.execute(
        """select o.id,
        json_extract(o.body,'$.title') title,
        json_extract(o.body,'$.url') url,
        json_extract(o.body,'$.description') description,
        json_extract(o.body,'$.price') price,
        json_extract(o.body,'$.city') city
        from items i join offers o on o.id=i.id
        where i.plan=? and i.scope=? and o.id!=?
        order by o.last_seen desc, o.id desc""",
        (plan_id, revision, offer_id),
    )
    for cand in cross_rows:
        if cand["id"] in seen:
            continue
        c_desc = " ".join(market.normalize(cand["description"] or "").split())
        if len(norm_desc) >= 80 and c_desc == norm_desc:
            _add(cand, "identical description, different seller")
        elif (
            norm_title
            and market.norm_repost_title(cand["title"] or "") == norm_title
            and x.get("price") not in (None, 0)
            and cand["price"] == x.get("price")
            and cand["city"] == x.get("city")
        ):
            _add(cand, "same title and price, different seller")
    return len(all_reposts), all_reposts[:OFFER_LIST_LIMIT]


def offer_detail(
    db: Connection,
    plan_id: int,
    offer_id: int,
    scenario: ResaleScenario | None = None,
    include_history: bool = False,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> OfferOut:
    if not db.in_transaction:
        db.execute("begin")
    plan = plan_row(db, plan_id)
    config = plan["config"]
    if scenario is not None:
        if config["mode"] != "resale":
            raise ValueError("Scenario requires a resale plan")
        config = {**config, **scenario.model_dump()}
    x = next(pool(db, plan, offer_id, profile=profile), None)
    if not x:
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

    def read(sql: str, *args: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in db.execute(sql, args)]

    history = read("select * from history where id=? order by version", offer_id)
    for h in history:
        h["body"] = json.loads(h["body"])

    same_seller_rows = read(
        """select id,json_extract(body,'$.title') title,json_extract(body,'$.url') url from offers
        where json_extract(body,'$.seller_id')=? and id!=?
        order by last_seen desc, id desc""",
        x["seller_id"],
        offer_id,
    )
    seller_total = len(same_seller_rows)
    seller = same_seller_rows[:OFFER_LIST_LIMIT]
    repost_total, reposts = _find_reposts(
        db, plan_id, plan["revision"], offer_id, x, same_seller_rows
    )

    reviews_total = db.execute(
        "select count(*) from reviews where id=? and plan=?",
        (offer_id, plan_id),
    ).fetchone()[0]
    reviews = read(
        "select * from reviews where id=? and plan=? order by at desc limit ?",
        offer_id,
        plan_id,
        OFFER_REVIEWS_LIMIT,
    )
    for r in reviews:
        r["result"] = json.loads(r["result"])

    updates_total = db.execute(
        "select count(*) from updates where id=?", (offer_id,)
    ).fetchone()[0]
    updates = read(
        "select * from updates where id=? order by rowid desc limit ?",
        offer_id,
        OFFER_LIST_LIMIT,
    )
    updates.reverse()

    photos = x.get("photos") or []
    photos_total = len(photos)
    x = {**x, "category_id": offer_category_id(x), "photos_total": photos_total}
    if photos_total > OFFER_LIST_LIMIT:
        x["photos"] = photos[:OFFER_LIST_LIMIT]

    end = next(
        (h["seen"] for h in history if h["body"]["status"] in market.UNAVAILABLE),
        None,
    )
    comparison = market.quote(
        x,
        (
            item
            for item in pool(db, plan, profile=profile)
            if item["analysis"]["decision"] == "match"
        ),
        config,
        allow_unverified_scenario=scenario is not None,
        profile=profile,
    )
    if len(comparison["examples"]) > OFFER_LIST_LIMIT:
        comparison["examples"] = comparison["examples"][:OFFER_LIST_LIMIT]
    payload: dict[str, Any] = dict(
        offer=x,
        revision=plan["revision"],
        history_count=len(history),
        reviews=reviews,
        reviews_total=reviews_total,
        comparison=comparison,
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


def offers_batch(
    db: Connection,
    plan_id: int,
    offer_ids: list[int],
    include_details: bool = True,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> OffersOut:
    unique_ids = list(dict.fromkeys(offer_ids))
    found: list[dict[str, Any]] = []
    missing: list[int] = []
    if not db.in_transaction:
        db.execute("begin")
    plan = plan_row(db, plan_id)
    config = plan["config"]
    scope_items = list(pool(db, plan, profile=profile))
    plan_seller_counts = Counter(
        item["seller_id"]
        for item in scope_items
        if item["seller_id"] is not None and item["status"] not in market.UNAVAILABLE
    )
    by_id = {item["id"]: item for item in scope_items}
    matches = [item for item in scope_items if item["analysis"]["decision"] == "match"]
    out_of_scope_ids = [oid for oid in unique_ids if oid not in by_id]
    if out_of_scope_ids:
        for item in pool(db, plan, offer_ids=out_of_scope_ids, profile=profile):
            by_id[item["id"]] = item
    for oid in unique_ids:
        x = by_id.get(oid)
        if not x:
            missing.append(oid)
            continue
        comparison = market.quote(x, matches, config, profile=profile)
        if len(comparison["examples"]) > 3:
            comparison["examples"] = comparison["examples"][:3]
        entry: dict[str, Any] = {
            "id": x["id"],
            "version": x["version"],
            "revision": plan["revision"],
            "title": x["title"],
            "price": x["price"],
            "currency": x["currency"],
            "price_type": x.get("price_type"),
            "city": x["city"],
            **_location_names(x),
            "url": x["url"],
            "category_id": offer_category_id(x),
            "seller_id": x.get("seller_id"),
            "seller_type": x.get("seller_type"),
            "photos_total": len(x.get("photos") or []),
            "review_state": x["review_state"],
            "in_scope": x["in_scope"],
            "pending_detail": x["pending_detail"],
            "missing": x["missing"],
            "analysis": x["analysis"],
            "comparison": comparison,
        }
        sid = x.get("seller_id")
        if sid is not None and plan_seller_counts[sid] > 1:
            entry["same_seller_count"] = plan_seller_counts[sid]
        if include_details:
            entry["description"] = x["description"]
            entry["params"] = x["params"]
        found.append(entry)
    return {"revision": plan["revision"], "offers": found, "missing": missing}


def _canonical_seen_ids(seen_ids: list[int] | None) -> list[int] | None:
    if seen_ids is None:
        return None
    if len(seen_ids) > SEEN_IDS_LIMIT:
        raise ValueError(f"seen_ids must contain at most {SEEN_IDS_LIMIT} IDs")
    if any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in seen_ids):
        raise ValueError("seen_ids must contain positive integer IDs")
    return sorted(set(seen_ids))


def _validate_view(view: str | None, compact: bool) -> None:
    if view not in (None, "brief"):
        raise ValueError("view must be brief or null")
    if view == "brief" and not compact:
        raise ValueError("view=brief cannot be combined with compact=false")


def results_page(
    db: Connection,
    plan_id: int,
    group: str = "all",
    text: str = "",
    limit: int | None = None,
    cursor: str | None = None,
    new_to_plan: int | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    category_id: int | None = None,
    exclude_arranged: bool = False,
    sort: str = "default",
    compact: bool = True,
    include_unpriced: bool = False,
    view: str | None = None,
    seen_ids: list[int] | None = None,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> ResultsOut:
    _validate_view(view, compact)
    seen_ids = _canonical_seen_ids(seen_ids)
    request_filters = dict(
        group=group,
        text=text,
        new_to_plan=new_to_plan,
        min_price=min_price,
        max_price=max_price,
        include_unpriced=include_unpriced,
        category_id=category_id,
        exclude_arranged=exclude_arranged,
        sort=sort,
        seen_ids=seen_ids,
    )
    has_filters = (
        group != "all"
        or text != ""
        or new_to_plan is not None
        or min_price is not None
        or include_unpriced
        or max_price is not None
        or category_id is not None
        or exclude_arranged
        or sort != "default"
        or seen_ids is not None
    )
    now = time.time()
    if cursor:
        token, _, offset = cursor.partition(":")
        if not offset.isdecimal() or len(offset) > 10:
            raise ValueError(
                "Expired or invalid view. Refresh results without cursor using the same filters."
            )
        start = int(offset)
        row = db.execute(
            "select body from views where token=? and plan=? and expires>?",
            (token, plan_id, now),
        ).fetchone()
        if not row:
            raise ValueError(
                "Expired or invalid view. Refresh results without cursor using the same filters."
            )
        data = json.loads(row[0])
        saved_filters = data.pop("filters", None)
        if isinstance(saved_filters, dict):
            saved_filters.setdefault("seen_ids", None)
        saved_view = data.get("_view")
        if view is not None and view != saved_view:
            raise ValueError(
                "Cursor view does not match the saved view. Refresh results without cursor."
            )
        view = saved_view
        _validate_view(view, compact)
        if has_filters and request_filters != saved_filters:
            saved = saved_filters if isinstance(saved_filters, dict) else {}
            diff = sorted(
                k for k in request_filters if request_filters[k] != saved.get(k)
            )
            fields = f" ({', '.join(diff)})" if diff else ""
            raise ValueError(
                f"Cursor filters do not match the saved view{fields}. "
                "Pass only plan_id and cursor (omit all filters), or call results without cursor."
            )
        if "unpriced_excluded" not in data or start >= data["total"]:
            raise ValueError(
                "Expired or invalid view. Refresh results without cursor using the same filters."
            )
        page_size = limit if limit is not None else data.get("page_size", 10)
    else:
        token = secrets.token_hex(12)
        start = 0
        page_size = limit or (BATCH if group == "pending" else 10)
        started_tx = not db.in_transaction
        data = snapshot(
            db,
            plan_id,
            group,
            text,
            new_to_plan,
            now,
            min_price=min_price,
            max_price=max_price,
            include_unpriced=include_unpriced,
            category_id=category_id,
            exclude_arranged=exclude_arranged,
            sort=sort,
            seen_ids=seen_ids,
            profile=profile,
        )
        data["_view"] = view
        data["page_size"] = page_size
        data["filters"] = request_filters
        if started_tx:
            db.commit()
            db.execute("begin immediate")
        db.execute("delete from views where expires<?", (now,))
        if data["total"] > page_size:
            db.execute(
                "insert into views values(?,?,?,?)",
                (token, plan_id, now + VIEW_TTL_SECONDS, dump(data)),
            )
        if started_tx:
            db.commit()
        data.pop("filters", None)
    data.pop("_view", None)
    data["checked_age_seconds"] = crawl.checked_age_seconds(data["checked"], now)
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
        if view == "brief":
            data["items"] = [_scan_card(card, profile=profile) for card in items]
        elif data["group"] == "pending":
            data["items"] = [brief(card, profile=profile) for card in items]
        else:
            data["items"] = [
                {
                    **card,
                    "comparison": {
                        k: v
                        for k, v in card["comparison"].items()
                        if not (k in _COMPACT_RESALE_KEYS and v is None)
                    },
                }
                if isinstance(card.get("comparison"), dict)
                else card
                for card in items
            ]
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
