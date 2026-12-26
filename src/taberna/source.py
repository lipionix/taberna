import base64
import json
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

from . import __version__
from .schemas import PHOTO_MAX_BYTES

REQUEST_INTERVAL_SECONDS = 3
RETRY_MIN_SECONDS = 60
RETRY_DEFAULT_SECONDS = 300

PHOTO_ACCEPT = "image/jpeg, image/png, image/webp"
PHOTO_ALLOWED_HOSTS = frozenset({"apollo.olxcdn.com"})
PHOTO_ALLOWED_HOST_SUFFIXES = (".apollo.olxcdn.com",)
PHOTO_ALLOWED_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
PHOTO_REQUEST_INTERVAL_SECONDS = 0.5
PHOTO_MAX_URL_LENGTH = 2048
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class Limited(Exception):
    pass


class MalformedResponse(ValueError):
    """Raised when an external OLX response does not match the expected shape."""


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


def validate_photo_url(url: str) -> str:
    if not isinstance(url, str) or not (1 <= len(url) <= PHOTO_MAX_URL_LENGTH):
        raise ValueError("Invalid photo URL length")
    if (
        any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in url)
        or "{" in url
        or "}" in url
    ):
        raise ValueError("Invalid characters in photo URL")
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError("Photo URL must use https")
    host = parsed.hostname
    if host is None or parsed.netloc.lower() not in (host, f"{host}:443"):
        raise ValueError("Invalid photo URL host or authority")
    if not all(_DNS_LABEL_RE.match(label) for label in host.split(".")):
        raise ValueError("Invalid photo URL hostname")
    if host not in PHOTO_ALLOWED_HOSTS and not any(
        host.endswith(suffix) for suffix in PHOTO_ALLOWED_HOST_SUFFIXES
    ):
        raise ValueError(f"Disallowed photo host: {host}")
    if not parsed.path.startswith("/"):
        raise ValueError("Invalid photo URL path")
    if parsed.fragment:
        raise ValueError("Photo URL fragment is not allowed")
    if ".." in unquote(parsed.path).split("/"):
        raise ValueError("Path traversal in photo URL is not allowed")
    return url


def resolve_photo_url(
    photo: Mapping[str, Any], max_dim: int
) -> tuple[str, int | None, int | None]:
    link = photo.get("link") if isinstance(photo, Mapping) else None
    if not isinstance(link, str) or not link:
        raise ValueError("Missing photo link")
    orig_w = photo.get("width")
    orig_h = photo.get("height")
    valid_dims = (
        type(orig_w) is int and type(orig_h) is int and orig_w > 0 and orig_h > 0
    )
    if "{width}" in link or "{height}" in link:
        if valid_dims:
            if max(orig_w, orig_h) <= max_dim:
                w, h = orig_w, orig_h
            else:
                scale = max_dim / max(orig_w, orig_h)
                w = max(1, round(orig_w * scale))
                h = max(1, round(orig_h * scale))
        else:
            w = h = max_dim
        url = link.replace("{width}", str(w)).replace("{height}", str(h))
        out_w, out_h = w, h
    else:
        url = link
        out_w, out_h = (orig_w, orig_h) if valid_dims else (None, None)
    return validate_photo_url(url), out_w, out_h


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
) -> tuple[bytes, str]:
    validate_photo_url(url)
    fixture = os.getenv("TABERNA_FIXTURE")
    if fixture is not None:
        if not fixture.strip():
            raise ValueError("Empty TABERNA_FIXTURE")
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
        raise Limited("Access denied. Check OLX terms before resetting.")
    returncode, body, code, content_type, _retry_bytes = _curl(
        url,
        accept=PHOTO_ACCEPT,
        max_filesize=max_bytes,
        max_time=12,
        timeout=20,
    )
    if code == 429:
        raise Limited("Photo CDN rate limited (HTTP 429)")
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
