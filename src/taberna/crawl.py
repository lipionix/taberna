import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from .db import dump, emit, lock, one, plan_row
from .ingest import MalformedListing, save
from .source import Limited, MalformedResponse, fetch

PAGE_LIMIT = 50
MAX_OFFSET = 1000
FRESH_PAGE_LIMIT = 5
PAGE_OVERLAP = 5
MAX_SEGMENT_FAILURES = 3
PRICE_RANGE_GAP = "exchange or missing prices outside ranges"


def _scopes(config):
    cities = [1, None] if config["other_cities"] else [1]
    ranked = config.get("ranked", [])
    for i in range(max(len(config["queries"]), len(config["categories"]), len(ranked))):
        if i < len(config["queries"]):
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, query=config["queries"][i])
        if i < len(ranked):
            filters = {k: v for k, v in ranked[i].items() if v is not None}
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, **filters, sort_by="relevance:desc")
        if i < len(config["categories"]):
            for city in cities:
                base = {"city_id": city} if city else {}
                yield dict(base, category_id=config["categories"][i])


def scopes(config):
    seen = set()
    for filters in _scopes(config):
        key = urlencode(filters)
        if key not in seen:
            seen.add(key)
            yield filters


def split(filters, allow_bisect=True):
    if "owner_type" not in filters:
        return [dict(filters, owner_type=t) for t in ("private", "business")]
    if "photos" not in filters:
        return [dict(filters, photos=t) for t in (0, 1)]
    lo, hi = "filter_float_price:from", "filter_float_price:to"
    if lo not in filters:
        return [
            {**filters, lo: a, hi: b}
            for a, b in [
                (0, 50000),
                (50000, 150000),
                (150000, 400000),
                (400000, 1000000),
                (1_000_000, 3_000_000),
                (3_000_000, 10_000_000),
                (10_000_000, 2_147_483_647),
            ]
        ]
    start, end = filters[lo], filters[hi]
    if allow_bisect and end < 2_147_483_647 and end - start > 10000:
        mid = (start + end) // 2
        return [
            {**filters, lo: start, hi: mid},
            {**filters, lo: mid, hi: end},
        ]
    return []


def task(filters):
    return dict(filters=filters, offset=0, pages=0, stalled=0)


def new_run(db, plan, mode):
    todo = [task(f) for f in scopes(plan["config"])]
    # Repeated short polls must not spend every budget on the same prefix.
    # Rotate only new fresh runs. Resume keeps the saved FIFO exactly.
    if mode == "fresh" and len(todo) > 1:
        last = db.execute(
            """select todo from runs where plan=? and revision=? and mode='fresh'
               order by id desc limit 1""",
            (plan["id"], plan["revision"]),
        ).fetchone()
        if last:
            untried = next((t for t in json.loads(last[0]) if not t["pages"]), None)
            if untried:
                start = next(
                    (
                        j
                        for j, t in enumerate(todo)
                        if t["filters"] == untried["filters"]
                    ),
                    0,
                )
                todo = todo[start:] + todo[:start]
    return db.execute(
        "insert into runs(plan,revision,started,mode,todo,segments) values(?,?,?,?,?,'{}')",
        (plan["id"], plan["revision"], time.time(), mode, dump(todo)),
    ).lastrowid


def unfinished_full(db, plan):
    row = db.execute(
        """select id,todo from runs where plan=? and revision=? and mode='full'
        order by id desc limit 1""",
        (plan["id"], plan["revision"]),
    ).fetchone()
    return row["id"] if row and row["todo"] != "[]" else None


def categories_seen(db, plan_id: int, revision: int, limit: int = 5) -> list[dict]:
    rows = db.execute(
        """select json_extract(offers.body,'$.category.id') as cat, count(*) as n
        from items join offers using(id)
        where items.plan=? and items.scope=? and cat is not null
        group by cat
        order by n desc, cat asc
        limit ?""",
        (plan_id, revision, limit),
    ).fetchall()
    return [{"category_id": r[0], "count": r[1]} for r in rows]


