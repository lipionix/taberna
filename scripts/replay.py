"""Replay one paired DDR4 window through local alerts without network access."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.measure import measure
from taberna import api


def replay(pages, *, alert_checks=True):
    with (
        TemporaryDirectory() as root,
        patch.dict(
            os.environ, TABERNA_HOME=root, TABERNA_FIXTURE=root + "/fixture.json"
        ),
    ):
        fixture = Path(os.environ["TABERNA_FIXTURE"])
        cfg = api.Config(
            goal="ОЗУ DDR4",
            alert_checks=alert_checks,
            mode="resale",
            queries=["ddr4", "оперативная память", "жедел жад"],
            categories=[458],
            ranked=[{"query": q} for q in ["озу", "ддр4", "оперативка"]]
            + [{"query": "DDR4", "category_id": 37}],
        )
        p = api.plan(cfg)["id"]
        api.watch(p, "start")
        fixture.write_text("{}")
        initial = api.sync(p)["run"]
        if initial["todo"] or initial["error"]:
            raise ValueError("Incomplete baseline")
        data = {}
        for page in pages:
            params = page["params"]
            key = params["query"] if "query" in params else str(params["category_id"])
            if key in data or params["offset"] != 0:
                raise ValueError("Expected distinct first pages")
            rows = [dict(row, user={"id": row["seller_id"]}) for row in page["rows"]]
            data[key] = {"0": {"data": rows}}
        fixture.write_text(json.dumps(data))
        run = api.sync(p, mode="fresh", budget=8)["run"]
        if (
            len(data) != 8
            or run["unique"] != len({r["id"] for page in pages for r in page["rows"]})
            or run["error"] not in ("request budget", None)
        ):
            raise ValueError("Incomplete replay")
        events = []
        while batch := api.events(p, events[-1]["seq"] if events else 0, 100)["events"]:
            events.extend(batch)
        return dict(
            unique=run["unique"],
            events=dict(Counter(e["kind"] for e in events)),
            queue_seconds=measure(pages, events)["exported_event_queue_seconds"],
            new_ids=sorted(e["id"] for e in events if e["kind"] == "new"),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample")
    parser.add_argument("--matches-only", action="store_true")
    args = parser.parse_args()
    with open(args.sample) as stream:
        print(
            json.dumps(
                replay(
                    list(map(json.loads, stream)), alert_checks=not args.matches_only
                )
            )
        )
