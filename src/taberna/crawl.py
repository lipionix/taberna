import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any

from .db import dump, emit, lock, plan_row
from .ingest import MalformedListing, mark_unavailable, save
from .market import UNAVAILABLE
from .providers import OLX_KZ, MalformedResponse, MarketplaceProvider
from .schemas import PlanSummary
from .source import Limited, fetch
from .types import PlanRow

FRESH_PAGE_LIMIT = 5
MAX_SEGMENT_FAILURES = 3


def task(filters: Mapping[str, Any]) -> dict[str, Any]:
    return dict(filters=dict(filters), offset=0, pages=0, stalled=0)


def new_run(
    db: sqlite3.Connection,
    plan: Mapping[str, Any],
    mode: str,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> int:
    todo = [task(f) for f in provider.scopes(plan["config"])]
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
    rid = db.execute(
        "insert into runs(plan,revision,started,mode,todo,segments) values(?,?,?,?,?,'{}')",
        (plan["id"], plan["revision"], time.time(), mode, dump(todo)),
    ).lastrowid
    if rid is None:
        raise RuntimeError("Failed to create run")
    return rid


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


def _scope_counts(
    db: sqlite3.Connection, plan_id: int, revision: int
) -> tuple[int, int, int]:
    placeholders = ",".join("?" for _ in UNAVAILABLE)
    row = db.execute(
        f"""select
            count(*) items_in_scope,
            coalesce(sum(case
                when i.hidden = 0
                 and r.id is null
                 and coalesce(json_extract(o.body, '$.status'), '') not in ({placeholders})
                then 1 else 0 end), 0) pending_reviews, count(*) filter(where i.favorite=1)
        from items i
        join offers o on o.id = i.id
        left join reviews r
          on r.plan = i.plan and r.id = i.id and r.revision = ? and r.version = o.version
        where i.plan = ? and i.scope = ?""",  # noqa: S608
        (*sorted(UNAVAILABLE), revision, plan_id, revision),
    ).fetchone()
    return int(row[0]), int(row[1]), int(row[2])


def checked_age_seconds(checked: float | None, now: float | None = None) -> int | None:
    if checked is None:
        return None
    return max(0, int((time.time() if now is None else now) - checked))


def _gaps(
    segments: dict, todo: list, *, provider: MarketplaceProvider = OLX_KZ
) -> list[str]:
    gaps = [k for k, s in segments.items() if s["state"] not in ("observed", "split")]
    for item in todo:
        key = task_key(item, provider=provider)
        if key not in segments:
            gaps.append(key)
    return gaps


def _latest_run(db: sqlite3.Connection, plan: PlanRow, run: int | None = None):
    return db.execute(
        """select * from runs where plan=? and ((? is null and revision=?) or id=?)
        order by coalesce(ended,started) desc, id desc limit 1""",
        (plan["id"], run, plan["revision"], run),
    ).fetchone()


def plan_summary(
    db: sqlite3.Connection,
    plan: PlanRow,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> PlanSummary:
    summary = PlanSummary(
        **plan,
        items_in_scope=0,
        pending_reviews=0,
        favorites_count=0,
        unfinished_full=None,
        gaps_count=0,
        checked_age_seconds=None,
    )
    if plan["state"] == "deleted":
        return summary
    (
        summary["items_in_scope"],
        summary["pending_reviews"],
        summary["favorites_count"],
    ) = _scope_counts(db, plan["id"], plan["revision"])
    summary["checked_age_seconds"] = checked_age_seconds(plan["checked"])
    summary["unfinished_full"] = unfinished_full(db, plan)
    if row := _latest_run(db, plan):
        summary["gaps_count"] = len(
            _gaps(
                json.loads(row["segments"]), json.loads(row["todo"]), provider=provider
            )
        )
    return summary


def status(
    db: sqlite3.Connection,
    p: int,
    run: int | None = None,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> dict[str, Any]:
    plan = plan_row(db, p)
    cats = categories_seen(db, p, plan["revision"])
    items_in_scope, pending_reviews, _ = _scope_counts(db, p, plan["revision"])
    row = _latest_run(db, plan, run)
    if not row:
        if run is not None:
            raise ValueError("Run not found for this plan")
        return dict(
            plan=plan,
            run=None,
            categories_seen=cats,
            checked_age_seconds=checked_age_seconds(plan["checked"]),
            items_in_scope=items_in_scope,
            pending_reviews=pending_reviews,
            access=dict(db.execute("select * from settings")),
        )
    r = dict(row)
    r["unfinished_full"] = unfinished_full(db, plan)
    for key in ("segments", "todo"):
        r[key] = json.loads(r[key])
    r["gaps"] = _gaps(r["segments"], r["todo"], provider=provider)
    # Detail refreshes are history, not independent search discoveries.
    states = {
        key: seg["state"]
        for key, seg in r["segments"].items()
        if not key.startswith("detail/")
    }
    for item in r["todo"]:
        if "detail" not in item:
            states.setdefault(task_key(item, provider=provider), "untried")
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
        checked_age_seconds=checked_age_seconds(plan["checked"]),
        items_in_scope=items_in_scope,
        pending_reviews=pending_reviews,
        access=dict(db.execute("select * from settings")),
    )


def task_key(t: Mapping[str, Any], *, provider: MarketplaceProvider = OLX_KZ) -> str:
    return (
        "detail/" + str(t["detail"])
        if "detail" in t
        else provider.segment_key(t["filters"])
    )


def task_from_segment(
    key: str, seg: Mapping[str, Any], *, provider: MarketplaceProvider = OLX_KZ
) -> dict[str, Any] | None:
    if key.startswith("detail/"):
        raw_id = key.partition("/")[2]
        return {"detail": int(raw_id)} if raw_id.isdecimal() else None
    filters = provider.parse_segment_key(key)
    if not filters:
        return None
    return {
        "filters": filters,
        "offset": int(seg.get("offset") or 0),
        "pages": 0,
        "stalled": 0,
    }


def _save_rows(
    db: sqlite3.Connection,
    p: int,
    run_id: int,
    key: str,
    rows: list[Any],
    now: float,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> tuple[int, int]:
    skipped = new = 0
    for index, raw in enumerate(rows):
        try:
            listing = provider.normalize_listing(raw)
            new += save(db, p, listing, run_id, key, now)
        except MalformedListing:
            # normalize_listing() failed before any writes. Conflicting copies of an ID
            # on one page must roll back together to preserve its known version.
            bad_id = provider.raw_listing_id(raw)
            if any(
                j != index and provider.raw_listing_id(row) == bad_id
                for j, row in enumerate(rows)
            ):
                raise
            skipped += 1
    if rows and skipped == len(rows):
        raise MalformedResponse("No valid listings")
    return skipped, new


def advance(
    db: sqlite3.Connection,
    p: int,
    r: dict[str, Any],
    t: dict[str, Any],
    page: dict[str, Any],
    seg: dict[str, Any],
    now: float,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> None:
    f = t["filters"]
    key = provider.segment_key(f)
    offset = t["offset"]
    pr = provider.parse_page(page, offset)
    rows = pr.raw_rows
    skipped, new = _save_rows(db, p, r["id"], key, rows, now, provider=provider)
    count = db.execute(
        "select count(*) from hits where run=? and segment=?", (r["id"], key)
    ).fetchone()[0]
    if skipped:
        seg["skipped_malformed"] = seg.get("skipped_malformed", 0) + skipped
        seg.setdefault("malformed_offset", offset)
    t["stalled"] = t["stalled"] + 1 if count == seg["unique"] else 0
    t["pages"] += 1
    seg.update(unique=count, last=now, reported=max(seg.get("reported", 0), pr.total))
    if (
        not pr.has_next
        and seg.get("skipped_malformed")
        and (not rows or (seg["reported"] and offset + pr.step >= seg["reported"]))
    ):
        seg.update(
            state="unresolved",
            reason="malformed listings",
            offset=seg["malformed_offset"],
        )
    elif not pr.has_next and (
        (not rows and (offset < provider.max_offset or count >= seg["reported"]))
        or (seg["reported"] > 0 and count >= seg["reported"])
    ):
        seg["state"] = "observed"
    elif r["mode"] == "fresh" and (
        t["pages"] >= FRESH_PAGE_LIMIT
        or (rows and not new and not skipped)
        or pr.next_offset <= offset
        or pr.next_offset > provider.max_offset
    ):
        seg.update(state="fresh only", offset=pr.next_offset)
    elif (
        pr.next_offset <= offset
        or t["stalled"] >= 2
        or pr.next_offset > provider.max_offset
    ):
        children, gap_reason = provider.split_segment(
            f, allow_bisect=pr.next_offset > provider.max_offset
        )
        seg.update(
            state="split" if children else "unresolved",
            offset=offset,
            reason="offset limit"
            if pr.next_offset > provider.max_offset
            else "no progress",
        )
        if children and gap_reason is not None:
            seg.update(state="unresolved", reason=gap_reason)
        r["todo"].extend(map(task, children))
    else:
        t["offset"] = pr.next_offset
        r["todo"].append(t)


def check_detail(
    db: sqlite3.Connection,
    p: int,
    r: dict[str, Any],
    i: int,
    page: dict[str, Any],
    now: float,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> None:
    raw = provider.extract_detail(page, i)
    if raw is None:
        mark_unavailable(db, p, i, r["id"], now)
    else:
        save(db, p, provider.normalize_listing(raw), r["id"], "detail", now)
    db.execute("update items set missing=? where plan=? and id=?", (now, p, i))


def _is_retryable_segment(seg: Mapping[str, Any], gap_reason: str | None) -> bool:
    return seg.get("state") == "unresolved" and (
        gap_reason is None or seg.get("reason") != gap_reason
    )


def _select_run(
    db: sqlite3.Connection,
    p: int,
    plan: Mapping[str, Any],
    mode: str,
    worker: bool,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> dict[str, Any]:
    previous = status(db, p, provider=provider)["run"]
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
                candidate = status(db, p, base[0], provider=provider)["run"]
                if candidate["mode"] == "retry" and candidate["todo"]:
                    return candidate
                if any(
                    _is_retryable_segment(s, provider.price_range_gap_reason)
                    for s in candidate["segments"].values()
                ):
                    previous = candidate
        elif previous["mode"] == "retry" and previous["todo"]:
            return previous
        retry_tasks = [
            job
            for key, seg in previous["segments"].items()
            if _is_retryable_segment(seg, provider.price_range_gap_reason)
            and (job := task_from_segment(key, seg, provider=provider)) is not None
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
        return status(db, p, rid, provider=provider)["run"]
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
                and all(
                    task_key(t, provider=provider) in previous["segments"]
                    for t in previous["todo"]
                )
            )
        )
    ):
        previous = status(db, p, previous["unfinished_full"], provider=provider)["run"]
    if (
        mode == "resume"
        and previous
        and previous["todo"]
        and previous["revision"] == plan["revision"]
        and (not plan["baseline"] or previous["mode"] == "full")
    ):
        return previous
    mode = "full" if mode == "resume" or plan["baseline"] else mode
    rid = new_run(db, plan, mode, provider=provider)
    db.commit()
    return status(db, p, rid, provider=provider)["run"]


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
        unavailable = sorted(UNAVAILABLE)
        placeholders = ",".join("?" for _ in unavailable)
        r["todo"] = [
            dict(detail=x[0])
            for x in db.execute(
                f"""select items.id from items join offers using(id)
            where plan=? and scope=? and items.last_seen <= ?
            and coalesce(json_extract(body,'$.status'), '') not in ({placeholders})
            and not exists(select 1 from hits where run=? and hits.id=items.id)""",  # noqa: S608
                (p, plan["revision"], r["started"], *unavailable, rid),
            )
        ]
        db.executemany(
            "update items set missing=? where plan=? and id=?",
            ((now, p, job["detail"]) for job in r["todo"]),
        )


def _handle_step_error(
    r: dict,
    seg: dict,
    t: dict,
    e: Exception,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> str:
    error = (
        str(e)
        if isinstance(e, (Limited, OSError))
        else f"Invalid {provider.display_name} response: " + type(e).__name__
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
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> None:
    if r["todo"]:
        return
    # Commit the final page, baseline transition and summary together.
    current = plan_row(db, p)
    if r["mode"] == "full" and current["revision"] == plan["revision"]:
        if current["baseline"] and current["state"] == "active":
            completed = status(db, p, rid, provider=provider)["run"]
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
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> dict[str, Any]:
    with lock("collector.lock"):
        plan = plan_row(db, p)
        if worker and plan["state"] != "active":
            return status(db, p, provider=provider)
        if plan["state"] == "deleted":
            raise ValueError("Deleted plan")
        r = _select_run(db, p, plan, mode, worker, provider=provider)
        rid = r["id"]
        if mode == "retry" and r["mode"] != "retry":
            return status(db, p, rid, provider=provider)
        r["error"] = None
        for attempt in range(budget):
            if not r["todo"]:
                break
            t = r["todo"].pop(0)
            detail = t.get("detail")
            seg = r["segments"].setdefault(
                task_key(t, provider=provider),
                dict(started=time.time(), requests=0, unique=0),
            )
            seg.pop("reason", None)
            seg.update(requests=seg["requests"] + 1, state="pending")
            r["requests"] += 1
            try:
                params = (
                    {}
                    if detail
                    else provider.build_search_params(t["filters"], t["offset"])
                )
                page = fetch(db, params, detail, provider=provider)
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
                    check_detail(db, p, r, detail, page, now, provider=provider)
                    seg.update(state="observed", unique=1, last=now)
                else:
                    advance(db, p, r, t, page, seg, now, provider=provider)
                    _queue_missing_details(db, p, plan, r, rid, now)
                seg.pop("failures", None)
                db.execute("update plans set checked=? where id=?", (now, p))
            except (Limited, OSError, MalformedResponse) as e:
                db.rollback()
                r["error"] = _handle_step_error(r, seg, t, e, provider=provider)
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
            _finish_run_if_done(db, p, plan, r, rid, provider=provider)
            db.commit()
            if progress is not None:
                label = f"detail/{detail}" if detail else f"page {attempt + 1}/{budget}"
                msg = f"{label}: {len(r['todo'])} queued"
                if r["error"]:
                    msg = f"{label}: error ({r['error']})"
                progress(attempt + 1, budget, msg)
            if r["error"]:
                break
        return status(db, p, rid, provider=provider)