def status(db: sqlite3.Connection, p: int, run: int | None = None) -> dict[str, Any]:
    plan = plan_row(db, p)
    cats = categories_seen(db, p, plan["revision"])
    row = db.execute(
        """select * from runs where plan=? and ((? is null and revision=?) or id=?)
        order by coalesce(ended,started) desc, id desc limit 1""",
        (p, run, plan["revision"], run),
    ).fetchone()
    if not row:
        if run is not None:
            raise ValueError("Run not found for this plan")
        return dict(
            plan=plan,
            run=None,
            categories_seen=cats,
            access=dict(db.execute("select * from settings")),
        )
    r = dict(row)
    r["unfinished_full"] = unfinished_full(db, plan)
    for key in ("segments", "todo"):
        r[key] = json.loads(r[key])
    r["gaps"] = [
        k for k, s in r["segments"].items() if s["state"] not in ("observed", "split")
    ]
    for item in r["todo"]:
        key = task_key(item)
        if key not in r["segments"]:
            r["gaps"].append(key)
    # Detail refreshes are history, not independent search discoveries.
    states = {
        key: seg["state"]
        for key, seg in r["segments"].items()
        if not key.startswith("detail/")
    }
    for item in r["todo"]:
        if "detail" not in item:
            states.setdefault(task_key(item), "untried")
    counts = db.execute(
        """with found as (
            select id, count(*) filter(where segment!='detail') n,
                   min(segment) filter(where segment!='detail') segment
            from hits where run=? group by id
        )
        select n, case when n=1 then segment end, count(*) from found group by 1,2""",
        (r["id"],),
    ).fetchall()
    r["unique"] = sum(count for _, _, count in counts)
    exclusive = {key: count for n, key, count in counts if n == 1}
    r["coverage"] = dict(
        run_id=r["id"],
        mode=r["mode"],
        requests=r["requests"],
        search_ids=sum(count for n, _, count in counts if n),
        single_segment_ids=sum(exclusive.values()),
        exclusive_by_segment=exclusive,
        segment_states=dict(Counter(states.values())),
    )
    return dict(
        plan=plan,
        run=r,
        categories_seen=cats,
        access=dict(db.execute("select * from settings")),
    )


_INT_FILTER_KEYS = {
    "city_id",
    "category_id",
    "photos",
    "filter_float_price:from",
    "filter_float_price:to",
}


def task_key(t):
    return "detail/" + str(t["detail"]) if "detail" in t else urlencode(t["filters"])


def task_from_segment(key: str, seg: dict) -> dict | None:
    if key.startswith("detail/"):
        raw_id = key.partition("/")[2]
        return {"detail": int(raw_id)} if raw_id.isdecimal() else None
    parsed = parse_qs(key, keep_blank_values=False)
    if not parsed:
        return None
    filters: dict[str, int | str] = {}
    for k, vals in parsed.items():
        v = vals[0]
        filters[k] = int(v) if k in _INT_FILTER_KEYS and v.isdecimal() else v
    return {
        "filters": filters,
        "offset": int(seg.get("offset") or 0),
        "pages": 0,
        "stalled": 0,
    }


def _save_rows(db, p, run_id, key, rows, now) -> tuple[int, int]:
    skipped = new = 0
    for index, raw in enumerate(rows):
        try:
            new += save(db, p, raw, run_id, key, now)
        except MalformedListing:
            # normalize() failed before any writes. Conflicting copies of an ID
            # on one page must roll back together to preserve its known version.
            if any(
                j != index and isinstance(row, dict) and row.get("id") == raw["id"]
                for j, row in enumerate(rows)
            ):
                raise
            skipped += 1
    if rows and skipped == len(rows):
        raise MalformedResponse("No valid listings")
    return skipped, new


def _pagination(page, offset, row_count):
    meta = page.get("metadata") or {}
    if not isinstance(meta, dict):
        raise MalformedResponse("Invalid metadata")
    total = 0
    for field in ("visible_total_count", "total_elements"):
        reported = meta.get(field)
        if reported is None:
            continue
        if type(reported) is not int or reported < 0:
            raise MalformedResponse("Invalid count")
        total = max(total, reported)
    links = page.get("links") or {}
    if not isinstance(links, dict) or not isinstance(links.get("next") or {}, dict):
        raise MalformedResponse("Invalid links")
    link = (links.get("next") or {}).get("href")
    source = meta.get("source") or {}
    if not isinstance(source, dict):
        raise MalformedResponse("Invalid source")
    organic = source.get("organic")
    if organic is not None and not isinstance(organic, list):
        raise MalformedResponse("Invalid organic positions")
    step = min(PAGE_LIMIT, len(organic) if organic else row_count) or PAGE_LIMIT
    if link:
        if not isinstance(link, str):
            raise MalformedResponse("Invalid next link")
        try:
            next_offset = int(parse_qs(urlsplit(link).query)["offset"][0])
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise MalformedResponse("Invalid next link") from exc
    else:
        # Small tails need to advance past the last result even without totals.
        next_offset = offset + (step - PAGE_OVERLAP if step > PAGE_OVERLAP else step)
    return total, bool(link), step, next_offset


