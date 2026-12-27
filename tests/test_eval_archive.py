"""Tests for scripts/mcp_tap.py, scripts/client.py, and scripts/eval_archive.py."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, suppress
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult, ImageContent, TextContent

from scripts import client as mcp_client
from scripts import eval_archive, mcp_tap


def _make_sample_listing(offer_id: int, title: str, price: int) -> dict[str, Any]:
    return {
        "id": offer_id,
        "url": f"https://www.olx.kz/d/obyavlenie/item-{offer_id}.html",
        "title": title,
        "description": f"Good condition {title}",
        "last_refresh_time": "2026-01-10T10:00:00+05:00",
        "created_time": "2026-01-10T09:00:00+05:00",
        "params": [
            {
                "key": "price",
                "name": "Цена",
                "value": {"value": price, "currency": "KZT", "label": f"{price} тг"},
            }
        ],
        "location": {"city": {"id": 68, "name": "Алматы"}},
        "user": {"id": 1001, "name": "Seller"},
        "photos": [],
    }


def _write_fixture(path: Path) -> None:
    payload = {
        "queries": {
            "widget": [_make_sample_listing(101, "Widget Alpha", 10000)],
        },
        "details": {},
        "images": {},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestMcpTapAndClient(unittest.TestCase):
    def test_upstream_error_ignores_pydantic_extra_forbidden(self) -> None:
        validation_err = {
            "content": [
                {
                    "type": "text",
                    "text": "Extra inputs are not permitted [type=extra_forbidden]",
                }
            ],
            "isError": True,
        }
        self.assertFalse(mcp_tap._detect_upstream_error(validation_err, True, None))
        http_403 = {
            "content": [{"type": "text", "text": "HTTP 403 Forbidden from origin"}],
            "isError": True,
        }
        self.assertTrue(mcp_tap._detect_upstream_error(http_403, True, None))

    def test_sanitize_image_block_and_response_chars(self) -> None:
        raw_bytes = b"\x89PNG\r\n\x1a\nfake-image-payload"
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()[:12]
        result = {
            "content": [
                {"type": "text", "text": "hello world"},
                {"type": "image", "mimeType": "image/png", "data": b64},
                {"type": "image", "mime_type": "image/jpeg", "data": b64},
            ],
            "structuredContent": {"huge": "x" * 5000},
        }
        sanitized, resp_chars, image_bytes, image_count = mcp_tap.sanitize_result(
            result
        )
        self.assertEqual(resp_chars, len("hello world"))
        self.assertEqual(image_bytes, len(raw_bytes) * 2)
        self.assertEqual(image_count, 2)
        self.assertEqual(sanitized["content"][1]["bytes"], len(raw_bytes))
        self.assertEqual(sanitized["content"][1]["sha256"], expected_sha)
        self.assertEqual(sanitized["content"][2]["mimeType"], "image/jpeg")
        self.assertNotIn("data", sanitized["content"][1])
        self.assertNotIn("data", sanitized["content"][2])

    def test_client_server_parameters_trace_env_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = str(Path(tmp) / "home")
            fake_trace = str(Path(tmp) / "trace.jsonl")
            with patch.dict(
                os.environ,
                {"TABERNA_HOME": fake_home, "MCP_TAP_TRACE": fake_trace},
                clear=True,
            ):
                params = mcp_client.server_parameters()
            self.assertIn("scripts.mcp_tap", params.args)
            self.assertIn(fake_trace, params.args)
            assert params.env is not None
            self.assertEqual(params.env, {"TABERNA_HOME": fake_home})
            self.assertNotIn("MCP_TAP_TRACE", params.env)

    def test_trace_writer_flush_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "orphan.jsonl"
            writer = mcp_tap._TraceWriter(trace)
            writer.record_client_message(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": "req-1",
                        "method": "tools/call",
                        "params": {"name": "sync", "arguments": {"plan": 1}},
                    }
                ).encode("utf-8")
            )
            writer.close()
            # Late write after close must be a safe no-op
            writer.write_record({"kind": "late"})
            lines = [json.loads(line) for line in trace.read_text().splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["kind"], "orphan")
            self.assertEqual(lines[0]["id"], "req-1")

    def test_client_response_text_handles_multiblock_images(self) -> None:
        result = CallToolResult(
            content=[
                TextContent(type="text", text="Photo summary"),
                ImageContent(type="image", data="YWJjZA==", mime_type="image/jpeg"),
            ]
        )
        self.assertEqual(mcp_client.response_text(result), "Photo summary")
        rendered = mcp_client.format_result(result)
        self.assertIn("Photo summary", rendered)
        self.assertIn("[image image/jpeg 8 b64 chars;", rendered)
        self.assertIn("--save-images", rendered)

    def test_end_to_end_stdio_proxy_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            home_dir.mkdir()
            fixture = tmp_path / "fixture.json"
            trace_path = tmp_path / "trace.jsonl"
            stderr_log = tmp_path / "stderr.log"
            _write_fixture(fixture)

            env = {k: v for k, v in os.environ.items() if not k.startswith("TABERNA_")}
            env["TABERNA_HOME"] = str(home_dir)
            env["TABERNA_FIXTURE"] = str(fixture)

            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-m",
                    "scripts.mcp_tap",
                    "--trace",
                    str(trace_path),
                    "--stderr-log",
                    str(stderr_log),
                    "--",
                    sys.executable,
                    "-m",
                    "taberna.app",
                    "mcp",
                ],
                env=env,
            )

            async def _run() -> None:
                async with Client(params, raise_exceptions=False) as client:
                    await client.list_tools()
                    await client.read_resource("taberna://guide/rules")
                    await client.call_tool(
                        "plan",
                        {
                            "action": "create",
                            "name": "Widgets",
                            "queries": ["widget"],
                            "mode": "personal",
                        },
                    )
                    await client.call_tool("sync", {"plan": 1, "mode": "full"})
                    await client.call_tool("results", {"plan": 1})
                    # Invalid tool arguments -> isError=true
                    await client.call_tool("results", {"plan": -999})
                    # Nonexistent resource -> protocol error
                    with suppress(Exception):
                        await client.read_resource("taberna://guide/does-not-exist")

            asyncio.run(_run())

            lines = [
                json.loads(line)
                for line in trace_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            methods = {
                rec.get("method") for rec in lines if rec.get("kind") == "exchange"
            }
            self.assertTrue(
                "initialize" in methods or "server/discover" in methods,
                f"Expected initialize or server/discover in {methods}",
            )
            self.assertIn("tools/list", methods)
            self.assertIn("resources/read", methods)
            self.assertIn("tools/call", methods)
            self.assertTrue(
                any(
                    rec.get("kind") == "exchange"
                    and rec.get("method") == "resources/read"
                    and rec.get("target") == "taberna://guide/rules"
                    for rec in lines
                )
            )
            self.assertTrue(
                any(
                    rec.get("kind") == "exchange" and rec.get("is_error") is True
                    for rec in lines
                )
            )
            self.assertTrue(
                any(
                    rec.get("kind") == "exchange"
                    and rec.get("protocol_error") is not None
                    for rec in lines
                )
            )


def _create_wal_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA user_version=3")
        conn.execute("CREATE TABLE plans(id INTEGER PRIMARY KEY, config TEXT)")
        conn.execute("CREATE TABLE offers(id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("CREATE TABLE reviews(id INTEGER PRIMARY KEY, result TEXT)")
        conn.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, kind TEXT)")
        conn.execute("CREATE TABLE runs(id INTEGER PRIMARY KEY, todo TEXT, error TEXT)")
        conn.execute("INSERT INTO plans VALUES (1, '{}')")
        conn.execute("INSERT INTO offers VALUES (10, '{}'), (20, '{}')")
        conn.execute("INSERT INTO reviews VALUES (1, '{}')")
        conn.execute("INSERT INTO events VALUES (1, 'new')")
        conn.execute("INSERT INTO runs VALUES (1, '[]', NULL)")
        conn.commit()
    # Keep another connection holding a read transaction so WAL stays populated
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute("INSERT INTO offers VALUES (30, '{}')")
        writer.commit()


def _write_trace(path: Path) -> None:
    records = [
        {
            "kind": "notification",
            "ts": "2026-12-27T00:00:00Z",
            "direction": "server",
            "method": "notifications/progress",
            "params": {"progress": 1},
        },
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:01Z",
            "id": 1,
            "method": "resources/read",
            "target": "taberna://guide/rules",
            "args": None,
            "duration_ms": 5.0,
            "protocol_error": None,
            "is_error": False,
            "upstream_error": False,
            "response_chars": 200,
            "image_bytes": 0,
            "image_count": 0,
            "result": {"contents": [{"text": "guide text"}]},
        },
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:02Z",
            "id": 2,
            "method": "tools/call",
            "target": "results",
            "args": {"plan": 1},
            "duration_ms": 12.5,
            "protocol_error": None,
            "is_error": False,
            "upstream_error": False,
            "response_chars": 500,
            "image_bytes": 0,
            "image_count": 0,
            "result": {
                "content": [{"type": "text", "text": '{"items":[{"id":10}]}'}],
                "structuredContent": {"items": [{"id": 10}]},
            },
        },
        # Duplicate call
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:03Z",
            "id": 3,
            "method": "tools/call",
            "target": "results",
            "args": {"plan": 1},
            "duration_ms": 10.0,
            "protocol_error": None,
            "is_error": False,
            "upstream_error": False,
            "response_chars": 500,
            "image_bytes": 0,
            "image_count": 0,
            "result": {
                "content": [{"type": "text", "text": '{"items":[{"id":10}]}'}],
            },
        },
        # Tool error
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:04Z",
            "id": 4,
            "method": "tools/call",
            "target": "offer",
            "args": {"id": -1},
            "duration_ms": 3.0,
            "protocol_error": None,
            "is_error": True,
            "upstream_error": False,
            "response_chars": 40,
            "image_bytes": 0,
            "image_count": 0,
            "result": {
                "content": [{"type": "text", "text": "Invalid id"}],
                "isError": True,
            },
        },
        # Upstream error
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:05Z",
            "id": 5,
            "method": "tools/call",
            "target": "sync",
            "args": {"plan": 1},
            "duration_ms": 50.0,
            "protocol_error": None,
            "is_error": True,
            "upstream_error": True,
            "response_chars": 60,
            "image_bytes": 0,
            "image_count": 0,
            "result": {
                "content": [{"type": "text", "text": "HTTP 429 Limited"}],
                "isError": True,
            },
        },
        # Protocol error
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:06Z",
            "id": 6,
            "method": "resources/read",
            "target": "taberna://guide/missing",
            "args": None,
            "duration_ms": 1.0,
            "protocol_error": {"code": -32002, "message": "Resource not found"},
            "is_error": False,
            "upstream_error": False,
            "response_chars": 0,
            "image_bytes": 0,
            "image_count": 0,
            "result": None,
        },
        # review exclude + offer_photos (real Taberna schema: items + decision)
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:07Z",
            "id": 7,
            "method": "tools/call",
            "target": "review_batch",
            "args": {
                "plan_id": 1,
                "items": [
                    {"offer_id": 10, "decision": "exclude"},
                    {"offer_id": 20, "decision": "check"},
                ],
            },
            "duration_ms": 4.0,
            "protocol_error": None,
            "is_error": False,
            "upstream_error": False,
            "response_chars": 20,
            "image_bytes": 0,
            "image_count": 0,
            "result": {"content": [{"type": "text", "text": "ok"}]},
        },
        {
            "kind": "exchange",
            "ts": "2026-12-27T00:00:08Z",
            "id": 8,
            "method": "tools/call",
            "target": "offer_photos",
            "args": {"id": 10},
            "duration_ms": 15.0,
            "protocol_error": None,
            "is_error": False,
            "upstream_error": False,
            "response_chars": 30,
            "image_bytes": 1234,
            "image_count": 1,
            "result": {"content": [{"type": "text", "text": "1 photo"}]},
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class TestEvalArchive(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "scripts.eval_archive", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_pack_list_show_compare_unpack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home_dir = root / "home"
            out_root = root / "evals"
            trace_a = root / "trace_a.jsonl"
            trace_b = root / "trace_b.jsonl"
            _create_wal_db(home_dir / "data.sqlite")
            _write_trace(trace_a)
            _write_trace(trace_b)

            # Hold an open read transaction so the newest row stays in -wal during pack
            with closing(sqlite3.connect(home_dir / "data.sqlite")) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM offers").fetchone()
                with closing(sqlite3.connect(home_dir / "data.sqlite")) as writer:
                    writer.execute("INSERT INTO offers VALUES (40, '{}')")
                    writer.commit()
                wal_path = home_dir / "data.sqlite-wal"
                self.assertTrue(wal_path.is_file() and wal_path.stat().st_size > 0)

                res_a = self._run_cli(
                    "pack",
                    "--home",
                    str(home_dir),
                    "--trace",
                    str(trace_a),
                    "--slug",
                    "run-a",
                    "--category",
                    "laptops",
                    "--scenario-id",
                    "sc-1",
                    "--model",
                    "flash",
                    "--prompt",
                    f"Find laptops in {Path.home()}",
                    "--tag",
                    "P1:dup-call",
                    "--out-root",
                    str(out_root),
                )
                self.assertEqual(res_a.returncode, 0, res_a.stderr)
                reader.rollback()

            res_b = self._run_cli(
                "pack",
                "--home",
                str(home_dir),
                "--trace",
                str(trace_b),
                "--slug",
                "run-b",
                "--category",
                "bicycles",
                "--scenario-id",
                "sc-2",
                "--model",
                "helium",
                "--prompt",
                "Find bicycles",
                "--status",
                "incomplete",
                "--out-root",
                str(out_root),
            )
            self.assertEqual(res_b.returncode, 0, res_b.stderr)

            dirs = sorted(p for p in out_root.iterdir() if p.is_dir())
            self.assertEqual(len(dirs), 2)
            run_a_id = next(p.name for p in dirs if "run-a" in p.name)
            run_b_id = next(p.name for p in dirs if "run-b" in p.name)

            meta_a = json.loads((out_root / run_a_id / "meta.json").read_text())
            self.assertEqual(meta_a["bundle_schema_version"], 1)
            self.assertEqual(meta_a["calls_total"], 8)
            self.assertEqual(meta_a["calls_to_first_results"], 1)
            self.assertEqual(meta_a["duplicate_calls"], 1)
            self.assertEqual(meta_a["protocol_errors"], 1)
            self.assertEqual(meta_a["tool_errors"], 2)
            self.assertEqual(meta_a["upstream_errors"], 1)
            self.assertEqual(meta_a["guide_reads"], 1)
            self.assertEqual(meta_a["offer_photos_calls"], 1)
            self.assertEqual(meta_a["review_exclude_count"], 1)
            self.assertEqual(meta_a["db_summary"]["offers"], 4)
            self.assertIn("~", meta_a["prompt"])
            self.assertNotIn(str(Path.home()), meta_a["prompt"])

            # list --last 1 --json and --last 0
            res_list = self._run_cli(
                "list", "--out-root", str(out_root), "--last", "1", "--json"
            )
            self.assertEqual(res_list.returncode, 0, res_list.stderr)
            listed = json.loads(res_list.stdout)
            self.assertEqual(listed["total_runs"], 1)

            res_list_zero = self._run_cli(
                "list", "--out-root", str(out_root), "--last", "0", "--json"
            )
            self.assertEqual(res_list_zero.returncode, 0, res_list_zero.stderr)
            self.assertEqual(json.loads(res_list_zero.stdout)["total_runs"], 0)

            # show by full id
            res_show = self._run_cli("show", run_a_id, "--out-root", str(out_root))
            self.assertEqual(res_show.returncode, 0, res_show.stderr)
            self.assertIn("Errors:", res_show.stdout)
            self.assertIn("Duplicate calls:", res_show.stdout)
            self.assertIn("Heaviest responses:", res_show.stdout)

            # show ambiguous prefix fails cleanly
            prefix = run_a_id[:8]
            res_amb = self._run_cli("show", prefix, "--out-root", str(out_root))
            self.assertNotEqual(res_amb.returncode, 0)
            self.assertIn("Ambiguous run prefix", res_amb.stderr)

            # compare different scenarios warns
            res_cmp = self._run_cli(
                "compare", run_a_id, run_b_id, "--out-root", str(out_root)
            )
            self.assertEqual(res_cmp.returncode, 0, res_cmp.stderr)
            self.assertIn(
                "WARNING: comparing different scenarios/categories", res_cmp.stdout
            )

            # unpack works and refuses overwrite
            dest = root / "unpacked"
            res_unp = self._run_cli(
                "unpack", run_a_id, str(dest), "--out-root", str(out_root)
            )
            self.assertEqual(res_unp.returncode, 0, res_unp.stderr)
            self.assertIn(f"TABERNA_HOME={dest.resolve()}", res_unp.stdout)
            with closing(sqlite3.connect(dest / "data.sqlite")) as conn:
                self.assertEqual(
                    conn.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM offers").fetchone()[0], 4
                )

            res_unp_again = self._run_cli(
                "unpack", run_a_id, str(dest), "--out-root", str(out_root)
            )
            self.assertNotEqual(res_unp_again.returncode, 0)
            self.assertIn("refusing to overwrite", res_unp_again.stderr)

            # Also verify db.sqlite.gz unpacks cleanly with gzip
            with gzip.open(out_root / run_a_id / "db.sqlite.gz", "rb") as fh:
                self.assertTrue(fh.read(16).startswith(b"SQLite format 3"))

    def test_pack_failed_without_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home_dir = root / "empty-home"
            home_dir.mkdir()
            trace = root / "trace.jsonl"
            trace.write_text("", encoding="utf-8")
            out_root = root / "evals"

            res = eval_archive.main(
                [
                    "pack",
                    "--home",
                    str(home_dir),
                    "--trace",
                    str(trace),
                    "--slug",
                    "crash",
                    "--category",
                    "gpu",
                    "--scenario-id",
                    "sc-fail",
                    "--model",
                    "flash",
                    "--prompt",
                    "test",
                    "--status",
                    "failed",
                    "--out-root",
                    str(out_root),
                ]
            )
            self.assertEqual(res, 0)
            run_dir = next(out_root.iterdir())
            meta_path = run_dir / "meta.json"
            meta = json.loads(meta_path.read_text())
            self.assertFalse(meta["db_archived"])
            self.assertEqual(meta["status"], "failed")

            # Unknown bundle_schema_version warns on stderr
            meta["bundle_schema_version"] = 99
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            res_warn = self._run_cli("show", run_dir.name, "--out-root", str(out_root))
            self.assertEqual(res_warn.returncode, 0)
            self.assertIn("WARNING:", res_warn.stderr)
            self.assertIn("bundle_schema_version=99", res_warn.stderr)

    def test_empty_error_excerpt_and_malformed_trace_line(self) -> None:
        excerpt = eval_archive._format_error_excerpt(
            {
                "method": "tools/call",
                "target": "offer",
                "is_error": True,
                "result": {"content": [{"type": "text", "text": "   \n  "}]},
            }
        )
        self.assertEqual(excerpt, "[tool] tools/call(offer): ")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text(
                '{"kind":"notification","method":"x"}\n{truncated\n', encoding="utf-8"
            )
            records = eval_archive._read_trace_records(bad)
            self.assertEqual(len(records), 1)

    def test_mcp_tap_ignores_request_budget_as_upstream_error(self) -> None:
        from scripts import mcp_tap

        self.assertFalse(
            mcp_tap._detect_upstream_error(
                {"structuredContent": {"run": {"error": "request budget"}}},
                False,
                None,
            )
        )
        self.assertFalse(
            mcp_tap._detect_upstream_error(
                {"structuredContent": {"error": "request budget"}},
                False,
                None,
            )
        )
        self.assertTrue(
            mcp_tap._detect_upstream_error(
                {"structuredContent": {"run": {"error": "HTTP 429"}}},
                False,
                None,
            )
        )
        self.assertTrue(
            mcp_tap._detect_upstream_error(
                {
                    "structuredContent": {
                        "run": {"error": "Invalid OLX response: bad payload"}
                    }
                },
                False,
                None,
            )
        )
        self.assertTrue(
            mcp_tap._detect_upstream_error(
                {"structuredContent": {"error": "HTTP 429 rate limit"}},
                False,
                None,
            )
        )

    def test_client_save_images_uses_loaded_indices_and_no_overwrite(self) -> None:
        import base64

        from mcp.types import CallToolResult, ImageContent, TextContent

        from scripts import client

        png = base64.b64encode(b"fake-img").decode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            res1 = CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps({"loaded": [{"index": 0}, {"index": 1}]}),
                    ),
                    ImageContent(type="image", data=png, mime_type="image/jpeg"),
                    ImageContent(type="image", data=png, mime_type="image/jpeg"),
                ]
            )
            res2 = CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps({"loaded": [{"index": 2}, {"index": 3}]}),
                    ),
                    ImageContent(type="image", data=png, mime_type="image/jpeg"),
                    ImageContent(type="image", data=png, mime_type="image/jpeg"),
                ]
            )
            client.format_result(res1, save_images=out_dir, prefix="p1_o10")
            client.format_result(res2, save_images=out_dir, prefix="p1_o10")
            client.format_result(res1, save_images=out_dir, prefix="p1_o20")
            expected = {
                "p1_o10_idx0.jpeg",
                "p1_o10_idx1.jpeg",
                "p1_o10_idx2.jpeg",
                "p1_o10_idx3.jpeg",
                "p1_o20_idx0.jpeg",
                "p1_o20_idx1.jpeg",
            }
            self.assertTrue(expected.issubset({p.name for p in out_dir.iterdir()}))

            # Non-offer_photos avoids silently overwriting existing files.
            generic = CallToolResult(
                content=[ImageContent(type="image", data=png, mime_type="image/jpeg")]
            )
            client.format_result(generic, save_images=out_dir, prefix="0_other")
            client.format_result(generic, save_images=out_dir, prefix="0_other")
            names = {p.name for p in out_dir.iterdir()}
            self.assertIn("0_other_idx0.jpeg", names)
            self.assertIn("0_other_idx0_1.jpeg", names)
