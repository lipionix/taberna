"""Minimal SQLite WAL + FTS5 storage for Taberna."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

SCHEMA_VERSION = 5

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    goal TEXT NOT NULL,
    queries TEXT NOT NULL DEFAULT '[]',
    categories TEXT NOT NULL DEFAULT '[]',
    other_cities INTEGER NOT NULL DEFAULT 0,
    city_id INTEGER,
    region_id INTEGER,
    district_id INTEGER,
    distance INTEGER,
    crawl_state TEXT,
    created_at REAL NOT NULL,
    synced_at REAL
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price REAL,
    previous_price REAL,
    currency TEXT,
    price_type TEXT,
    city TEXT NOT NULL DEFAULT '',
    city_norm TEXT NOT NULL DEFAULT '',
    city_id INTEGER,
    region TEXT NOT NULL DEFAULT '',
    district TEXT NOT NULL DEFAULT '',
    category_id INTEGER,
    seller_id TEXT,
    seller_type TEXT,
    status TEXT NOT NULL,
    promoted INTEGER NOT NULL DEFAULT 0,
    created_time TEXT,
    created_ts REAL,
    last_refresh_time TEXT,
    refreshed_ts REAL,
    url TEXT,
    photos TEXT NOT NULL DEFAULT '[]',
    params TEXT NOT NULL DEFAULT '[]',
    version INTEGER NOT NULL DEFAULT 1,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offers_seller ON offers(seller_id);
CREATE INDEX IF NOT EXISTS idx_offers_price ON offers(price);
CREATE INDEX IF NOT EXISTS idx_offers_city ON offers(city_id);
CREATE INDEX IF NOT EXISTS idx_offers_city_norm ON offers(city_norm);
CREATE INDEX IF NOT EXISTS idx_offers_created ON offers(created_ts);

CREATE TABLE IF NOT EXISTS history (
    offer_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    seen_at REAL NOT NULL,
    price REAL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (offer_id, version)
);

CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(content);

CREATE TABLE IF NOT EXISTS plan_items (
    plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
    decision TEXT NOT NULL DEFAULT 'pending',
    note TEXT NOT NULL DEFAULT '',
    favorite INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    unit TEXT NOT NULL DEFAULT 'unknown',
    duplicate_of INTEGER,
    reviewed_version INTEGER,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    PRIMARY KEY (plan_id, offer_id)
);
CREATE INDEX IF NOT EXISTS idx_plan_items_plan ON plan_items(plan_id, decision, hidden);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL
);

PRAGMA user_version = {SCHEMA_VERSION};
"""

# Fold mixed Cyrillic/Latin lookalikes for RU/KK/EN FTS5 matching.
_TO_CYRILLIC = str.maketrans("abekmhopctyxi", "авекмнорстухі")
_TO_LATIN = str.maketrans("авекмнорстухі", "abekmhopctyxi")
_QUOTES = str.maketrans({"\u2033": '"', "\u201c": '"', "\u201d": '"'})
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-яәғқңөұүһі])\w+")

# Common Russian inflectional endings for lightweight FTS5 stem prefixing.
_RU_ENDINGS = (
    "ами",
    "ями",
    "ого",
    "его",
    "ому",
    "ему",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ой",
    "ей",
    "ом",
    "ем",
    "ах",
    "ях",
    "ую",
    "юю",
    "ых",
    "их",
    "ым",
    "им",
    "ый",
    "ий",
    "ов",
    "ев",
    "а",
    "я",
    "у",
    "ю",
    "ы",
    "и",
    "е",
    "о",
    "ь",
)
_CYRILLIC_WORD = re.compile(r"^[а-яәғқңөұүһі]+$")


def _fold_mixed(match: re.Match[str]) -> str:
    token = match.group()
    latin = re.findall("[a-z]", token)
    if (
        len(latin) < len(re.findall("[а-яәғқңөұүһі]", token))
        and not any(c.isdigit() for c in token)
        and all(ord(c) in _TO_CYRILLIC for c in latin)
    ):
        return token.translate(_TO_CYRILLIC)
    return token.translate(_TO_LATIN)


def normalize(value: str) -> str:
    text = (
        unicodedata.normalize("NFKC", str(value).translate(_QUOTES))
        .casefold()
        .replace("\u0307", "")
        .replace("ё", "е")
    )
    return _MIXED.sub(_fold_mixed, text)


def ru_stem(token: str) -> str | None:
    """Return a lighter Russian stem for FTS5 prefix matching if applicable."""
    if len(token) < 5 or not _CYRILLIC_WORD.match(token):
        return None
    for suffix in _RU_ENDINGS:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)]
    return None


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
def lock(
    name: str, exclusive: bool = True, *, blocking: bool = False
) -> Generator[None]:
    root = home()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    if not blocking:
        mode |= fcntl.LOCK_NB
    with (root / name).open("a") as f:
        try:
            fcntl.flock(f, mode)
        except BlockingIOError:
            raise ValueError(f"Busy: {name}") from None
        yield