def advance(db, p, r, t, page, seg, now):
    f = t["filters"]
    key = urlencode(f)
    rows = page.get("data")
    if not isinstance(rows, list):
        raise MalformedResponse("Malformed results")
    offset = t["offset"]
    total, link, step, next_offset = _pagination(page, offset, len(rows))
    skipped, new = _save_rows(db, p, r["id"], key, rows, now)
    count = db.execute(
        "select count(*) from hits where run=? and segment=?", (r["id"], key)
    ).fetchone()[0]
    if skipped:
        seg["skipped_malformed"] = seg.get("skipped_malformed", 0) + skipped
        seg.setdefault("malformed_offset", offset)
    t["stalled"] = t["stalled"] + 1 if count == seg["unique"] else 0
    t["pages"] += 1
    seg.update(unique=count, last=now, reported=max(seg.get("reported", 0), total))
    if (
        not link
        and seg.get("skipped_malformed")
        and (not rows or (seg["reported"] and offset + step >= seg["reported"]))
    ):
        seg.update(
            state="unresolved",
            reason="malformed listings",
            offset=seg["malformed_offset"],
        )
    elif not link and (
        (not rows and (offset < MAX_OFFSET or count >= seg["reported"]))
        or (seg["reported"] > 0 and count >= seg["reported"])
    ):
        seg["state"] = "observed"
    elif r["mode"] == "fresh" and (
        t["pages"] >= FRESH_PAGE_LIMIT
        or (rows and not new and not skipped)
        or next_offset <= offset
        or next_offset > MAX_OFFSET
    ):
        seg.update(state="fresh only", offset=next_offset)
    elif next_offset <= offset or t["stalled"] >= 2 or next_offset > MAX_OFFSET:
        children = split(f, allow_bisect=next_offset > MAX_OFFSET)
        seg.update(
            state="split" if children else "unresolved",
            offset=offset,
            reason="offset limit" if next_offset > MAX_OFFSET else "no progress",
        )
        if (
            children
            and "filter_float_price:from" not in f
            and "filter_float_price:from" in children[0]
        ):
            seg.update(state="unresolved", reason=PRICE_RANGE_GAP)
        r["todo"].extend(map(task, children))
    else:
        t["offset"] = next_offset
        r["todo"].append(t)


def check_detail(db, p, r, i, page, now):
    if page["data"] is None:
        current = one(db, "select * from offers where id=?", i)
        raw = json.loads(current["body"])
        raw.update(status="unavailable", user={"id": raw["seller_id"]})
        times = db.execute(
            "select refresh,push from updates where id=? order by rowid desc limit 1",
            (i,),
        ).fetchone()
        if times:
            raw.update(last_refresh_time=times[0], pushup_time=times[1])
    else:
        raw = page["data"]
    if not isinstance(raw, dict) or raw.get("id") != i:
        raise MalformedResponse("Unexpected offer ID")
    save(db, p, raw, r["id"], "detail", now)
    db.execute("update items set missing=? where plan=? and id=?", (now, p, i))


def _select_run(
    db: sqlite3.Connection, p: int, plan: Mapping[str, Any], mode: str, worker: bool
) -> dict[str, Any]:
    previous = status(db, p)["run"]
    if mode == "retry":
        if not previous or previous["revision"] != plan["revision"]:
            raise ValueError("No run found for current revision")
        # A completed retry supersedes earlier gaps. Fresh polls do not.
        if previous["mode"] == "fresh":
            base = db.execute(
                """select id from runs where plan=? and revision=? and mode in ('full','retry')
                   order by id desc limit 1""",
                (p, plan["revision"]),
            ).fetchone()
            if base:
                candidate = status(db, p, base[0])["run"]
                if candidate["mode"] == "retry" and candidate["todo"]:
                    return candidate
                if any(
                    s["state"] == "unresolved" and s.get("reason") != PRICE_RANGE_GAP
                    for s in candidate["segments"].values()
                ):
                    previous = candidate
        elif previous["mode"] == "retry" and previous["todo"]:
            return previous
        retry_tasks = [
            job
            for key, seg in previous["segments"].items()
            if seg.get("state") == "unresolved"
            and seg.get("reason") != PRICE_RANGE_GAP
            and (job := task_from_segment(key, seg)) is not None
        ]
        if not retry_tasks:
            return previous
        rid = db.execute(
            "insert into runs(plan,revision,started,mode,todo,segments) values(?,?,?,?,?,'{}')",
            (
                p,
                plan["revision"],
                time.time(),
                "retry",
                dump(sorted(retry_tasks, key=lambda job: "detail" not in job)),
            ),
        ).lastrowid
        db.commit()
        return status(db, p, rid)["run"]
    if (
        mode == "resume"
        and previous
        and previous["unfinished_full"]
        and (
            not previous["todo"]
            or (
                worker
                and previous["mode"] == "fresh"
                and previous["error"] not in (None, "request budget")
                and all(task_key(t) in previous["segments"] for t in previous["todo"])
            )
        )
    ):
        previous = status(db, p, previous["unfinished_full"])["run"]
    if (
        mode == "resume"
        and previous
        and previous["todo"]
        and previous["revision"] == plan["revision"]
        and (not plan["baseline"] or previous["mode"] == "full")
    ):
        return previous
    mode = "full" if mode == "resume" or plan["baseline"] else mode
    rid = new_run(db, plan, mode)
    db.commit()
    return status(db, p, rid)["run"]


