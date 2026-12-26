"""Fixed one-shot paired sampling. Private output never goes into Git."""

import time

from taberna.db import connect, dump, home, lock, normalize
from taberna.source import fetch


def collect():
    with (
        connect() as db,
        lock("collector.lock"),
        (home() / "sample.jsonl").open("x") as out,
    ):
        for a, b in zip(
            [{"query": x} for x in ["ddr4", "оперативная память", "жедел жад"]]
            + [{"category_id": 458}],
            [{"query": x} for x in ["озу", "ддр4", "оперативка"]]
            + [{"query": "DDR4", "category_id": 37}],
        ):
            for branch, filters, sort in [
                ("A", a, "created_at:desc"),
                ("B", b, "relevance:desc"),
            ]:
                params = dict(filters, city_id=1, limit=50, sort_by=sort, offset=0)
                page = fetch(db, params)
                seen = time.time()
                rows = [normalize(r) for r in page["data"]]
                out.write(
                    dump(dict(branch=branch, params=params, seen=seen, rows=rows))
                    + "\n"
                )
                out.flush()
                print(branch, len(rows), flush=True)


if __name__ == "__main__":
    collect()
