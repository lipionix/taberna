"""Tests for on-demand photo fetching, URL validation, and MCP offer_photos."""

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ImageContent, TextContent

from taberna import api, photos, source
from taberna.app import _build_server, main
from taberna.db import connect
from taberna.providers.olx_kz import OLX_KZ, PHOTO_MAX_URL_LENGTH
from taberna.schemas import Config

# Minimal valid raster signatures for unit tests (no third-party image deps).
JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
)
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
WEBP_BYTES = b"RIFF\x10\x00\x00\x00WEBP" + b"\x00" * 12

JPEG_B64 = base64.b64encode(JPEG_BYTES).decode("ascii")
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")
WEBP_B64 = base64.b64encode(WEBP_BYTES).decode("ascii")


def _curl_result(
    body: bytes,
    code: int = 200,
    content_type: bytes = b"image/jpeg",
    returncode: int = 0,
    stderr: bytes = b"",
) -> MagicMock:
    res = MagicMock()
    res.returncode = returncode
    res.stdout = body + b"\n" + str(code).encode() + b"\n" + content_type + b"\n"
    res.stderr = stderr
    return res


def _listing(oid: int, photo_list: list[dict], *, city_id: int = 1) -> dict:
    return {
        "id": oid,
        "title": f"Sample item {oid}",
        "description": "Working condition",
        "url": f"https://www.olx.kz/d/obyavlenie/test-{oid}.html",
        "status": "active",
        "created_time": "2026-01-01T00:00:00+05:00",
        "location": {"city": {"id": city_id, "name": "Almaty"}},
        "category": {"id": 458},
        "user": {"id": 100},
        "photos": photo_list,
        "params": [
            {
                "key": "price",
                "value": {"value": 15000, "currency": "KZT", "type": "price"},
            }
        ],
    }


def _photo(
    pid: int,
    link: str | None = None,
    width: int | None = 1200,
    height: int | None = 900,
) -> dict:
    return {
        "id": pid,
        "link": link
        if link is not None
        else f"https://ireland.apollo.olxcdn.com/v1/files/p{pid}/image;s={{width}}x{{height}}",
        "width": width,
        "height": height,
    }