def _migrate_v4_to_v5(db: sqlite3.Connection) -> None:
    plan_cols = {r[1] for r in db.execute("PRAGMA table_info(plans)").fetchall()}
    for col, ddl in (
        ("city_id", "INTEGER"),
        ("region_id", "INTEGER"),
        ("district_id", "INTEGER"),
        ("distance", "INTEGER"),
    ):
        if col not in plan_cols:
            db.execute(f"ALTER TABLE plans ADD COLUMN {col} {ddl}")

    offer_cols = {r[1] for r in db.execute("PRAGMA table_info(offers)").fetchall()}
    for col, ddl in (
        ("previous_price", "REAL"),
        ("city_norm", "TEXT NOT NULL DEFAULT ''"),
        ("region", "TEXT NOT NULL DEFAULT ''"),
        ("district", "TEXT NOT NULL DEFAULT ''"),
        ("promoted", "INTEGER NOT NULL DEFAULT 0"),
        ("created_time", "TEXT"),
        ("created_ts", "REAL"),
        ("last_refresh_time", "TEXT"),
        ("refreshed_ts", "REAL"),
    ):
        if col not in offer_cols:
            db.execute(f"ALTER TABLE offers ADD COLUMN {col} {ddl}")

    rows = db.execute("SELECT id, city, price_type FROM offers").fetchall()
    for r in rows:
        pt = normalize(r["price_type"]) if r["price_type"] else r["price_type"]
        db.execute(
            "UPDATE offers SET city_norm = ?, price_type = ? WHERE id = ?",
            (normalize(r["city"] or ""), pt, r["id"]),
        )
    db.execute("CREATE INDEX IF NOT EXISTS idx_offers_city_norm ON offers(city_norm)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_offers_created ON offers(created_ts)")
    db.execute("PRAGMA user_version = 5")


def _ensure_schema(db_path: Path) -> None:
    with (
        lock("database.lock", exclusive=True, blocking=True),
        closing(sqlite3.connect(db_path, timeout=10)) as db,
    ):
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version == 0:
            if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError(
                    f"Incompatible database (user_version=0); expected {SCHEMA_VERSION}"
                )
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("BEGIN IMMEDIATE;" + SCHEMA + "COMMIT;")
        elif version == 4:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                _migrate_v4_to_v5(db)
        else:
            raise ValueError(
                f"Incompatible database (user_version={version}); expected {SCHEMA_VERSION}"
            )


@contextmanager
def connect() -> Generator[sqlite3.Connection]:
    db_path = home() / "data.sqlite"
    home().mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        lock("database.lock", exclusive=False, blocking=True),
        closing(sqlite3.connect(db_path, timeout=10)) as db,
    ):
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA_VERSION:
        _ensure_schema(db_path)

    with (
        lock("database.lock", exclusive=False, blocking=True),
        closing(sqlite3.connect(db_path, timeout=10)) as db,
    ):
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        if db_path.exists():
            os.chmod(db_path, 0o600)
        with db:
            yield db


def plan_row(db: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    row = db.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if row is None:
        raise ValueError(f"Plan {plan_id} not found")
    data = dict(row)
    data["queries"] = json.loads(data["queries"])
    data["categories"] = json.loads(data["categories"])
    data["other_cities"] = bool(data["other_cities"])
    data["crawl_state"] = (
        json.loads(data["crawl_state"]) if data["crawl_state"] else None
    )
    return data


def cleanup_orphan_offers(db: sqlite3.Connection) -> int:
    """Remove offers, history, and FTS5 entries not referenced by any plan."""
    orphan_ids = [
        int(r[0])
        for r in db.execute(
            "SELECT o.id FROM offers o "
            "WHERE NOT EXISTS (SELECT 1 FROM plan_items pi WHERE pi.offer_id = o.id)"
        ).fetchall()
    ]
    if not orphan_ids:
        return 0
    for i in range(0, len(orphan_ids), 500):
        chunk = orphan_ids[i : i + 500]
        ph = ",".join("?" for _ in chunk)
        db.execute(f"DELETE FROM search WHERE rowid IN ({ph})", chunk)
        db.execute(f"DELETE FROM history WHERE offer_id IN ({ph})", chunk)
        db.execute(f"DELETE FROM offers WHERE id IN ({ph})", chunk)
    return len(orphan_ids)


def read_access(db: sqlite3.Connection) -> dict[str, float]:
    return {
        str(k): float(v)
        for k, v in db.execute("SELECT key, value FROM settings").fetchall()
    }


def set_access(db: sqlite3.Connection, key: str, value: float) -> None:
    db.execute(
        "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value)
    )


def clear_access(db: sqlite3.Connection) -> dict[str, float]:
    """Reset blocked and retry access flags."""
    db.execute("DELETE FROM settings WHERE key IN ('blocked', 'retry')")
    return read_access(db)


def backup_db(dest: Path) -> Path:
    dest = dest.expanduser().resolve()
    if not dest.parent.exists():
        raise ValueError(f"Directory does not exist: {dest.parent}")
    with connect() as db, TemporaryDirectory(dir=dest.parent) as tmp:
        snap = Path(tmp) / "snapshot.sqlite"
        with closing(sqlite3.connect(snap)) as out:
            db.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")
        snap.chmod(0o600)
        os.link(snap, dest)
    return dest
