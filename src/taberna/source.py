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

REQUEST_INTERVAL_SECONDS = 3
RETRY_MIN_SECONDS = 60
RETRY_DEFAULT_SECONDS = 300


class Limited(Exception):
    pass


class MalformedResponse(ValueError):
    """Raised when an external OLX response does not match the expected shape."""


def _curl(url: str) -> tuple[int, bytes, int, bytes, bytes]:
    # One public GET, no curlrc, redirects, cookies or automatic retries.
    try:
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
            capture_output=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("curl timed out") from exc
    parts = response.stdout.rsplit(b"\n", 3)
    if len(parts) != 4:
        err = (response.stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise OSError(f"curl exit {response.returncode}: {err or 'malformed output'}")
    body, status, content_type, retry_bytes = parts
    try:
        code = int(status)
    except ValueError as exc:
        raise OSError(f"curl exit {response.returncode}: invalid status") from exc
    return response.returncode, body, code, content_type, retry_bytes


def _decode_page(body: bytes, detail: int | None) -> dict[str, Any]:
    try:
        page = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MalformedResponse(f"Invalid JSON: {exc}") from exc
    if not isinstance(page, dict):
        raise MalformedResponse("Response root must be an object")
    if detail and not isinstance(page.get("data"), dict):
        raise MalformedResponse("Invalid offer detail")
    return page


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
    time.sleep(max(0, wait.get("last", 0) + REQUEST_INTERVAL_SECONDS - time.time()))
    db.execute("insert or replace into settings values('last',?)", (time.time(),))
    db.commit()
    url = "https://www.olx.kz/api/v1/offers/" + (
        f"{detail}/" if detail else "?" + urlencode(params)
    )
    returncode, body, code, content_type, retry_bytes = _curl(url)
    unexpected = (
        code == 200
        and not returncode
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
                deadline = time.time() + RETRY_DEFAULT_SECONDS
        deadline = max(time.time() + RETRY_MIN_SECONDS, deadline)
        db.execute("insert or replace into settings values('retry',?)", (deadline,))
        db.commit()
        raise Limited(f"429 retry after {deadline}") from None
    if returncode:
        raise OSError(f"curl exit {returncode} (HTTP {code})")
    if detail and code in (404, 410):
        return {"data": None}
    if code != 200:
        raise OSError(f"HTTP {code}")
    return _decode_page(body, detail)