class PhotoUrlAndMimeTest(unittest.TestCase):
    def test_resolve_photo_url_scaling_and_static(self) -> None:
        # Landscape downscale
        url, w, h = OLX_KZ.resolve_photo_url(_photo(1, width=4000, height=3000), 1024)
        self.assertEqual((w, h), (1024, 768))
        self.assertIn("s=1024x768", url)

        # Portrait downscale
        url, w, h = OLX_KZ.resolve_photo_url(_photo(2, width=1200, height=1600), 1024)
        self.assertEqual((w, h), (768, 1024))
        self.assertIn("s=768x1024", url)

        # Small photo: no upscale
        url, w, h = OLX_KZ.resolve_photo_url(_photo(3, width=640, height=480), 1024)
        self.assertEqual((w, h), (640, 480))
        self.assertIn("s=640x480", url)

        # Extreme aspect ratio: minimum 1px
        url, w, h = OLX_KZ.resolve_photo_url(_photo(4, width=10000, height=1), 320)
        self.assertEqual((w, h), (320, 1))
        self.assertIn("s=320x1", url)

        # Missing / invalid / bool dimensions fallback to (max_dim, max_dim)
        for bad_dims in ((None, None), (0, 100), (-10, 100), (True, 100)):
            with self.subTest(dims=bad_dims):
                url, w, h = OLX_KZ.resolve_photo_url(
                    _photo(5, width=bad_dims[0], height=bad_dims[1]), 800
                )
                self.assertEqual((w, h), (800, 800))
                self.assertIn("s=800x800", url)

        # Static URL without placeholders
        static_link = "https://frankfurt.apollo.olxcdn.com/v1/files/static/image"
        url, w, h = OLX_KZ.resolve_photo_url(
            _photo(6, link=static_link, width=500, height=400), 1024
        )
        self.assertEqual(url, static_link)
        self.assertEqual((w, h), (500, 400))

        url, w, h = OLX_KZ.resolve_photo_url(
            _photo(7, link=static_link, width=None, height=None), 1024
        )
        self.assertEqual(url, static_link)
        self.assertEqual((w, h), (None, None))

        # Missing / empty / non-string link
        for bad in ({}, {"link": ""}, {"link": 123}, None):
            with self.subTest(photo=bad), self.assertRaises(ValueError):
                OLX_KZ.resolve_photo_url(bad, 1024)  # ty: ignore[invalid-argument-type]

        # Extra template placeholders are rejected by validate_photo_url
        with self.assertRaises(ValueError):
            OLX_KZ.resolve_photo_url(
                _photo(
                    8,
                    link="https://ireland.apollo.olxcdn.com/v1/files/{0.__class__}/image;s={width}x{height}",
                ),
                1024,
            )

    def test_validate_photo_url_allowlist_and_rejection(self) -> None:
        for ok in (
            "https://apollo.olxcdn.com/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com/v1/files/a/image;s=1024x768",
            "https://frankfurt.apollo.olxcdn.com/v1/files/b/image",
            "https://frankfurt.apollo.olxcdn.com:443/v1/files/b-KZ/image;s=1024x768",
            "HTTPS://FRANKFURT.APOLLO.OLXCDN.COM:443/v1/files/b-KZ/image",
        ):
            with self.subTest(ok=ok):
                self.assertEqual(OLX_KZ.validate_photo_url(ok), ok)

        bad_urls = [
            "",
            "https://ireland.apollo.olxcdn.com/" + "a" * PHOTO_MAX_URL_LENGTH,
            "http://ireland.apollo.olxcdn.com/v1/files/a/image",
            "file:///etc/passwd",
            "ftp://ireland.apollo.olxcdn.com/v1/files/a/image",
            "data:image/png;base64,AAAA",
            "https://evil.com/v1/files/a/image",
            "https://apollo.olxcdn.com.evil.com/v1/files/a/image",
            "https://fakeapollo.olxcdn.com/v1/files/a/image",
            "https://production-graphql.eu-sharedservices.olxcdn.com/graphql",
            "https://127.0.0.1/image",
            "https://[::1]/image",
            "https://apollo.olxcdn.com./v1/files/a/image",
            "https://ireland..apollo.olxcdn.com/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com@evil.com/v1/files/a/image",
            "https://user:pass@ireland.apollo.olxcdn.com/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com:8443/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com:80/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com:0443/v1/files/a/image",
            "https://user@ireland.apollo.olxcdn.com:443/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com:/v1/files/a/image",
            "https://ireland.apollo.olxcdn.com/v1/files/a\r\n/image",
            "https://ireland.apollo.olxcdn.com/v1/files/a\x00/image",
            "https://ireland.apollo.olxcdn.com/v1/files/a /image",
            "https://ireland.apollo.olxcdn.com/v1/files/a/image#frag",
            "https://ireland.apollo.olxcdn.com/v1/../etc/passwd",
            "https://ireland.apollo.olxcdn.com/v1/%2e%2e/etc/passwd",
            "https://ireland.apollo.olxcdn.com",
            "https://ireland.apollo.olxcdn.com/v1/files/a/image;s={width}x{height}",
        ]
        for bad in bad_urls:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                OLX_KZ.validate_photo_url(bad)

    def test_detect_mime_and_validate_payload(self) -> None:
        self.assertEqual(source.detect_image_mime(JPEG_BYTES), "image/jpeg")
        self.assertEqual(source.detect_image_mime(PNG_BYTES), "image/png")
        self.assertEqual(source.detect_image_mime(WEBP_BYTES), "image/webp")
        self.assertIsNone(source.detect_image_mime(b"<svg></svg>"))

        # image/jpg header normalized; magic bytes take precedence over allowed header
        self.assertEqual(
            source._validate_image_payload(
                JPEG_BYTES, "image/jpg; charset=utf-8", 1000
            ),
            "image/jpeg",
        )
        self.assertEqual(
            source._validate_image_payload(WEBP_BYTES, "image/jpeg", 1000),
            "image/webp",
        )
        with self.assertRaises(source.MalformedResponse):
            source._validate_image_payload(b"", "image/jpeg", 1000)
        with self.assertRaises(ValueError):
            source._validate_image_payload(JPEG_BYTES, "image/jpeg", 5)
        with self.assertRaises(source.MalformedResponse):
            source._validate_image_payload(b"<html></html>", "text/html", 1000)
        with self.assertRaises(source.MalformedResponse):
            source._validate_image_payload(b"<svg/>", "image/svg+xml", 1000)
        with self.assertRaises(source.MalformedResponse):
            source._validate_image_payload(b"not an image", "image/jpeg", 1000)


