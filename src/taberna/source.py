import json
import os
import sqlite3
import subprocess
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from . import __version__


class Limited(Exception):
    pass


def fetch(
    db: sqlite3.Connection, params: dict[str, Any], detail: int | None = None
) -> dict[str, Any]:
    fixture = os.getenv("TABERNA_FIXTURE")
    if fixture is not None:
        if not fixture.strip():
            raise ValueError("Empty TABERNA_FIXTURE")
        page = json.loads(Path(fixture).read_text())
        if detail:
            return page.get("details", {}).get(str(detail), {"data": None})
        key = params.get("query", str(params.get("category_id", "")))
        entry = page.get(key, page.get("*", {})).get(
            str(params["offset"]), {"data": []}
        )
        if isinstance(entry, str):
            raise OSError(entry)
        return entry
    wait = dict(db.execute("select * from settings"))
    if wait.get("blocked"):
        raise Limited("Access denied. Check OLX terms before resetting.")
    if time.time() < wait.get("retry", 0):
        raise Limited(f"Retry after {wait['retry']}")
    time.sleep(max(0, wait.get("last", 0) + 3 - time.time()))
    db.execute("insert or replace into settings values('last',?)", (time.time(),))
    db.commit()
    url = "https://www.olx.kz/api/v1/offers/" + (
        f"{detail}/" if detail else "?" + urlencode(params)
    )
    # One public GET, no curlrc, redirects, cookies or automatic retries.
    response = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "curl",
            "-q",
            "--silent",
            "--globoff",
            "--max-time",
            "12",
            "--max-filesize",
            "8000000",
            "--user-agent",
            f"Taberna/{__version__}",
            "--header",
            "Accept: application/json",
            "--write-out",
            r"\n%{response_code}\n%{content_type}\n%header{retry-after}",
            "--url",
            url,
        ],
        stdout=subprocess.PIPE,
    )
    body, status, content_type, retry_bytes = response.stdout.rsplit(b"\n", 3)
    code = int(status)
    unexpected = (
        code == 200
        and not response.returncode
        and content_type.split(b";")[0].strip().lower() != b"application/json"
    )
    if code in (401, 403, 451) or 300 <= code < 400 or unexpected:
        db.execute("insert or replace into settings values('blocked',1)")
        db.commit()
        if unexpected:
            raise Limited("Unexpected response; verify access")
        raise Limited(f"Access stopped: HTTP {code}")
    if code == 429:
        retry = retry_bytes.decode("ascii", "replace")
        try:
            deadline = time.time() + int(retry)
        except (ValueError, OverflowError):
            try:
                deadline = parsedate_to_datetime(retry).timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                deadline = time.time() + 300
        deadline = max(time.time() + 60, deadline)
        db.execute("insert or replace into settings values('retry',?)", (deadline,))
        db.commit()
        raise Limited(f"429 retry after {deadline}") from None
    if response.returncode:
        raise OSError(f"curl exit {response.returncode} (HTTP {code})")
    if detail and code in (404, 410):
        return {"data": None}
    if code != 200:
        raise OSError(f"HTTP {code}")
    page = json.loads(body)
    if detail and not isinstance(page.get("data"), dict):
        raise ValueError("Invalid offer detail")
    return page
