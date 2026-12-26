"""Measure pending pages on an offline SQLite backup. No OLX requests."""

import argparse
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from taberna.catalog import results_page
from taberna.db import dump
from taberna.market import UNAVAILABLE


def measure(db: sqlite3.Connection, plan: int, targets: list[int]) -> dict:
    expected = {
        r[0]
        for r in db.execute(
            """select i.id,json_extract(o.body,'$.status') from items i
               join plans p on p.id=i.plan and p.revision=i.scope
               join offers o on o.id=i.id
               where i.plan=? and not i.hidden and not exists(
                   select 1 from reviews r where r.plan=i.plan and r.id=i.id
                   and r.version=o.version and r.revision=p.revision)""",
            (plan,),
        )
        if r[1] not in UNAVAILABLE
    }
    if len(set(targets)) != len(targets) or not set(targets) <= expected:
        raise ValueError(
            "Label outside the active unreviewed snapshot or duplicate label"
        )
    with db:
        page = results_page(db, plan, group="pending", limit=15)
    size = len(dump(page).encode())
    cards = page["items"]
    while page["cursor"]:
        page = results_page(db, plan, cursor=page["cursor"])
        cards.extend(page["items"])
    positions = {card["id"]: i for i, card in enumerate(cards, 1)}
    if (
        len(cards) != len(positions)
        or positions.keys() != expected
        or len(cards) != page["total"]
    ):
        raise ValueError("Missing, unexpected or repeated IDs in the review queue")
    return dict(
        plan=plan,
        total=len(cards),
        groups=Counter(c["group"] for c in cards),
        first_page_bytes=size,
        positions={i: positions[i] for i in targets},
        hits={k: sum(positions[i] <= k for i in targets) for k in (15, 50)},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("plan", type=int)
    parser.add_argument("targets", nargs="*", type=int)
    args = parser.parse_args()
    path = args.backup.resolve(strict=True)
    if Path(str(path) + "-wal").exists() and Path(str(path) + "-wal").stat().st_size:
        parser.error("Use a closed SQLite backup without uncheckpointed writes")
    with (
        closing(
            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as source,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        source.backup(db)
        db.row_factory = sqlite3.Row
        timestamp = db.execute("select max(last_seen) from offers").fetchone()[0]
        with patch("time.time", return_value=timestamp or 0):
            print(dump(measure(db, args.plan, args.targets)))


if __name__ == "__main__":
    main()