class PhotoFetchTransportTest(unittest.TestCase):
    URL = "https://ireland.apollo.olxcdn.com/v1/files/p1/image;s=1024x768"

    def test_fixture_mode_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fix = Path(tmp) / "input.json"
            fixture = {
                "photos": {
                    self.URL: {"data": PNG_B64, "mime_type": "image/png"},
                    "*": {"data": JPEG_B64, "mime_type": "image/jpeg"},
                }
            }
            fix.write_text(json.dumps(fixture), encoding="utf-8")
            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": str(fix)}),
                patch("taberna.source.subprocess.run") as mock_run,
            ):
                data, mime = source.fetch_photo(self.URL)
                self.assertEqual((data, mime), (PNG_BYTES, "image/png"))
                other_url = (
                    "https://ireland.apollo.olxcdn.com/v1/files/p2/image;s=1024x768"
                )
                self.assertEqual(
                    source.fetch_photo(other_url), (JPEG_BYTES, "image/jpeg")
                )
                mock_run.assert_not_called()

            # Error string, missing entry, invalid base64, invalid entry type
            fix.write_text(json.dumps({"photos": {self.URL: "HTTP 404"}}))
            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": str(fix)}),
                self.assertRaisesRegex(OSError, "HTTP 404"),
            ):
                source.fetch_photo(self.URL)

            fix.write_text(json.dumps({"photos": {}}))
            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": str(fix)}),
                self.assertRaisesRegex(OSError, "not found in fixture"),
            ):
                source.fetch_photo(self.URL)

            fix.write_text(
                json.dumps({"photos": {self.URL: {"data": "!!!not-base64!!!"}}})
            )
            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": str(fix)}),
                self.assertRaises(source.MalformedResponse),
            ):
                source.fetch_photo(self.URL)

            fix.write_text(json.dumps({"photos": {self.URL: 123}}))
            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": str(fix)}),
                self.assertRaises(source.MalformedResponse),
            ):
                source.fetch_photo(self.URL)

            with (
                patch.dict(os.environ, {"TABERNA_FIXTURE": "   "}),
                patch("taberna.source.subprocess.run") as mock_run,
                self.assertRaisesRegex(ValueError, "Empty TABERNA_FIXTURE"),
            ):
                source.fetch_photo(self.URL)
                mock_run.assert_not_called()

    def test_live_curl_flags_and_errors(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "TABERNA_FIXTURE"}
        with patch.dict(os.environ, env, clear=True):
            # blocked=True raises Limited without calling curl
            with (
                patch("taberna.source.subprocess.run") as mock_run,
                self.assertRaises(source.Limited),
            ):
                source.fetch_photo(self.URL, blocked=True)
                mock_run.assert_not_called()

            # HTTP 200 success and exact curl flags
            with patch(
                "taberna.source.subprocess.run",
                return_value=_curl_result(WEBP_BYTES, 200, b"image/webp"),
            ) as mock_run:
                data, mime = source.fetch_photo(self.URL, max_bytes=12345)
                self.assertEqual((data, mime), (WEBP_BYTES, "image/webp"))
                args = mock_run.call_args.args[0]
                self.assertEqual(args[:2], ["curl", "-q"])
                self.assertEqual(args[-1], self.URL)
                self.assertIn("--proto", args)
                self.assertEqual(args[args.index("--proto") + 1], "=https")
                self.assertEqual(args[args.index("--max-filesize") + 1], "12345")
                self.assertIn(f"Accept: {source.PHOTO_ACCEPT}", args)
                self.assertNotIn("-L", args)
                self.assertNotIn("--location", args)

            # 429 -> Limited
            with (
                patch(
                    "taberna.source.subprocess.run",
                    return_value=_curl_result(b"", 429, b"text/plain"),
                ),
                self.assertRaises(source.Limited),
            ):
                source.fetch_photo(self.URL)

            # 302 redirect -> OSError
            with (
                patch(
                    "taberna.source.subprocess.run",
                    return_value=_curl_result(b"", 302, b"text/html"),
                ),
                self.assertRaisesRegex(OSError, "redirect blocked"),
            ):
                source.fetch_photo(self.URL)

            # 403 / 404 / 500 -> OSError
            for code in (403, 404, 500):
                with (
                    self.subTest(code=code),
                    patch(
                        "taberna.source.subprocess.run",
                        return_value=_curl_result(b"", code, b"text/plain"),
                    ),
                    self.assertRaisesRegex(OSError, f"HTTP {code}"),
                ):
                    source.fetch_photo(self.URL)

            # CURLE_FILESIZE_EXCEEDED (63) -> ValueError
            with (
                patch(
                    "taberna.source.subprocess.run",
                    return_value=_curl_result(b"", 200, b"image/jpeg", returncode=63),
                ),
                self.assertRaisesRegex(ValueError, "size limit"),
            ):
                source.fetch_photo(self.URL, max_bytes=1000)

            # Arbitrary curl exit code -> OSError
            with (
                patch(
                    "taberna.source.subprocess.run",
                    return_value=_curl_result(b"", 0, b"", returncode=7),
                ),
                self.assertRaisesRegex(OSError, "curl exit 7"),
            ):
                source.fetch_photo(self.URL)

            # Timeout -> OSError
            with (
                patch(
                    "taberna.source.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("curl", 20),
                ),
                self.assertRaisesRegex(OSError, "timed out"),
            ):
                source.fetch_photo(self.URL)


