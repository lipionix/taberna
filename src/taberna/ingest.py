"""Validate listings and persist history, search hits and alerts in one transaction."""

import json
from sqlite3 import Connection

from .db import dump, emit
from .market import UNAVAILABLE, apply_location, assess, market_price
from .market.evidence import listing_sources
from .source import MalformedResponse


class MalformedListing(MalformedResponse):
    """Isolated listing content error, raised before any writes."""


def normalize(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise MalformedResponse("Listing must be an object")
    try:
        i = raw["id"]
    except KeyError as exc:
        raise MalformedResponse("Missing listing ID") from exc
    if type(i) is not int or not 0 < i < 2**63:
        raise MalformedResponse("Invalid ID")
    if not raw.get("status") or not isinstance(raw.get("title"), str):
        raise MalformedListing("Missing listing fields")
    fields = "id title description url status category created_time offer_type"
    obj: dict = {k: raw.get(k) for k in fields.split()}
    obj.update(title=raw.get("title") or "", description=raw.get("description") or "")
    location = raw.get("location") or {}
    if not isinstance(location, dict) or not isinstance(
        location.get("city") or {}, dict
    ):
        raise MalformedResponse("Invalid city")
    city = location.get("city") or {}
    user = raw.get("user") or {}
    photos = raw.get("photos") or []
    if (
        not isinstance(user, dict)
        or not isinstance(photos, list)
        or not all(isinstance(x, dict) for x in photos)
    ):
        raise MalformedListing("Invalid seller or photos")
    obj.update(
        city=city.get("name") or "",
        city_id=city.get("id"),
        location={
            k: v for k, v in location.items() if k in ["region", "city", "district"]
        },
        seller_id=user.get("id"),
        photos=[
            {k: x.get(k) for k in ("id", "link", "width", "height")} for x in photos
        ],
    )
    for key in ("title", "description", "city", "url", "status", "created_time"):
        if obj[key] is not None and not isinstance(obj[key], str):
            raise MalformedListing("Invalid listing field")
    if obj["seller_id"] is not None and type(obj["seller_id"]) not in (int, str):
        raise MalformedListing("Invalid seller")
    for key in ("last_refresh_time", "pushup_time"):
        if raw.get(key) is not None and not isinstance(raw[key], str):
            raise MalformedResponse("Invalid listing timestamp")
    if obj["city_id"] is not None and type(obj["city_id"]) is not int:
        raise MalformedResponse("Invalid city")
    obj.update(_price_fields(raw))
    return obj


def _price_fields(raw: dict) -> dict:
    try:
        params = sorted(raw.get("params") or [], key=lambda x: x["key"])
        prices = [a["value"] for a in params if a["key"] == "price"]
    except (KeyError, TypeError) as exc:
        raise MalformedListing("Invalid params") from exc
    if len(prices) > 1:
        raise MalformedListing("Multiple price fields")
    price = prices[0] if prices and prices[0] is not None else {}
    if not isinstance(price, dict) or any(
        price.get(k) is not None and not isinstance(price[k], str)
        for k in ("currency", "type")
    ):
        raise MalformedListing("Invalid price fields")
    amount = price.get("value")
    if amount is not None and (
        type(amount) not in (float, int) or not 0 <= amount < 2**63
    ):
        raise MalformedListing("Invalid price")
    return dict(
        params=params,
        price=amount,
        currency=price.get("currency"),
        price_type=price.get("type"),
    )


def save(db: Connection, p: int, raw: dict, run: int, source: str, seen: float) -> bool:
    """Return whether the listing joined the current plan revision."""
    obj = normalize(raw)
    i = obj["id"]
    old = db.execute("select * from offers where id=?", (i,)).fetchone()
    before = json.loads(old["body"]) if old else {}
    changed = before != obj
    v = (old["version"] if old else 0) + changed
    if changed:
        body = dump(obj)
        db.execute("insert into history values(?,?,?,?)", (i, v, seen, body))
        db.execute(
            "insert or replace into search(rowid,content) values(?,?)",
            (i, " ".join(text for _, text in listing_sources(obj))),
        )
        db.execute(
            "insert or replace into offers values(?,?,?,?,?)",
            (i, v, old["first_seen"] if old else seen, seen, body),
        )
    else:
        db.execute("update offers set last_seen=? where id=?", (seen, i))
    times = (raw.get("last_refresh_time"), raw.get("pushup_time"))
    prev = db.execute(
        "select refresh,push from updates where id=? order by rowid desc limit 1", (i,)
    ).fetchone()
    if not prev or tuple(prev) != times:
        db.execute("insert into updates values(?,?,?,?)", (i, seen, *times))
    db.execute("insert or ignore into hits values(?,?,?,?)", (run, i, source, seen))
    revision = db.execute("select revision from plans where id=?", (p,)).fetchone()[0]
    new = db.execute(
        "insert or ignore into items(plan,id,first_seen,last_seen,scope) values(?,?,?,?,?)",
        (p, i, seen, seen, revision),
    ).rowcount
    if not new:
        new = db.execute(
            "update items set scope=? where plan=? and id=? and scope is not ?",
            (revision, p, i, revision),
        ).rowcount
    db.execute(
        "update items set last_seen=?,missing=NULL where plan=? and id=?", (seen, p, i)
    )
    if (changed or new) and obj["status"] not in UNAVAILABLE:
        _alerts(db, obj, before, v, seen, p if new else None)
    return bool(new)


def _alerts(
    db: Connection,
    obj: dict,
    before: dict,
    version: int,
    seen: float,
    new_plan: int | None,
) -> None:
    """One changed listing can affect several active searches."""
    i = obj["id"]
    changed = before != obj
    for row in db.execute(
        """select plans.id,config,exists(select 1 from reviews where reviews.plan=plans.id and reviews.id=items.id) reviewed
            from plans join items on plans.id=items.plan
            where items.id=? and scope=plans.revision and state='active' and not baseline and not hidden""",
        (i,),
    ):
        pid = row["id"]
        first = pid == new_plan
        if not first and not changed:
            continue
        config = json.loads(row["config"])
        a = assess(dict(obj, first_seen=seen, last_seen=seen, version=version), config)
        if row["reviewed"] and changed:
            a.update(
                decision="check",
                reason="Карточка изменилась",
                question="Повторно проверить характеристики",
            )
        apply_location(a, obj, config)
        previous = before.get("price")
        drop = (
            market_price(before) is not None
            and market_price(obj) is not None
            and obj["price"] < previous
        )
        if drop and not first:
            old = assess(before, config)
            drop = (
                not old["conflict"]
                and not a["conflict"]
                and old["unit"] == a["unit"]
                and old["facts"] == a["facts"]
            )
        kind = "new" if first else "drop" if drop else "edit"
        if (
            kind != "drop"
            and a["decision"] == "check"
            and not config.get("alert_checks", True)
        ):
            continue
        if kind not in config["alerts"] or a["decision"] == "exclude":
            continue
        emit(
            db,
            pid,
            kind,
            dict(
                title=obj["title"],
                url=obj["url"],
                city=obj["city"],
                old_price=None if first else previous,
                price=obj["price"],
                currency=obj["currency"],
                old_currency=None if first else before.get("currency"),
                unit=a["unit"],
                decision=a["decision"],
                reason=a["reason"],
                question=a["question"],
                seen=seen,
            ),
            i,
            version,
        )
