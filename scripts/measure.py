"""Read a paired pilot stream and optional Taberna JSON export. Never accesses OLX."""

import json
import math
import sys
from datetime import datetime
from statistics import median


def distribution(values):
    values = sorted(values)
    return dict(
        n=len(values),
        median=median(values) if values else None,
        p95=values[math.ceil(0.95 * len(values)) - 1] if values else None,
    )


def measure(pages, events=()):
    times = {"A": {}, "B": {}}
    counts = dict.fromkeys(times, 0)
    old = set()
    unknown = set()
    broad = set()
    errors = []
    for page in pages:
        branch = page["branch"]
        counts[branch] += 1
        if page.get("error"):
            errors.append(page)
            continue
        for row in page["rows"]:
            i = row["id"]
            times[branch].setdefault(i, page["seen"])
            if branch == "A" and "category_id" in page["params"]:
                broad.add(i)
            try:
                date = datetime.fromisoformat(row["created_time"])
                if not date.tzinfo:
                    raise ValueError
                if page["seen"] - date.timestamp() > 30 * 86400:
                    old.add(i)
            except (KeyError, ValueError, TypeError):
                unknown.add(i)
    a, b = map(set, times.values())
    shared = a & b
    delays = [times["A"][i] - times["B"][i] for i in shared]
    queue = [
        e["at"] - e["payload"]["seen"]
        for e in events
        if e["kind"] in ("new", "drop", "edit")
    ]
    return dict(
        requests=counts,
        unattempted={k: 4 - v for k, v in counts.items()},
        errors=errors,
        control_fraction=len(shared) / len(b) if b else None,
        only_A=sorted(a - b),
        only_B=sorted(b - a),
        missed_old=sorted((b - a) & old),
        unknown_age=sorted(unknown),
        only_uncategorized_A=sorted(a - broad),
        first_A_minus_B_seconds=distribution(delays),
        A_earlier=sum(t < 0 for t in delays),
        exported_event_queue_seconds=distribution(queue),
        poll_interval=None,
    )


if __name__ == "__main__":
    events = []
    if len(sys.argv) > 2:
        with open(sys.argv[2]) as stream:
            events = json.load(stream)["events"]
    with open(sys.argv[1]) as stream:
        print(
            json.dumps(
                measure(map(json.loads, stream), events), ensure_ascii=False, indent=2
            )
        )