class OfferPhotosOrchestrationTest(unittest.TestCase):
    def setUp(self):
        photos.clear_photo_cache()
        self.addCleanup(photos.clear_photo_cache)

    def test_cache_expiry_fixture_errors_and_budget(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, TABERNA_HOME=tmp),
        ):
            fix = self._setup_fixture(tmp, [_listing(601, [_photo(1), _photo(2)])], {})
            os.environ["TABERNA_FIXTURE"] = str(fix)
            api.plan(Config(goal="Sample", queries=["sample"]))
            api.sync(1)
            del os.environ["TABERNA_FIXTURE"]
            with (
                patch.object(
                    source, "fetch_photo", return_value=(JPEG_BYTES, "image/jpeg")
                ) as fetch,
                patch("taberna.photos.time.monotonic", return_value=10) as now,
            ):
                fetch.side_effect = [OSError("failure"), (JPEG_BYTES, "image/jpeg")]
                self.assertEqual(
                    api.offer_photos(1, 601, indices=[0])["error_count"], 1
                )
                self.assertEqual(
                    api.offer_photos(1, 601, indices=[0])["loaded_count"], 1
                )
                fetch.side_effect = None
                api.offer_photos(1, 601, indices=[0, 1])
                self.assertEqual(fetch.call_count, 3)
                with patch.object(photos, "PHOTO_MAX_TOTAL_BYTES", len(JPEG_BYTES) + 1):
                    meta = api.offer_photos(1, 601, indices=[0, 1])
                    self.assertEqual(meta["loaded_count"], 1)
                    self.assertIn("size limit", meta["errors"][0]["error"])
                self.assertEqual(fetch.call_count, 3)
                with patch.dict(os.environ, TABERNA_FIXTURE=str(fix)):
                    fetch.return_value = (b"fixture", "image/jpeg")
                    api.offer_photos(1, 601, indices=[0])
                self.assertEqual(fetch.call_count, 4)
                self.assertEqual(
                    api.offer_photos(1, 601, indices=[0])["total_bytes"],
                    len(JPEG_BYTES),
                )
                now.return_value = 910
                api.offer_photos(1, 601, indices=[0])
                self.assertEqual(fetch.call_count, 5)

    def test_cache_lru_limits(self):
        for limit in ("_CACHE_COUNT", "_CACHE_BYTES"):
            photos.clear_photo_cache()
            with patch.object(photos, limit, 2):
                for url in ("a", "b"):
                    photos._cache_photo(url, b"x", "image/jpeg")
                self.assertIsNotNone(photos._cached_photo("a", 1))
                photos._cache_photo("c", b"x", "image/jpeg")
                self.assertIsNone(photos._cached_photo("b", 1))
                self.assertIsNotNone(photos._cached_photo("a", 1))

    def _setup_fixture(self, tmp: str, items: list[dict], photo_map: dict) -> Path:
        fix = Path(tmp) / "input.json"
        fixture = {"*": {"0": {"data": items}}, "photos": photo_map}
        fix.write_text(json.dumps(fixture), encoding="utf-8")
        return fix

    def test_selection_partial_errors_and_budget(self) -> None:
        item = _listing(
            501,
            [
                _photo(1),
                _photo(2),
                _photo(3),
                _photo(4),
                _photo(5, link="https://evil.com/bad/{width}x{height}.jpg"),
            ],
        )
        no_photo_item = _listing(502, [])
        photo_map = {
            f"https://ireland.apollo.olxcdn.com/v1/files/p{i}/image;s=960x720": {
                "data": JPEG_B64,
                "mime_type": "image/jpeg",
            }
            for i in (1, 2, 3, 4)
        }
        with tempfile.TemporaryDirectory() as tmp:
            fix = self._setup_fixture(tmp, [item, no_photo_item], photo_map)
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                plan = api.plan(Config(goal="Sample", queries=["sample"]))
                api.sync(plan["id"], budget=5)

                # Default: first 3 photos
                meta, imgs = photos.load_offer_photos(plan["id"], 501, max_dim=960)
                self.assertEqual(meta["requested_indices"], [0, 1, 2])
                self.assertEqual(meta["loaded_count"], 3)
                self.assertEqual(meta["error_count"], 0)
                self.assertEqual([im.index for im in imgs], [0, 1, 2])

                # limit=2
                meta, _ = photos.load_offer_photos(
                    plan["id"], 501, limit=2, max_dim=960
                )
                self.assertEqual(meta["requested_indices"], [0, 1])

                # Deduplication preserving order
                meta, _ = photos.load_offer_photos(
                    plan["id"], 501, indices=[2, 0, 2], max_dim=960
                )
                self.assertEqual(meta["requested_indices"], [2, 0])

                # 4 indices with limit=None fetches all 4 (not capped at 3)
                meta, _ = photos.load_offer_photos(
                    plan["id"], 501, indices=[0, 1, 2, 3], limit=None, max_dim=960
                )
                self.assertEqual(meta["loaded_count"], 4)

                # indices with limit=2 caps to 2
                meta, _ = photos.load_offer_photos(
                    plan["id"], 501, indices=[0, 1, 2, 3], limit=2, max_dim=960
                )
                self.assertEqual(meta["requested_indices"], [0, 1])

                # No photos: default empty, explicit index errors
                meta, imgs = photos.load_offer_photos(plan["id"], 502)
                self.assertEqual((meta["loaded_count"], meta["error_count"]), (0, 0))
                self.assertEqual(imgs, [])
                meta, _ = photos.load_offer_photos(plan["id"], 502, indices=[0])
                self.assertEqual(meta["error_count"], 1)
                self.assertIn("out of range", meta["errors"][0]["error"])

                # Partial errors in one call: valid + disallowed host + out of range + 404
                photo_map_404: dict[str, object] = dict(photo_map)
                photo_map_404[
                    "https://ireland.apollo.olxcdn.com/v1/files/p4/image;s=960x720"
                ] = "HTTP 404"
                self._setup_fixture(tmp, [item, no_photo_item], photo_map_404)
                meta, imgs = photos.load_offer_photos(
                    plan["id"], 501, indices=[0, 4, 9, 3], max_dim=960
                )
                self.assertEqual(meta["loaded_count"], 1)
                self.assertEqual(meta["error_count"], 3)
                self.assertEqual([im.index for im in imgs], [0])
                errs_by_idx = {e["index"]: e["error"] for e in meta["errors"]}
                self.assertIn("Disallowed photo host", errs_by_idx[4])
                self.assertIn("out of range", errs_by_idx[9])
                self.assertIn("HTTP 404", errs_by_idx[3])

                # Total response budget enforced across photos
                with patch("taberna.photos.PHOTO_MAX_TOTAL_BYTES", len(JPEG_BYTES) + 5):
                    meta, _ = photos.load_offer_photos(
                        plan["id"], 501, indices=[0, 1], max_dim=960
                    )
                self.assertEqual(meta["loaded_count"], 1)
                self.assertEqual(meta["error_count"], 1)
                self.assertIn(
                    "Total photo response size limit", meta["errors"][0]["error"]
                )

                # Total budget exhausted before subsequent photo
                with patch("taberna.photos.PHOTO_MAX_TOTAL_BYTES", len(JPEG_BYTES)):
                    meta, _ = photos.load_offer_photos(
                        plan["id"], 501, indices=[0, 1], max_dim=960
                    )
                self.assertEqual(meta["loaded_count"], 1)
                self.assertEqual(meta["error_count"], 1)
                self.assertIn(
                    "Total photo response size limit", meta["errors"][0]["error"]
                )

                # Historical (in_scope=false) listing stays inspectable
                api.plan(
                    Config(goal="Different goal", queries=["other"]),
                    replace=plan["id"],
                )
                meta, _ = photos.load_offer_photos(
                    plan["id"], 501, indices=[0], max_dim=960
                )
                self.assertEqual(meta["loaded_count"], 1)

                # Not found errors
                with self.assertRaisesRegex(ValueError, "Not found"):
                    photos.load_offer_photos(plan["id"], 9999)
                with self.assertRaisesRegex(ValueError, "Not found"):
                    photos.load_offer_photos(9999, 501)

    def test_live_rate_limit_sleep_and_settings_read_only(self) -> None:
        item = _listing(601, [_photo(1), _photo(2), _photo(3)])
        with tempfile.TemporaryDirectory() as tmp:
            fix = self._setup_fixture(tmp, [item], {})
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                plan = api.plan(Config(goal="Sample", queries=["sample"]))
                api.sync(plan["id"], budget=5)

            live_env = {"TABERNA_HOME": tmp}
            with patch.dict(os.environ, live_env, clear=True):
                # 200 then 429 stops loop, sleeps once, leaves settings unchanged
                with (
                    patch(
                        "taberna.source.subprocess.run",
                        side_effect=[
                            _curl_result(JPEG_BYTES, 200, b"image/jpeg"),
                            _curl_result(b"", 429, b"text/plain"),
                        ],
                    ) as mock_run,
                    patch("taberna.photos.time.sleep") as mock_sleep,
                ):
                    meta, _ = photos.load_offer_photos(
                        plan["id"], 601, indices=[0, 1, 2]
                    )
                self.assertEqual(mock_run.call_count, 2)
                mock_sleep.assert_called_once_with(
                    source.PHOTO_REQUEST_INTERVAL_SECONDS
                )
                self.assertEqual(meta["loaded_count"], 1)
                self.assertEqual(meta["error_count"], 2)
                self.assertIn("429", meta["errors"][0]["error"])
                self.assertIn("429", meta["errors"][1]["error"])

                with connect() as db:
                    blocked = db.execute(
                        "select value from settings where key='blocked'"
                    ).fetchone()
                    self.assertIsNone(blocked)
                    db.execute("insert or replace into settings values('blocked', 1)")
                    db.commit()

                # Pre-existing settings.blocked skips curl and sleep completely
                with (
                    patch("taberna.source.subprocess.run") as mock_run,
                    patch("taberna.photos.time.sleep") as mock_sleep,
                ):
                    meta, _ = photos.load_offer_photos(plan["id"], 601, indices=[0, 1])
                mock_run.assert_not_called()
                mock_sleep.assert_not_called()
                self.assertEqual(meta["loaded_count"], 0)
                self.assertEqual(meta["error_count"], 2)

    def test_mcp_and_cli_offer_photos(self) -> None:
        item = _listing(701, [_photo(1), _photo(2)])
        photo_map = {
            "https://ireland.apollo.olxcdn.com/v1/files/p1/image;s=1024x768": {
                "data": JPEG_B64,
                "mime_type": "image/jpeg",
            },
            "https://ireland.apollo.olxcdn.com/v1/files/p2/image;s=1024x768": {
                "data": PNG_B64,
                "mime_type": "image/png",
            },
        }
        server = _build_server()
        with tempfile.TemporaryDirectory() as tmp:
            fix = self._setup_fixture(tmp, [item], photo_map)
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                plan = api.plan(Config(goal="Sample", queries=["sample"]))
                api.sync(plan["id"], budget=5)

                result = asyncio.run(
                    server.call_tool(
                        "offer_photos", {"plan_id": plan["id"], "offer_id": 701}
                    )
                )
                self.assertEqual(len(result.content), 3)
                self.assertIsInstance(result.content[0], TextContent)
                self.assertIsInstance(result.content[1], ImageContent)
                self.assertIsInstance(result.content[2], ImageContent)
                meta = json.loads(result.content[0].text)
                self.assertEqual(meta, result.structured_content)
                self.assertEqual(base64.b64decode(result.content[1].data), JPEG_BYTES)
                self.assertEqual(result.content[1].mime_type, "image/jpeg")
                self.assertEqual(base64.b64decode(result.content[2].data), PNG_BYTES)
                self.assertEqual(result.content[2].mime_type, "image/png")

                # Parameter validation via MCP
                for bad_args in (
                    {"plan_id": plan["id"], "offer_id": 701, "indices": []},
                    {"plan_id": plan["id"], "offer_id": 701, "indices": [-1]},
                    {
                        "plan_id": plan["id"],
                        "offer_id": 701,
                        "indices": [0, 1, 2, 3, 4],
                    },
                    {"plan_id": plan["id"], "offer_id": 701, "limit": 0},
                    {"plan_id": plan["id"], "offer_id": 701, "limit": 5},
                    {"plan_id": plan["id"], "offer_id": 701, "max_dim": 100},
                    {"plan_id": plan["id"], "offer_id": 701, "max_dim": 3000},
                    {"plan_id": plan["id"], "offer_id": 9999},
                ):
                    with self.subTest(bad_args=bad_args), self.assertRaises(ToolError):
                        asyncio.run(server.call_tool("offer_photos", bad_args))

                # CLI prints metadata JSON without base64 payloads
                stdout = io.StringIO()
                payload = json.dumps({"plan_id": plan["id"], "offer_id": 701})
                with (
                    patch.object(sys, "argv", ["taberna", "offer_photos", payload]),
                    redirect_stdout(stdout),
                ):
                    main()
                cli_out = json.loads(stdout.getvalue())
                self.assertEqual(cli_out["loaded_count"], 2)
                self.assertNotIn(JPEG_B64, stdout.getvalue())
                self.assertNotIn(PNG_B64, stdout.getvalue())

    def test_photo_429_persists_retry_and_blocks_until_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            item = _listing(801, [_photo(1)])
            fix = self._setup_fixture(tmp, [item], {})
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                plan = api.plan(Config(goal="Sample", queries=["sample"]))
                api.sync(plan["id"], budget=5)
            with patch.dict(os.environ, {"TABERNA_HOME": tmp}, clear=False):
                os.environ.pop("TABERNA_FIXTURE", None)
                with (
                    patch("taberna.source.time.time", return_value=1000.0),
                    patch(
                        "taberna.source._curl",
                        return_value=(0, b"", 429, b"", b"120"),
                    ) as mock_curl,
                ):
                    meta, imgs = photos.load_offer_photos(plan["id"], 801)
                self.assertEqual(mock_curl.call_count, 1)
                self.assertEqual(meta["loaded_count"], 0)
                self.assertEqual(meta["error_count"], 1)
                self.assertIn("429", meta["errors"][0]["error"])
                self.assertEqual(imgs, [])
                with (
                    patch("taberna.photos.time.time", return_value=1050.0),
                    patch("taberna.source._curl") as mock_curl_retry,
                ):
                    meta2, _ = photos.load_offer_photos(plan["id"], 801)
                mock_curl_retry.assert_not_called()
                self.assertEqual(meta2["error_count"], 1)
                self.assertIn("Retry after", meta2["errors"][0]["error"])

    def test_fixture_path_rejects_empty_string(self) -> None:
        with (
            patch.dict(os.environ, {"TABERNA_FIXTURE": ""}),
            self.assertRaisesRegex(ValueError, "Empty TABERNA_FIXTURE"),
        ):
            source.fixture_path()
