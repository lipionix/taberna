"""One private SQLite store. Times are UTC Unix seconds."""

import fcntl
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, config TEXT, revision INTEGER DEFAULT 1,
 state TEXT DEFAULT 'once', baseline INTEGER DEFAULT 1, checked REAL, full REAL, paused REAL);
CREATE TABLE IF NOT EXISTS offers(id INTEGER PRIMARY KEY, version INTEGER, first_seen REAL, last_seen REAL, body TEXT);
CREATE TABLE IF NOT EXISTS history(id INTEGER,version INTEGER,seen REAL,body TEXT,PRIMARY KEY(id,version));
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(content);
CREATE TABLE IF NOT EXISTS updates(id INTEGER,seen REAL,refresh TEXT,push TEXT);
CREATE INDEX IF NOT EXISTS update_id ON updates(id);
CREATE TABLE IF NOT EXISTS items(plan INTEGER,id INTEGER,first_seen REAL,last_seen REAL,note TEXT DEFAULT '',
 favorite INTEGER DEFAULT 0,hidden INTEGER DEFAULT 0,missing REAL,scope INTEGER,PRIMARY KEY(plan,id));
CREATE TABLE IF NOT EXISTS reviews(plan INTEGER,id INTEGER,revision INTEGER,version INTEGER,at REAL,result TEXT,
 PRIMARY KEY(plan,id,revision,version));
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,plan INTEGER,revision INTEGER,started REAL,ended REAL,
 mode TEXT, requests INTEGER DEFAULT 0, todo TEXT, segments TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS hits(run INTEGER,id INTEGER,segment TEXT,seen REAL,PRIMARY KEY(run,id,segment));
CREATE INDEX IF NOT EXISTS hits_id ON hits(id);
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, plan INTEGER,at REAL,kind TEXT,id INTEGER,version INTEGER,payload TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS once_event ON events(plan,id,version,kind);
CREATE TABLE IF NOT EXISTS views(token TEXT PRIMARY KEY,plan INTEGER,expires REAL,body TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value REAL);
PRAGMA user_version=2;
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def home():
    root = os.environ.get("TABERNA_HOME")
    if root is None:
        return Path.home() / ".local/share/taberna"
    if not root.strip():
        raise ValueError("Empty TABERNA_HOME")
    return Path(root).expanduser()


@contextmanager
def lock(name, exclusive=True):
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
def connect():
    with (
        lock("database.lock", False),
        closing(sqlite3.connect(home() / "data.sqlite", timeout=10)) as db,
    ):
        db.row_factory = sqlite3.Row
        version = db.execute("pragma user_version").fetchone()[0]
        if version not in (0, 1, 2):
            raise ValueError("Unsupported database version")
        if not version and db.execute("select 1 from sqlite_master limit 1").fetchone():
            # Another process may have just finished initialization.
            version = db.execute("pragma user_version").fetchone()[0]
            if version != 2:
                raise ValueError("Unrecognized database")
        db.execute("pragma journal_mode=wal")
        if not version:
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
        elif version == 1:
            with db:
                db.execute("begin immediate")
                if db.execute("pragma user_version").fetchone()[0] == 1:
                    db.execute("alter table items add column scope integer")
                    db.execute("""update items set scope=(
                        select max(r.revision) from hits h join runs r on r.id=h.run
                        where h.id=items.id and r.plan=items.plan and h.segment!='detail')""")
                    db.execute("pragma user_version=2")
        with db:
            yield db


def one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError("Not found")
    return dict(row)


def plan_row(db, p):
    row = one(db, "select * from plans where id=?", p)
    row["config"] = json.loads(row["config"])
    return row


def emit(db, p, kind, data, i=None, v=None):
    db.execute(
        "insert or ignore into events(plan,at,kind,id,version,payload) values(?,?,?,?,?,?)",
        (p, time.time(), kind, i, v, dump(data)),
    )


def normalize(raw):
    i = raw["id"]
    if type(i) is not int or not 0 < i < 2**63:
        raise ValueError("Invalid ID")
    if not raw.get("status") or not isinstance(raw.get("title"), str):
        raise ValueError("Missing listing fields")
    fields = "id title description url status category created_time offer_type"
    obj = {k: raw.get(k) for k in fields.split()}
    obj.update(title=raw.get("title") or "", description=raw.get("description") or "")
    city = (raw.get("location") or {}).get("city") or {}
    obj.update(
        city=city.get("name") or "",
        city_id=city.get("id"),
        location={
            k: v
            for k, v in (raw.get("location") or {}).items()
            if k in ["region", "city", "district"]
        },
        seller_id=(raw.get("user") or {}).get("id"),
        photos=[
            {k: x.get(k) for k in ("id", "link", "width", "height")}
            for x in raw.get("photos") or []
        ],
    )
    for key in ("title", "description", "city", "url", "status", "created_time"):
        if obj[key] is not None and not isinstance(obj[key], str):
            raise ValueError("Invalid listing field")
    if obj["seller_id"] is not None and type(obj["seller_id"]) not in (int, str):
        raise ValueError("Invalid seller")
    for key in ("last_refresh_time", "pushup_time"):
        if raw.get(key) is not None and not isinstance(raw[key], str):
            raise ValueError("Invalid listing timestamp")
    if obj["city_id"] is not None and type(obj["city_id"]) is not int:
        raise ValueError("Invalid city")
    params = sorted(raw.get("params") or [], key=lambda x: x["key"])
    prices = [a["value"] for a in params if a["key"] == "price"]
    if len(prices) > 1:
        raise ValueError("Multiple price fields")
    price = prices[0] if prices and prices[0] is not None else {}
    if not isinstance(price, dict) or any(
        price.get(k) is not None and not isinstance(price[k], str)
        for k in ("currency", "type")
    ):
        raise ValueError("Invalid price fields")
    amount = price.get("value")
    if amount is not None and (
        type(amount) not in (float, int) or not 0 <= amount < 2**63
    ):
        raise ValueError("Invalid price")
    obj.update(
        params=params,
        price=amount,
        currency=price.get("currency"),
        price_type=price.get("type"),
    )
    return obj


def save(db, p, raw, run, source, seen):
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
            (i, " ".join([obj["title"], obj["description"], dump(obj["params"])])),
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
    if not changed and not new:
        return
    from .market import UNAVAILABLE, apply_location, assess, market_price

    if obj["status"] in UNAVAILABLE:
        return

    for row in db.execute(
        """select plans.id,config,exists(select 1 from reviews where reviews.plan=plans.id and reviews.id=items.id) reviewed
            from plans join items on plans.id=items.plan
            where items.id=? and scope=plans.revision and state='active' and not baseline and not hidden""",
        (i,),
    ):
        pid = row["id"]
        first = pid == p and new
        if not first and not changed:
            continue
        config = json.loads(row["config"])
        a = assess(dict(obj, first_seen=seen, last_seen=seen, version=v), config)
        if row["reviewed"] and changed:
            a.update(
                decision="check",
                reason="Карточка изменилась",
                question="Повторно проверить характеристики",
            )
        apply_location(a, obj, config)
        if a["decision"] == "check" and not config.get("alert_checks", True):
            continue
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
            v,
        )
