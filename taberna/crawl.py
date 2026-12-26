import json
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from .db import dump, emit, lock, one, plan_row, save
from .source import Limited, fetch


def scopes(config):
    for city in [1, None] if config["other_cities"] else [1]:
        base = {"city_id": city} if city else {}
        ranked = config.get("ranked", [])
        for i in range(
            max(len(config["queries"]), len(config["categories"]), len(ranked))
        ):
            if i < len(config["queries"]):
                yield dict(base, query=config["queries"][i])
            if i < len(ranked):
                filters = {k: v for k, v in ranked[i].items() if v is not None}
                yield dict(base, **filters, sort_by="relevance:desc")
            if i < len(config["categories"]):
                yield dict(base, category_id=config["categories"][i])


def split(filters):
    if "owner_type" not in filters:
        return [dict(filters, owner_type=t) for t in ("private", "business")]
    if "photos" not in filters:
        return [dict(filters, photos=t) for t in (0, 1)]
    lo, hi = "filter_float_price:from", "filter_float_price:to"
    if lo not in filters:
        return [
            {**filters, lo: a, hi: b}
            for a, b in [(0, 20000), (20000, 100000), (100000, 2_147_483_647)]
        ]
    return []


def task(filters):
    return dict(filters=filters, offset=0, pages=0, stalled=0)


def status(db, p, run=None):
    plan = plan_row(db, p)
    row = db.execute(
        "select * from runs where plan=? and (? is null or id=?) order by id desc limit 1",
        (p, run, run),
    ).fetchone()
    if not row:
        return dict(
            plan=plan, run=None, access=dict(db.execute("select * from settings"))
        )
    r = dict(row)
    for key in ("segments", "todo"):
        r[key] = json.loads(r[key])
    r["unique"] = db.execute(
        "select count(distinct id) from hits where run=?", (r["id"],)
    ).fetchone()[0]
    r["gaps"] = [k for k, s in r["segments"].items() if s["state"] != "observed"]
    return dict(plan=plan, run=r, access=dict(db.execute("select * from settings")))


def advance(db, p, r, t, page, seg, now):
    f = t["filters"]
    key = urlencode(f)
    rows = page["data"]
    if not isinstance(rows, list):
        raise ValueError("Malformed results")
    for raw in rows:
        save(db, p, raw, r["id"], key, now)
    count = db.execute(
        "select count(*) from hits where run=? and segment=?", (r["id"], key)
    ).fetchone()[0]
    t["stalled"] = t["stalled"] + 1 if count == seg["unique"] else 0
    t["pages"] += 1
    seg.update(unique=count, last=now)
    meta = page.get("metadata") or {}
    total = meta.get("visible_total_count") or meta.get("total_elements") or 0
    seg["reported"] = max(seg.get("reported", 0), total)
    link = ((page.get("links") or {}).get("next") or {}).get("href")
    offset = t["offset"]
    organic = (meta.get("source") or {}).get("organic")
    step = min(50, len(organic) if organic else len(rows)) or 50
    next_offset = (
        int(parse_qs(urlsplit(link).query)["offset"][0]) if link else offset + step
    )
    if not rows and not link and count >= seg["reported"]:
        seg["state"] = "observed"
    elif next_offset <= offset or t["stalled"] >= 2 or next_offset > 1000:
        children = split(f)
        seg.update(
            state="split" if children else "unresolved",
            offset=offset,
            reason="offset limit" if next_offset > 1000 else "no progress",
        )
        if children and "filter_float_price:from" in children[0]:
            seg.update(
                state="unresolved", reason="exchange or missing prices outside ranges"
            )
        r["todo"].extend(map(task, children))
    elif r["mode"] == "fresh" and t["pages"] >= 2:
        seg.update(state="fresh only", offset=next_offset)
    else:
        t["offset"] = next_offset
        r["todo"].append(t)


def check_detail(db, p, r, i, page, now):
    if page["data"] is None:
        current = one(db, "select * from offers where id=?", i)
        raw = json.loads(current["body"])
        raw.update(status="unavailable", user={"id": raw["seller_id"]})
    else:
        raw = page["data"]
    if raw["id"] != i:
        raise ValueError("Unexpected offer ID")
    save(db, p, raw, r["id"], "detail", now)
    db.execute("update items set missing=? where plan=? and id=?", (now, p, i))


