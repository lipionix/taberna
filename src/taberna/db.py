"""One private SQLite store. Times are UTC Unix seconds."""

import fcntl
import json
import os
import sqlite3
import time
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, cast

from .types import AccessState, PlanRow

SCHEMA_VERSION = 3
SUPPORTED_VERSIONS = (1, 2, 3)
V3_INDEXES = (
    "offers_seller",
    "items_plan_scope",
    "runs_plan_rev_mode",
    "events_plan_seq",
)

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

JSON_COLUMNS: dict[str, tuple[str, ...]] = {
    "plans": ("config",),
    "offers": ("body",),
    "history": ("body",),
    "reviews": ("result",),
    "runs": ("todo", "segments"),
    "events": ("payload",),
}

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, config TEXT, revision INTEGER DEFAULT 1,
 state TEXT DEFAULT 'once', baseline INTEGER DEFAULT 1, checked REAL, full REAL, paused REAL);
CREATE TABLE IF NOT EXISTS offers(id INTEGER PRIMARY KEY, version INTEGER, first_seen REAL, last_seen REAL, body TEXT);
CREATE INDEX IF NOT EXISTS offers_seller ON offers(json_extract(body,'$.seller_id'));
CREATE TABLE IF NOT EXISTS history(id INTEGER,version INTEGER,seen REAL,body TEXT,PRIMARY KEY(id,version));
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(content);
CREATE TABLE IF NOT EXISTS updates(id INTEGER,seen REAL,refresh TEXT,push TEXT);
CREATE INDEX IF NOT EXISTS update_id ON updates(id);
CREATE TABLE IF NOT EXISTS items(plan INTEGER,id INTEGER,first_seen REAL,last_seen REAL,note TEXT DEFAULT '',
 favorite INTEGER DEFAULT 0,hidden INTEGER DEFAULT 0,missing REAL,scope INTEGER,PRIMARY KEY(plan,id));
CREATE INDEX IF NOT EXISTS items_plan_scope ON items(plan,scope);
CREATE TABLE IF NOT EXISTS reviews(plan INTEGER,id INTEGER,revision INTEGER,version INTEGER,at REAL,result TEXT,
 PRIMARY KEY(plan,id,revision,version));
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,plan INTEGER,revision INTEGER,started REAL,ended REAL,
 mode TEXT, requests INTEGER DEFAULT 0, todo TEXT, segments TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS runs_plan_rev_mode ON runs(plan,revision,mode,id);
CREATE TABLE IF NOT EXISTS hits(run INTEGER,id INTEGER,segment TEXT,seen REAL,PRIMARY KEY(run,id,segment));
CREATE INDEX IF NOT EXISTS hits_id ON hits(id);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, plan INTEGER,at REAL,kind TEXT,id INTEGER,version INTEGER,payload TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS once_event ON events(plan,id,version,kind);
CREATE INDEX IF NOT EXISTS events_plan_seq ON events(plan,seq);
CREATE TABLE IF NOT EXISTS views(token TEXT PRIMARY KEY,plan INTEGER,expires REAL,body TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value REAL);
PRAGMA user_version={SCHEMA_VERSION};
"""


def normalize_sql(sql: str) -> str:
    return " ".join(sql.split()).casefold()


def _migrate_v1_to_v2(db: sqlite3.Connection) -> None:
    db.execute("alter table items add column scope integer")
    db.execute("""update items set scope=(
        select max(r.revision) from hits h join runs r on r.id=h.run
        where h.id=items.id and r.plan=items.plan and h.segment!='detail')""")


def _migrate_v2_to_v3(db: sqlite3.Connection) -> None:
    db.execute(
        "create index if not exists offers_seller on offers(json_extract(body,'$.seller_id'))"
    )
    db.execute("create index if not exists items_plan_scope on items(plan,scope)")
    db.execute(
        "create index if not exists runs_plan_rev_mode on runs(plan,revision,mode,id)"
    )
    db.execute("create index if not exists events_plan_seq on events(plan,seq)")


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migrate_v1_to_v2,
    2: _migrate_v2_to_v3,
}


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def home() -> Path:
    root = os.environ.get("TABERNA_HOME")
    if root is None:
        return Path.home() / ".local/share/taberna"
    if not root.strip():
        raise ValueError("Empty TABERNA_HOME")
    return Path(root).expanduser()


@contextmanager
def lock(name: str, exclusive: bool = True) -> Generator[None]:
    root = home()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / name).open("a") as f:
        try:
            fcntl.flock(
                f, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
            )
        except BlockingIOError:
            raise ValueError(f"Busy: {name}") from None
        yield


@contextmanager
def connect() -> Generator[sqlite3.Connection]:
    db_path = home() / "data.sqlite"
    with (
        lock("database.lock", False),
        closing(sqlite3.connect(db_path, timeout=10)) as db,
    ):
        if db_path.exists():
            os.chmod(db_path, 0o600)
        db.row_factory = sqlite3.Row
        version = db.execute("pragma user_version").fetchone()[0]
        if version not in (0, *SUPPORTED_VERSIONS):
            raise ValueError("Unsupported database version")
        if not version and db.execute("select 1 from sqlite_master limit 1").fetchone():
            # Another process may have just finished initialization.
            version = db.execute("pragma user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise ValueError("Unrecognized database")
        db.execute("pragma journal_mode=wal")
        if not version:
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
        elif version < SCHEMA_VERSION:
            with db:
                db.execute("begin immediate")
                cur = db.execute("pragma user_version").fetchone()[0]
                while cur < SCHEMA_VERSION:
                    MIGRATIONS[cur](db)
                    cur += 1
                db.execute(f"pragma user_version={SCHEMA_VERSION}")
        if db_path.exists():
            os.chmod(db_path, 0o600)
        with db:
            yield db


def validate_schema(db: sqlite3.Connection) -> None:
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
    for table, fields in JSON_COLUMNS.items():
        for field in fields:
            shape = "array" if field == "todo" else "object"
            if db.execute(
                f"""select 1 from {table} where
                case when json_valid({field}) then json_type({field}) end is not ? limit 1""",  # noqa: S608
                (shape,),
            ).fetchone():
                raise ValueError(f"Invalid JSON: {table}.{field}")


def one(db: sqlite3.Connection, sql: str, *args: Any) -> dict[str, Any]:
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError("Not found")
    return dict(row)


def plan_row(db: sqlite3.Connection, p: int) -> PlanRow:
    row = one(db, "select * from plans where id=?", p)
    row["config"] = json.loads(row["config"])
    return cast("PlanRow", row)


def emit(
    db: sqlite3.Connection,
    p: int,
    kind: str,
    data: Any,
    i: int | None = None,
    v: int | None = None,
) -> None:
    db.execute(
        "insert or ignore into events(plan,at,kind,id,version,payload) values(?,?,?,?,?,?)",
        (p, time.time(), kind, i, v, dump(data)),
    )


def read_access(db: sqlite3.Connection) -> AccessState:
    return cast("AccessState", dict(db.execute("select key, value from settings")))


def set_access(db: sqlite3.Connection, key: str, value: float) -> None:
    db.execute("insert or replace into settings(key, value) values(?, ?)", (key, value))
