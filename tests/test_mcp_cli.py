"""End-to-end CLI and live stdio MCP server tests (offline via TABERNA_FIXTURE)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import ImageContent, TextContent

PNG_1X1_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def _make_fixture(path: Path) -> None:
    data = {
        "laptop": {
            "0": {
                "data": [
                    {
                        "id": 201,
                        "title": "ThinkPad T14 Gen 2",
                        "description": "16GB RAM 512GB SSD",
                        "status": "active",
                        "created_time": "2026-12-30T12:00:00+05:00",
                        "url": "https://www.olx.kz/d/obyavlenie/201/",
                        "category": {"id": 38},
                        "location": {
                            "city": {"id": 1, "name": "Алматы"},
                            "district": {"name": "Медеуский район"},
                        },
                        "user": {"id": 77},
                        "business": False,
                        "params": [
                            {
                                "key": "price",
                                "value": {
                                    "value": 180000,
                                    "currency": "KZT",
                                    "type": "price",
                                },
                            }
                        ],
                        "photos": [
                            {
                                "id": 1,
                                "link": "https://apollo.olxcdn.com/v1/files/201/image;s={width}x{height}",
                                "width": 800,
                                "height": 600,
                            }
                        ],
                    }
                ],
                "links": {},
            }
        },
        "offer_details": {"201": "404"},
        "photos": {"*": {"data": PNG_1X1_B64, "mime_type": "image/png"}},
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_cli_workflow(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture.json"
    _make_fixture(fixture)
    env = {
        **os.environ,
        "TABERNA_HOME": str(tmp_path / "home"),
        "TABERNA_FIXTURE": str(fixture),
    }

    def run(*args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "taberna.app", *args],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    doc = run("doctor")
    assert doc["fixture"] is True
    assert isinstance(doc["curl"], dict) and "version" in doc["curl"]

    created = run("plan", json.dumps({"goal": "ThinkPad", "queries": ["laptop"]}))
    pid = created["id"]
    assert run("sync", json.dumps({"plan_id": pid}))["added"] == 1
    assert (
        run(
            "search",
            json.dumps({"plan_id": pid, "query": "thinkpad", "city": "алматы"}),
        )["total"]
        == 1
    )
    assert (
        run("offers", json.dumps({"plan_id": pid, "offer_ids": [201]}))["offers"][0][
            "id"
        ]
        == 201
    )

    # CLI photos --save-dir writes image file to disk.
    save_dir = tmp_path / "saved_photos"
    ph = run(
        "photos",
        json.dumps({"plan_id": pid, "offer_id": 201}),
        "--save-dir",
        str(save_dir),
    )
    assert len(ph["saved_files"]) == 1
    assert Path(ph["saved_files"][0]).read_bytes().startswith(b"\x89PNG")

    # CLI watch with max_runs=1 emits NDJSON event.
    w = run("watch", json.dumps({"plan_id": pid, "max_runs": 1, "budget": 2}))
    assert w["run"] == 1 and w["plan_id"] == pid

    # CLI unblock succeeds cleanly.
    assert run("unblock")["ok"] is True

    # CLI delete_plan removes plan and orphans.
    assert run("delete_plan", json.dumps({"plan_id": pid}))["deleted"] == pid


def test_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture.json"
    _make_fixture(fixture)
    env = {
        **os.environ,
        "TABERNA_HOME": str(tmp_path / "home"),
        "TABERNA_FIXTURE": str(fixture),
    }

    async def exercise() -> None:
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "taberna.app", "mcp"],
            env=env,
        )
        async with (
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            listed = await session.list_tools()
            by_name = {t.name: t for t in listed.tools}
            assert set(by_name) == {
                "plans",
                "plan",
                "delete_plan",
                "sync",
                "search",
                "offers",
                "photos",
                "review",
            }
            assert all(t.output_schema is None for t in listed.tools)
            # Verify safety annotations: plan is non-destructive, delete_plan is destructive.
            assert by_name["plan"].annotations is not None
            assert by_name["plan"].annotations.destructive_hint is False
            assert by_name["delete_plan"].annotations is not None
            assert by_name["delete_plan"].annotations.destructive_hint is True

            def first_json(res) -> dict:
                block = res.content[0]
                assert isinstance(block, TextContent)
                return json.loads(block.text)

            p_res = await session.call_tool(
                "plan", {"goal": "ThinkPad", "queries": ["laptop"]}
            )
            pid = first_json(p_res)["id"]

            s_res = await session.call_tool("sync", {"plan_id": pid, "budget": 5})
            assert first_json(s_res)["added"] == 1

            ph_res = await session.call_tool(
                "photos", {"plan_id": pid, "offer_id": 201}
            )
            assert len(ph_res.content) == 2
            img = ph_res.content[1]
            assert isinstance(img, ImageContent)
            assert base64.b64decode(img.data).startswith(b"\x89PNG")

            r_res = await session.call_tool(
                "review",
                {
                    "plan_id": pid,
                    "items": [{"offer_id": 201, "decision": "match", "note": "ok"}],
                },
            )
            assert first_json(r_res)["saved_count"] == 1

            # Verify live status via sync(verify_ids=[201]) -> removed.
            v_res = await session.call_tool(
                "sync", {"plan_id": pid, "verify_ids": [201]}
            )
            assert first_json(v_res)["removed"] == 1

            # Delete plan cleanly via delete_plan.
            d_res = await session.call_tool("delete_plan", {"plan_id": pid})
            assert first_json(d_res)["deleted"] == pid

            # Tool error returns is_error=True cleanly.
            err = await session.call_tool("search", {"plan_id": 99999})
            assert err.is_error is True

    asyncio.run(exercise())