def _queue_missing_details(
    db: sqlite3.Connection,
    p: int,
    plan: Mapping[str, Any],
    r: dict[str, Any],
    rid: int,
    now: float,
) -> None:
    if (
        not r["todo"]
        and r["mode"] == "full"
        and all(s["state"] in ("observed", "split") for s in r["segments"].values())
    ):
        r["todo"] = [
            dict(detail=x[0])
            for x in db.execute(
                """select items.id from items join offers using(id)
            where plan=? and scope=? and items.last_seen <= ? and json_extract(body,'$.status') is not 'unavailable'
            and not exists(select 1 from hits where run=? and hits.id=items.id)""",
                (p, plan["revision"], r["started"], rid),
            )
        ]
        db.executemany(
            "update items set missing=? where plan=? and id=?",
            ((now, p, job["detail"]) for job in r["todo"]),
        )


def _handle_step_error(r: dict, seg: dict, t: dict, e: Exception) -> str:
    error = (
        str(e)
        if isinstance(e, (Limited, OSError))
        else "Invalid OLX response: " + type(e).__name__
    )
    seg.update(state="error", last=time.time(), reason=error)
    if isinstance(e, Limited):
        r["todo"].insert(0, t)
        return error
    # Do not let one bad page prevent a watch from ever starting.
    # During a complete outage keep the baseline pending.
    seg["failures"] = seg.get("failures", 0) + 1
    if seg["failures"] >= MAX_SEGMENT_FAILURES and (
        "detail" in t
        or any(s.get("reported") is not None for s in r["segments"].values())
    ):
        seg.update(state="unresolved", offset=t.get("offset"))
    else:
        r["todo"].append(t)
    return error


def _finish_run_if_done(
    db: sqlite3.Connection,
    p: int,
    plan: Mapping[str, Any],
    r: dict[str, Any],
    rid: int,
) -> None:
    if r["todo"]:
        return
    # Commit the final page, baseline transition and summary together.
    current = plan_row(db, p)
    if r["mode"] == "full" and current["revision"] == plan["revision"]:
        if current["baseline"] and current["state"] == "active":
            completed = status(db, p, rid)["run"]
            emit(
                db,
                p,
                "summary",
                dict(
                    run=rid,
                    unique=completed["coverage"]["search_ids"],
                    gaps=completed["gaps"],
                    open="results",
                ),
            )
        if current["state"] in ("once", "active"):
            db.execute(
                "update plans set full=?,baseline=0 where id=?",
                (time.time(), p),
            )


def sync(
    db: sqlite3.Connection,
    p: int,
    budget: int = 8,
    mode: str = "resume",
    worker: bool = False,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    with lock("collector.lock"):
        plan = plan_row(db, p)
        if worker and plan["state"] != "active":
            return status(db, p)
        if plan["state"] == "deleted":
            raise ValueError("Deleted plan")
        r = _select_run(db, p, plan, mode, worker)
        rid = r["id"]
        if mode == "retry" and r["mode"] != "retry":
            return status(db, p, rid)
        r["error"] = None
        for attempt in range(budget):
            if not r["todo"]:
                break
            t = r["todo"].pop(0)
            detail = t.get("detail")
            seg = r["segments"].setdefault(
                task_key(t), dict(started=time.time(), requests=0, unique=0)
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
                        limit=PAGE_LIMIT,
                        offset=t["offset"],
                        sort_by=t["filters"].get("sort_by", "created_at:desc"),
                    )
                )
                page = fetch(db, params, detail)
                db.execute("BEGIN IMMEDIATE")
                live = plan_row(db, p)
                if (
                    live["revision"] != plan["revision"]
                    or (unfinished_full(db, live) or 0) > rid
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
                    _queue_missing_details(db, p, plan, r, rid, now)
                seg.pop("failures", None)
                db.execute("update plans set checked=? where id=?", (now, p))
            except (Limited, OSError, MalformedResponse) as e:
                db.rollback()
                r["error"] = _handle_step_error(r, seg, t, e)
            if r["todo"] and not r["error"] and attempt == budget - 1:
                r["error"] = "request budget"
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
            _finish_run_if_done(db, p, plan, r, rid)
            db.commit()
            if progress is not None:
                label = f"detail/{detail}" if detail else f"page {attempt + 1}/{budget}"
                msg = f"{label}: {len(r['todo'])} queued"
                if r["error"]:
                    msg = f"{label}: error ({r['error']})"
                progress(attempt + 1, budget, msg)
            if r["error"]:
                break
        return status(db, p, rid)
