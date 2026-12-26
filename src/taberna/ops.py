"""Local administration. No file management or daemon control via MCP."""

import json
import logging
import os
import shutil
import signal
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .crawl import status, sync
from .db import (
    SCHEMA,
    SUPPORTED_VERSIONS,
    V3_INDEXES,
    connect,
    emit,
    home,
    lock,
    normalize_sql,
)

logger = logging.getLogger(__name__)


def _decide_tick(
    row: dict[str, Any],
    run: dict[str, Any],
    access: dict[str, Any],
    now: float,
    restart: bool,
    latest_run_started: float | None = None,
) -> tuple[str | None, bool, str]:
    """Pure scheduler decision: (mode_or_None, should_emit_gap, gap_cause)."""
    if row["state"] != "active":
        return None, False, ""
    if access.get("blocked") or access.get("retry", 0) > now:
        return None, False, ""
    cfg = row["config"]
    last = row["checked"]
    elapsed = now - (run.get("ended") or 0)
    interrupted = run.get("error") not in (None, "request budget")
    gap = bool(last and (restart or now - last > cfg["interval"] + 60 or interrupted))
    incomplete = bool(run.get("todo") and run.get("revision") == row["revision"])
    if not restart and elapsed < (
        cfg["interval"] if interrupted else 10 if incomplete else 0
    ):
        return None, False, ""
    cause = "restart" if restart else str(run.get("error") or "sleep")
    if incomplete and "detail" in run["todo"][0]:
        return "resume", gap, cause
    if run.get("unfinished_full") and not row["baseline"]:
        # Interleave fresh polls with long reconciliations, always giving
        # the full pass at least one batch between fresh runs.
        latest = latest_run_started or 0
        if run["mode"] == "full" and (gap or now - latest >= cfg["interval"]):
            return "fresh", gap, cause
        return "resume", gap, cause
    if incomplete:
        return "resume", gap, cause
    if gap or not row["full"] or now - row["full"] >= cfg["full_interval"]:
        return "full", gap, cause
    if not last or now - last >= cfg["interval"]:
        return "fresh", gap, cause
    return None, False, ""


def tick(restart: bool = False) -> None:
    with connect() as db:
        ids = [r[0] for r in db.execute("select id from plans where state='active'")]
    for p in ids:
        with connect() as db:
            info = status(db, p)
            row = info["plan"]
            run = info["run"] or {}
            if run.get("revision") != row["revision"]:
                run = {}
            now = time.time()
            latest_started: float | None = None
            if run.get("unfinished_full") and not row["baseline"]:
                latest_started = db.execute(
                    "select max(started) from runs where plan=? and revision=?",
                    (p, row["revision"]),
                ).fetchone()[0]
            mode, should_gap, cause = _decide_tick(
                row, run, info.get("access", {}), now, restart, latest_started
            )
            if mode is None:
                continue
            last = row["checked"]
            if should_gap and last:
                latest = db.execute(
                    "select kind,at from events where plan=? order by seq desc limit 1",
                    (p,),
                ).fetchone()
                if not latest or latest["kind"] != "gap" or latest["at"] < last:
                    emit(
                        db,
                        p,
                        "gap",
                        {"from": last, "until": now, "cause": cause},
                    )
                    db.commit()
            try:
                state = sync(db, p, 8, mode, worker=True)
                err = state["run"]["error"] if state["run"] else None
                if err not in ("request budget", None):
                    logger.warning(
                        "%s plan %d: incomplete; inspect status (%s)",
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        p,
                        err,
                    )
            except ValueError as e:
                if not str(e).startswith("Busy:"):
                    raise


def worker(once: bool = False) -> None:
    stop = threading.Event()

    def _stop(_signum, _frame):
        stop.set()

    with lock("daemon.lock"):
        old_term = signal.signal(signal.SIGTERM, _stop)
        old_int = signal.signal(signal.SIGINT, _stop)
        try:
            tick(True)
            while not once and not stop.wait(10):
                tick()
        finally:
            signal.signal(signal.SIGTERM, old_term)
            signal.signal(signal.SIGINT, old_int)


TABLES = [
    "plans",
    "offers",
    "history",
    "updates",
    "items",
    "reviews",
    "runs",
    "hits",
    "events",
]


