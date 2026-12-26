"""Fixed one-shot paired sampling. Private output never goes into Git."""

import os
import time

from taberna.db import connect, dump, home, lock
from taberna.providers import OLX_KZ
from taberna.source import Limited, fetch


def collect():
    os.umask(0o077)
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
            strict=True,
        ):
            for branch, filters, sort in [
                ("A", a, "created_at:desc"),
                ("B", b, "relevance:desc"),
            ]:
                params = dict(filters, city_id=1, limit=50, sort_by=sort, offset=0)
                try:
                    page = fetch(db, params)
                    seen = time.time()
                    rows = [OLX_KZ.normalize_listing(r).offer for r in page["data"]]
                except (
                    Limited,
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                ) as e:
                    out.write(
                        dump(
                            dict(
                                branch=branch,
                                params=params,
                                seen=time.time(),
                                error=str(e),
                            )
                        )
                        + "\n"
                    )
                    raise SystemExit(str(e)) from None
                out.write(
                    dump(dict(branch=branch, params=params, seen=seen, rows=rows))
                    + "\n"
                )
                out.flush()
                print(branch, len(rows), flush=True)


if __name__ == "__main__":
    collect()
