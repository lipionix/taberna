"""Validate listings and persist history, search hits and alerts in one transaction."""

import json
from sqlite3 import Connection

from .db import dump, emit, one
from .market import (
    OLX_KZ_PROFILE,
    UNAVAILABLE,
    MarketProfile,
    apply_location,
    assess,
    market_price,
)
from .market.evidence import listing_sources
from .providers import MalformedListing, NormalizedListing


def _persist(
    db: Connection,
    p: int,
    obj: dict,
    run: int,
    source: str,
    seen: float,
    *,
    update_times: tuple[str | None, str | None] | None,
) -> bool:
    """Persist normalized listing state, history, search index, and alerts."""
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
    if update_times is not None:
        prev = db.execute(
            "select refresh,push from updates where id=? order by rowid desc limit 1",
            (i,),
        ).fetchone()
        if not prev or tuple(prev) != update_times:
            db.execute("insert into updates values(?,?,?,?)", (i, seen, *update_times))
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


def save(
    db: Connection,
    p: int,
    listing: NormalizedListing,
    run: int,
    source: str,
    seen: float,
) -> bool:
    """Return whether the listing joined the current plan revision."""
    return _persist(
        db,
        p,
        listing.offer,
        run,
        source,
        seen,
        update_times=(listing.refresh_time, listing.push_time),
    )


def mark_unavailable(
    db: Connection, p: int, offer_id: int, run: int, seen: float
) -> bool:
    """Mark an existing listing as unavailable without rewriting update timestamps."""
    current = one(db, "select * from offers where id=?", offer_id)
    obj = json.loads(current["body"])
    obj["status"] = "unavailable"
    return _persist(db, p, obj, run, "detail", seen, update_times=None)


__all__ = ["MalformedListing", "mark_unavailable", "save"]


def _alerts(
    db: Connection,
    obj: dict,
    before: dict,
    version: int,
    seen: float,
    new_plan: int | None,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> None:
    """One changed listing can affect several active searches."""
    i = obj["id"]
    changed = before != obj
    for row in db.execute(
        """select plans.id,config,exists(select 1 from reviews where reviews.plan=plans.id and reviews.id=items.id and reviews.revision=plans.revision) reviewed
            from plans join items on plans.id=items.plan
            where items.id=? and scope=plans.revision and state='active' and not baseline and not hidden""",
        (i,),
    ):
        pid = row["id"]
        first = pid == new_plan
        if not first and not changed:
            continue
        config = json.loads(row["config"])
        a = assess(
            dict(obj, first_seen=seen, last_seen=seen, version=version),
            config,
            profile=profile,
        )
        if row["reviewed"] and changed and a["decision"] != "exclude":
            a.update(
                decision="check",
                reason="Карточка изменилась",
                question="Повторно проверить характеристики",
            )
        apply_location(a, obj, config, profile=profile)
        previous = before.get("price")
        drop = (
            market_price(before, profile=profile) is not None
            and market_price(obj, profile=profile) is not None
            and obj["price"] < previous
        )
        if drop and not first:
            old = assess(before, config, profile=profile)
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