def checked(db: sqlite3.Connection) -> None:
    version = db.execute("pragma user_version").fetchone()[0]
    if (
        db.execute("pragma quick_check").fetchone()[0] != "ok"
        or version not in SUPPORTED_VERSIONS
    ):
        raise ValueError("Invalid backup")
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.executescript(SCHEMA)
        for name in [*TABLES, "search", "views", "settings"]:
            columns = list(expected.execute(f"pragma table_info({name})"))
            if version == 1 and name == "items":
                columns = [col for col in columns if col[1] != "scope"]
            if [
                tuple(row) for row in db.execute(f"pragma table_info({name})")
            ] != columns:
                raise ValueError(f"Invalid backup schema: {name}")
        for name, sql in expected.execute(
            "select name,sql from sqlite_master where type='index' and sql is not null"
        ):
            if version < 3 and name in V3_INDEXES:
                continue
            row = db.execute(
                "select sql from sqlite_master where type='index' and name=?", (name,)
            ).fetchone()
            if not row or normalize_sql(row[0]) != normalize_sql(sql):
                raise ValueError(f"Invalid index: {name}")
    for table, fields in {
        "plans": ("config",),
        "offers": ("body",),
        "history": ("body",),
        "reviews": ("result",),
        "runs": ("todo", "segments"),
        "events": ("payload",),
    }.items():
        for field in fields:
            shape = "array" if field == "todo" else "object"
            if db.execute(
                f"""select 1 from {table} where
                case when json_valid({field}) then json_type({field}) end is not ? limit 1""",  # noqa: S608
                (shape,),
            ).fetchone():
                raise ValueError(f"Invalid JSON: {table}.{field}")


def _backup(db: sqlite3.Connection, path: Path) -> None:
    if not path.parent.exists():
        raise ValueError(f"Backup directory does not exist: {path.parent}")
    # Publish a complete, private snapshot. link() never replaces an existing file.
    with TemporaryDirectory(dir=path.parent) as root:
        snapshot = Path(root) / "snapshot.sqlite"
        with closing(sqlite3.connect(snapshot)) as dest:
            db.backup(dest)
            checked(dest)
            dest.execute("pragma journal_mode=delete")
        snapshot.chmod(0o600)
        os.link(snapshot, path)


def _restore(path: Path) -> None:
    target = home() / "data.sqlite"
    with lock("daemon.lock"), lock("database.lock"):
        if target.exists() and path.samefile(target):
            raise ValueError("Same database")
        with (
            TemporaryDirectory(dir=home()) as root,
            closing(sqlite3.connect(Path(root) / "restore.sqlite")) as staged,
            closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src,
        ):
            src.backup(staged)
            checked(staged)
            existing = target.exists() and target.stat().st_size > 0
            with closing(sqlite3.connect(target)) as db:
                if existing:
                    try:
                        checked(db)
                    except sqlite3.DatabaseError as exc:
                        raise ValueError(
                            "Current database is corrupted and was not overwritten automatically; back up or move it before restore."
                        ) from exc
                    _backup(db, home() / f"before-restore-{time.time_ns()}.sqlite")
                    # Restoring old data cannot shorten an active access restriction.
                    for key, value in db.execute(
                        "select key,value from settings where key in ('last','blocked','retry')"
                    ):
                        staged.execute(
                            """insert into settings values(?,?) on conflict(key)
                            do update set value=max(value, excluded.value)""",
                            (key, value),
                        )
                staged.execute("delete from views")
                staged.commit()
                staged.backup(db)
                checked(db)


def command(action: str, arg: str | Path | None) -> dict[str, Any]:
    if action == "worker":
        if arg not in (None, "once"):
            raise ValueError("worker [once]")
        worker(bool(arg))
        return {"ok": True}
    if action in ("restore", "backup"):
        if not arg:
            raise ValueError("Specify backup path")
        path = Path(arg).absolute()
        if action == "backup":
            with connect() as db:
                _backup(db, path)
        else:
            _restore(path)
        return {"ok": True, "path": str(path)}
    with connect() as db:
        checked(db)
        if action == "doctor":
            return dict(
                path=str(home()),
                bytes=sum(p.stat().st_size for p in home().glob("data.sqlite*")),
                journal=db.execute("pragma journal_mode").fetchone()[0],
                integrity="ok",
                fixture="TABERNA_FIXTURE" in os.environ,
                curl=shutil.which("curl"),
                access=dict(db.execute("select * from settings")),
                counts={
                    t: db.execute(f"select count(*) from {t}").fetchone()[0]  # noqa: S608
                    for t in TABLES
                },
            )
        db.execute("begin")
        export = {}
        for table in TABLES:
            export[table] = [
                dict(r)
                for r in db.execute(f"select * from {table}")  # noqa: S608
            ]
            for row in export[table]:
                for key in ("config", "body", "payload", "todo", "segments", "result"):
                    if key in row:
                        row[key] = json.loads(row[key])
        return export
