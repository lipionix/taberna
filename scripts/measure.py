"""Read a paired pilot stream and optional Taberna JSON export. Never accesses OLX."""

import json
import math
import sys
from datetime import datetime
from itertools import pairwise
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


def measure_windows(windows):
    """Compare repeated paired windows, excluding all baseline IDs from arrivals."""
    first = {"A": {}, "B": {}}
    starts = []
    samples = []
    for window in windows:
        sample = measure(window)
        if sample["errors"] or any(sample["unattempted"].values()):
            raise ValueError("Expected four successful pages per branch")
        starts.append(min(page["seen"] for page in window))
        if len(starts) > 1 and starts[-1] <= starts[-2]:
            raise ValueError("Expected chronological windows")
        samples.append(sample)
        for page in sorted(window, key=lambda p: p["seen"]):
            for row in page["rows"]:
                first[page["branch"]].setdefault(row["id"], page["seen"])
        if len(starts) == 1:
            baseline = set(first["A"]) | set(first["B"])
    if len(starts) < 2:
        raise ValueError("Expected at least two windows")
    a, b = first.values()
    common = (a.keys() & b.keys()) - baseline
    return dict(
        windows=samples,
        interval_seconds=distribution(y - x for x, y in pairwise(starts)),
        new_A=sorted(a.keys() - baseline),
        new_B=sorted(b.keys() - baseline),
        new_A_minus_B_seconds=distribution(a[i] - b[i] for i in common),
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--windows"]:
        windows = []
        for path in sys.argv[2:]:
            with open(path) as stream:
                windows.append(list(map(json.loads, stream)))
        print(json.dumps(measure_windows(windows), ensure_ascii=False, indent=2))
        sys.exit(0)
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
