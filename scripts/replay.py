"""Replay one paired DDR4 window through local alerts without network access."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.measure import measure
from taberna import api, market

DEFAULT_DDR4_RULES = api.Rules(
    require_working=True,
    extract=[
        api.ExtractRule(
            key="ddr", pattern=r"\b(?:ddr|ддр)[\s-]*4\b", value="DDR4", required=True
        ),
        api.ExtractRule(
            key="ddr", pattern=r"\b(?:ddr|ддр)[\s-]*5\b", value="DDR5", required=True
        ),
        api.ExtractRule(
            key="price_unit", pattern=r"\bза\s+(?:одну\s+)?планку\b", value="piece"
        ),
        api.ExtractRule(
            key="price_unit",
            pattern=r"\b(?:за\s+комплект|бағасы\s+екеуіне)\b",
            value="kit",
        ),
    ],
    compare_keys=["ddr"],
)


def replay(pages, *, alert_checks=True, rules=DEFAULT_DDR4_RULES):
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
            rules=rules,
            queries=[
                p["params"]["query"]
                for p in pages
                if p["branch"] == "A" and "query" in p["params"]
            ],
            categories=[
                p["params"]["category_id"]
                for p in pages
                if p["branch"] == "A" and "query" not in p["params"]
            ],
            ranked=[
                {k: v for k, v in p["params"].items() if k in ("query", "category_id")}
                for p in pages
                if p["branch"] == "B"
            ],
        )
        p = api.plan(cfg)["id"]
        api.watch(p, "start")
        fixture.write_text("{}")
        initial = api.sync(p)["run"]
        if initial is None or initial["todo"] or initial["error"]:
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
            run is None
            or len(data) != 8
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


def score(pages, labels, result):
    """Rows are independent labels. Columns are provisional local decisions."""
    groups = ("match", "check", "exclude")
    rows = {row["id"]: row for page in pages for row in page["rows"]}
    ids = [i for group in labels.values() for i in group]
    if (
        set(labels) != set(groups)
        or len(ids) != len(set(ids))
        or not set(ids) <= rows.keys()
    ):
        raise ValueError("Expected three disjoint groups of IDs from this sample")
    plan = dict(goal="ОЗУ DDR4", mode="resale", rules=DEFAULT_DDR4_RULES.model_dump())
    alerts = set(result["new_ids"])
    decisions = {i: market.assess(rows[i], plan)["decision"] for i in ids}
    return dict(
        labeled=len(ids),
        matrix={g: dict(Counter(decisions[i] for i in labels[g])) for g in groups},
        notified={g: len(alerts.intersection(labels[g])) for g in groups},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample")
    parser.add_argument("--matches-only", action="store_true")
    parser.add_argument("--labels")
    args = parser.parse_args()
    with open(args.sample) as stream:
        pages = list(map(json.loads, stream))
    result = replay(pages, alert_checks=not args.matches_only)
    if args.labels:
        with open(args.labels) as stream:
            result["evaluation"] = score(pages, json.load(stream), result)
    print(json.dumps(result))
