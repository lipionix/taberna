import base64
import json
import os
import sqlite3
import subprocess
import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import __version__
from .db import read_access, set_access
from .providers import OLX_KZ, MalformedResponse, MarketplaceProvider
from .schemas import PHOTO_MAX_BYTES

REQUEST_INTERVAL_SECONDS = 3
RETRY_MIN_SECONDS = 60
RETRY_DEFAULT_SECONDS = 300

PHOTO_ACCEPT = "image/jpeg, image/png, image/webp"
PHOTO_ALLOWED_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
PHOTO_REQUEST_INTERVAL_SECONDS = 0.5


class Limited(Exception):
    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


__all__ = [
    "PHOTO_ACCEPT",
    "PHOTO_ALLOWED_MIME_TYPES",
    "PHOTO_REQUEST_INTERVAL_SECONDS",
    "REQUEST_INTERVAL_SECONDS",
    "RETRY_DEFAULT_SECONDS",
    "RETRY_MIN_SECONDS",
    "Limited",
    "MalformedResponse",
    "detect_image_mime",
    "fetch",
    "fetch_photo",
    "fixture_path",
]


def fixture_path() -> str | None:
    fixture = os.getenv("TABERNA_FIXTURE")
    if fixture is not None and not fixture.strip():
        raise ValueError("Empty TABERNA_FIXTURE")
    return fixture


def _parse_retry_after(retry_bytes: bytes, now: float | None = None) -> float:
    base = time.time() if now is None else now
    retry = retry_bytes.decode("ascii", "replace")
    try:
        deadline = base + int(retry)
    except (ValueError, OverflowError):
        try:
            deadline = parsedate_to_datetime(retry).timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            deadline = base + RETRY_DEFAULT_SECONDS
    return max(base + RETRY_MIN_SECONDS, deadline)


def _curl(
    url: str,
    *,
    accept: str = "application/json",
    max_filesize: int = 8_000_000,
    max_time: int = 12,
    timeout: int = 20,
) -> tuple[int, bytes, int, bytes, bytes]:
    # One public GET, no curlrc, redirects, cookies or automatic retries.
    try:
        response = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "curl",
                "-q",
                "--silent",
                "--globoff",
                "--proto",
                "=https",
                "--max-time",
                str(max_time),
                "--max-filesize",
                str(max_filesize),
                "--user-agent",
                f"Taberna/{__version__}",
                "--header",
                f"Accept: {accept}",
                "--write-out",
                r"\n%{response_code}\n%{content_type}\n%header{retry-after}",
                "--url",
                url,
            ],
            capture_output=True,
            timeout=timeout,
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


def detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _validate_image_payload(body: bytes, content_type: str, max_bytes: int) -> str:
    if not body:
        raise MalformedResponse("Empty photo response")
    if len(body) > max_bytes:
        raise ValueError(f"Photo exceeds size limit ({len(body)} > {max_bytes} bytes)")
    header_mime = content_type.split(";", 1)[0].strip().lower()
    if header_mime == "image/jpg":
        header_mime = "image/jpeg"
    if header_mime and header_mime not in PHOTO_ALLOWED_MIME_TYPES:
        raise MalformedResponse(f"Unsupported photo content type: {header_mime}")
    detected = detect_image_mime(body)
    if detected is None:
        raise MalformedResponse("Unsupported or invalid image data")
    return detected


def fetch_photo(
    url: str,
    *,
    max_bytes: int = PHOTO_MAX_BYTES,
    blocked: bool = False,
    provider: MarketplaceProvider = OLX_KZ,
) -> tuple[bytes, str]:
    provider.validate_photo_url(url)
    fixture = fixture_path()
    if fixture is not None:
        page = json.loads(Path(fixture).read_text())
        photos_map = page.get("photos", {})
        entry = photos_map.get(url, photos_map.get("*"))
        if entry is None:
            raise OSError("Photo not found in fixture")
        if isinstance(entry, str):
            raise OSError(entry)
        if not isinstance(entry, dict):
            raise MalformedResponse("Invalid fixture photo entry")
        try:
            raw = base64.b64decode(entry["data"], validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise MalformedResponse("Invalid fixture photo") from exc
        mime = _validate_image_payload(
            raw, str(entry.get("mime_type") or ""), max_bytes
        )
        return raw, mime
    if blocked:
        raise Limited(
            f"Access denied. Check {provider.display_name} terms before resetting."
        )
    returncode, body, code, content_type, retry_bytes = _curl(
        url,
        accept=PHOTO_ACCEPT,
        max_filesize=max_bytes,
        max_time=12,
        timeout=20,
    )
    if code == 429:
        deadline = _parse_retry_after(retry_bytes)
        raise Limited(
            f"Photo CDN rate limited (HTTP 429; retry after {deadline})",
            retry_after=deadline,
        )
    if 300 <= code < 400:
        raise OSError(f"Photo redirect blocked (HTTP {code})")
    if returncode == 63:
        raise ValueError(f"Photo exceeds size limit ({max_bytes} bytes)")
    if returncode != 0:
        raise OSError(f"curl exit {returncode} (HTTP {code})")
    if code != 200:
        raise OSError(f"HTTP {code}")
    mime = _validate_image_payload(
        body, content_type.decode("ascii", "replace"), max_bytes
    )
    return body, mime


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
    db: sqlite3.Connection,
    params: Mapping[str, Any],
    detail: int | None = None,
    *,
    provider: MarketplaceProvider = OLX_KZ,
) -> dict[str, Any]:
    fixture = fixture_path()
    if fixture is not None:
        page = json.loads(Path(fixture).read_text())
        if detail:
            return page.get("details", {}).get(str(detail), {"data": None})
        key = provider.fixture_key(params)
        entry = page.get(key, page.get("*", {})).get(
            str(params["offset"]), {"data": []}
        )
        if isinstance(entry, str):
            raise OSError(entry)
        return entry
    wait = read_access(db)
    if wait.get("blocked"):
        raise Limited(
            f"Access denied. Check {provider.display_name} terms before resetting."
        )
    if time.time() < wait.get("retry", 0):
        raise Limited(f"Retry after {wait['retry']}")
    time.sleep(max(0, wait.get("last", 0) + REQUEST_INTERVAL_SECONDS - time.time()))
    in_tx = db.in_transaction
    set_access(db, "last", time.time())
    if not in_tx:
        db.commit()
    url = provider.build_url(params, detail)
    returncode, body, code, content_type, retry_bytes = _curl(url)
    unexpected = (
        code == 200
        and not returncode
        and content_type.split(b";")[0].strip().lower() != b"application/json"
    )
    if code in (401, 403, 451) or 300 <= code < 400 or unexpected:
        in_tx = db.in_transaction
        set_access(db, "blocked", 1)
        if not in_tx:
            db.commit()
        if unexpected:
            raise Limited("Unexpected response; verify access")
        raise Limited(f"Access stopped: HTTP {code}")
    if code == 429:
        deadline = _parse_retry_after(retry_bytes)
        in_tx = db.in_transaction
        set_access(db, "retry", deadline)
        if not in_tx:
            db.commit()
        raise Limited(f"429 retry after {deadline}", retry_after=deadline) from None
    if returncode:
        raise OSError(f"curl exit {returncode} (HTTP {code})")
    if detail and code in (404, 410):
        return {"data": None}
    if code != 200:
        raise OSError(f"HTTP {code}")
    return _decode_page(body, detail)
