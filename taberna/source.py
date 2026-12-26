import json
import os
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Limited(Exception):
    pass


def fetch(db, params, detail=None):
    fixture = os.getenv("TABERNA_FIXTURE")
    if fixture:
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
    try:
        with build_opener(NoRedirect).open(url, timeout=12) as stream:
            if stream.headers.get_content_type() != "application/json":
                raise Limited("Unexpected response; verify access")
            return json.loads(stream.read(8_000_000))
    except HTTPError as e:
        if detail and e.code in (404, 410):
            return {"data": None}
        if e.code == 429:
            retry = e.headers.get("Retry-After", "")
            try:
                deadline = time.time() + int(retry)
            except ValueError:
                try:
                    deadline = parsedate_to_datetime(retry).timestamp()
                except (TypeError, ValueError):
                    deadline = time.time() + 300
            deadline = max(time.time() + 60, deadline)
            db.execute("insert or replace into settings values('retry',?)", (deadline,))
            db.commit()
            raise Limited(f"429 retry after {deadline}") from None
        if e.code in (401, 403, 451) or 300 <= e.code < 400:
            db.execute("insert or replace into settings values('blocked',1)")
            db.commit()
            raise Limited(f"Access stopped: HTTP {e.code}") from None
        raise
