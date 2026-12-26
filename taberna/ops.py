"""Local administration. No file management or daemon control via MCP."""

import json
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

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
                if state["run"] and state["run"]["error"] not in (
                    "request budget",
                    None,
                ):
                    print(f"plan {p}: incomplete; inspect status", file=sys.stderr)
            except ValueError as e:
                if not str(e).startswith("Busy:"):
                    raise


def worker(once=False):
    with lock("daemon.lock"):
        tick(True)
        while not once:
            time.sleep(10)
            tick()


TABLES = "plans offers history updates items reviews runs hits events".split()


def checked(db):
    if db.execute("pragma quick_check").fetchone()[0] != "ok" or db.execute(
        "pragma user_version"
    ).fetchone()[0] not in (1, 2):
        raise ValueError("Invalid backup")
    version = db.execute("pragma user_version").fetchone()[0]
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
        for (name,) in expected.execute(
            "select name from sqlite_master where type='index' and sql is not null"
        ):
            if not db.execute(
                "select 1 from sqlite_master where type='index' and name=?", (name,)
            ).fetchone():
                raise ValueError(f"Missing index: {name}")


def command(action, arg):
    if action == "worker":
        if arg not in (None, "once"):
            raise ValueError("worker [once]")
        worker(bool(arg))
        return {"ok": True}
    if action in ("restore", "backup"):
        if not arg:
            raise ValueError("Specify backup path")
        path = Path(arg).resolve()
        if action == "backup":
            with (
                connect() as db,
                path.open("xb"),
                closing(sqlite3.connect(path)) as dest,
            ):
                db.backup(dest)
                checked(dest)
        else:
            if path == home().resolve() / "data.sqlite":
                raise ValueError("Same database")
            with (
                lock("daemon.lock"),
                lock("database.lock"),
                closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src,
            ):
                checked(src)
                target = home() / "data.sqlite"
                with closing(sqlite3.connect(target)) as db:
                    if db.execute("pragma user_version").fetchone()[0]:
                        checked(db)
                        copy = home() / f"before-restore-{time.time_ns()}.sqlite"
                        with closing(sqlite3.connect(copy)) as previous:
                            db.backup(previous)
                    src.backup(db)
                    checked(db)
        return {"ok": True, "path": str(path)}
    with connect() as db:
        checked(db)
        if action == "doctor":
            return dict(
                path=str(home()),
                bytes=sum(p.stat().st_size for p in home().glob("data.sqlite*")),
                journal=db.execute("pragma journal_mode").fetchone()[0],
                integrity="ok",
                fixture=bool(os.getenv("TABERNA_FIXTURE")),
                curl=shutil.which("curl"),
                access=dict(db.execute("select * from settings")),
                counts={
                    t: db.execute(f"select count(*) from {t}").fetchone()[0]
                    for t in TABLES
                },
            )
        db.execute("begin")
        export = {}
        for table in TABLES:
            export[table] = [dict(r) for r in db.execute(f"select * from {table}")]
            for row in export[table]:
                for key in ("config", "body", "payload", "todo", "segments", "result"):
                    if key in row:
                        row[key] = json.loads(row[key])
        return export