def sync(db, p, budget=8, mode="resume", worker=False):
    with lock("collector.lock"):
        plan = plan_row(db, p)
        if plan["state"] == "deleted":
            raise ValueError("Deleted plan")
        cfg = plan["config"]
        previous = status(db, p)["run"]
        if (
            mode == "resume"
            and previous
            and previous["todo"]
            and previous["revision"] == plan["revision"]
            and (not plan["baseline"] or previous["mode"] == "full")
        ):
            r = previous
        else:
            mode = "full" if mode == "resume" or plan["baseline"] else mode
            todo = [task(f) for f in scopes(cfg)]
            rid = db.execute(
                "insert into runs(plan,revision,started,mode,todo,segments) values(?,?,?,?,?,'{}')",
                (p, plan["revision"], time.time(), mode, dump(todo)),
            ).lastrowid
            db.commit()
            r = status(db, p, rid)["run"]
        rid = r["id"]
        r["error"] = None
        for _ in range(budget):
            if not r["todo"]:
                break
            t = r["todo"].pop(0)
            detail = t.get("detail")
            key = "detail/" + str(detail) if detail else urlencode(t["filters"])
            seg = r["segments"].setdefault(
                key, dict(started=time.time(), requests=0, unique=0)
            )
            seg.pop("reason", None)
            seg.update(requests=seg["requests"] + 1, state="pending")
            r["requests"] += 1
            try:
                params = (
                    {}
                    if detail
                    else dict(
                        t["filters"],
                        limit=50,
                        offset=t["offset"],
                        sort_by=t["filters"].get("sort_by", "created_at:desc"),
                    )
                )
                if detail:
                    db.execute(
                        "update items set missing=coalesce(missing,?) where plan=? and id=?",
                        (time.time(), p, detail),
                    )
                    db.commit()
                page = fetch(db, params, detail)
                db.execute("BEGIN IMMEDIATE")
                live = plan_row(db, p)
                if (
                    live["revision"] != plan["revision"]
                    or live["state"] == "deleted"
                    or (worker and live["state"] != "active")
                ):
                    db.rollback()
                    r["todo"].insert(0, t)
                    r["error"] = "plan changed"
                    break
                now = time.time()
                if detail:
                    check_detail(db, p, r, detail, page, now)
                    seg.update(state="observed", unique=1, last=now)
                else:
                    advance(db, p, r, t, page, seg, now)
                    if (
                        not r["todo"]
                        and r["mode"] == "full"
                        and not plan["baseline"]
                        and all(
                            s["state"] == "observed" for s in r["segments"].values()
                        )
                    ):
                        r["todo"] = [
                            dict(detail=x[0])
                            for x in db.execute(
                                """select items.id from items join offers using(id)
                            where plan=? and json_extract(body,'$.status') is not 'unavailable'
                            and not exists(select 1 from hits where run=? and hits.id=items.id)""",
                                (p, rid),
                            )
                        ]
                db.execute("update plans set checked=? where id=?", (now, p))
            except (
                Limited,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                AttributeError,
                OverflowError,
            ) as e:
                db.rollback()
                r["todo"].insert(0, t)
                r["error"] = (
                    str(e)
                    if isinstance(e, (Limited, OSError))
                    else "Invalid OLX response: " + type(e).__name__
                )
                seg.update(state="error", last=time.time(), reason=r["error"])
            db.execute(
                "update runs set requests=?,todo=?,segments=?,error=?,ended=? where id=?",
                (
                    r["requests"],
                    dump(r["todo"]),
                    dump(r["segments"]),
                    r["error"],
                    time.time(),
                    rid,
                ),
            )
            db.commit()
            if r["error"]:
                break
        with db:
            db.execute("BEGIN IMMEDIATE")
            if r["todo"]:
                error = r["error"] or "request budget"
                db.execute("update runs set error=? where id=?", (error, rid))
            elif (
                r["mode"] == "full" and plan_row(db, p)["revision"] == plan["revision"]
            ):
                current = plan_row(db, p)
                if current["baseline"] and current["state"] == "active":
                    emit(
                        db,
                        p,
                        "summary",
                        dict(
                            run=rid,
                            unique=status(db, p, rid)["run"]["unique"],
                            open="results",
                        ),
                    )
                db.execute(
                    "update plans set full=?,baseline=0 where id=?", (time.time(), p)
                )
        return status(db, p, rid)
