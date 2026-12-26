"""Local administration. No file management or daemon control via MCP."""

import json
import os
import shutil
import signal
import sqlite3
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .crawl import status, sync
from .db import SCHEMA, connect, emit, home, lock


def tick(restart=False):
    with connect() as db:
        ids = [r[0] for r in db.execute("select id from plans where state='active'")]
    for p in ids:
        with connect() as db:
            info = status(db, p)
            row = info["plan"]
            if row["state"] != "active":
                continue
            run = info["run"] or {}
            if run.get("revision") != row["revision"]:
                run = {}
            cfg = row["config"]
            last = row["checked"]
            now = time.time()
            elapsed = now - (run.get("ended") or 0)
            interrupted = run.get("error") not in (None, "request budget")
            gap = last and (restart or now - last > cfg["interval"] + 60 or interrupted)
            incomplete = run.get("todo") and run["revision"] == row["revision"]
            access = info.get("access", {})
            if access.get("blocked") or access.get("retry", 0) > now:
                continue
            if not restart and elapsed < (
                cfg["interval"] if interrupted else 10 if incomplete else 0
            ):
                continue
            if gap:
                latest = db.execute(
                    "select kind,at from events where plan=? order by seq desc limit 1",
                    (p,),
                ).fetchone()
                if not latest or latest["kind"] != "gap" or latest["at"] < last:
                    emit(
                        db,
                        p,
                        "gap",
                        {
                            "from": last,
                            "until": now,
                            "cause": "restart"
                            if restart
                            else run.get("error") or "sleep",
                        },
                    )
                    db.commit()
            if run.get("unfinished_full") and not row["baseline"]:
                # Interleave fresh polls with long reconciliations, always giving
                # the full pass at least one batch between fresh runs.
                latest = db.execute(
                    """select max(started) from runs where plan=? and revision=?""",
                    (p, row["revision"]),
                ).fetchone()[0]
                if run["mode"] == "full" and (gap or now - latest >= cfg["interval"]):
                    mode = "fresh"
                else:
                    mode = "resume"
            elif incomplete:
                mode = "resume"
            elif gap or not row["full"] or now - row["full"] >= cfg["full_interval"]:
                mode = "full"
            elif not last or now - last >= cfg["interval"]:
                mode = "fresh"
            else:
                continue
            try:
                state = sync(db, p, 8, mode, worker=True)
                err = state["run"]["error"] if state["run"] else None
                if err not in ("request budget", None):
                    print(
                        f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} plan {p}: incomplete; inspect status ({err})",
                        file=sys.stderr,
                    )
            except ValueError as e:
                if not str(e).startswith("Busy:"):
                    raise


def worker(once=False):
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


def checked(db):
    version = db.execute("pragma user_version").fetchone()[0]
    if db.execute("pragma quick_check").fetchone()[0] != "ok" or version not in (
        1,
        2,
        3,
    ):
        raise ValueError("Invalid backup")
    v3_indexes = {
        "offers_seller",
        "items_plan_scope",
        "runs_plan_rev_mode",
        "events_plan_seq",
    }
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
            if version < 3 and name in v3_indexes:
                continue
            row = db.execute(
                "select sql from sqlite_master where type='index' and name=?", (name,)
            ).fetchone()
            if not row or row[0] != sql:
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


def _backup(db, path):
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


def _restore(path):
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
                            "Текущая база повреждена и не перезаписана автоматически; сохраните или переместите её перед restore."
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


def command(action, arg):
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
