import inspect
import io
import json
import sys
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from pydantic import TypeAdapter

from taberna import __version__
from taberna.api import TOOLS
from taberna.app import INSTRUCTIONS, _build_server, main

EXPECTED_TOOLS = {
    "plan": ({"config"}, {"replace"}),
    "plans": (set(), set()),
    "watch": ({"plan_id", "action"}, set()),
    "sync": ({"plan_id"}, {"budget", "mode"}),
    "status": ({"plan_id"}, {"run_id"}),
    "results": (
        {"plan_id"},
        {
            "group",
            "text",
            "limit",
            "cursor",
            "new_to_plan",
            "min_price",
            "max_price",
            "category_id",
            "exclude_arranged",
            "sort",
            "compact",
        },
    ),
    "offer": ({"plan_id", "offer_id"}, {"scenario", "include_history"}),
    "offer_photos": ({"plan_id", "offer_id"}, {"indices", "limit", "max_dim"}),
    "offers": ({"plan_id", "offer_ids"}, {"include_details"}),
    "review": (
        {
            "plan_id",
            "offer_id",
            "version",
            "revision",
            "decision",
            "reason",
            "facts",
            "evidence",
            "unit",
        },
        {"question", "conflict", "photo_checked", "duplicate_of"},
    ),
    "review_batch": ({"plan_id", "items"}, set()),
    "mark": ({"plan_id", "offer_id"}, {"note", "favorite", "hidden"}),
    "events": ({"plan_id"}, {"after", "limit"}),
}


class ContractTest(unittest.TestCase):
    def test_tools_list_and_signatures_match_contract(self) -> None:
        actual = {fn.__name__: fn for fn in TOOLS}
        self.assertEqual(set(actual), set(EXPECTED_TOOLS))

        for name, (expected_required, expected_optional) in EXPECTED_TOOLS.items():
            fn = actual[name]
            with self.subTest(tool=name):
                self.assertTrue(
                    fn.__doc__ and fn.__doc__.strip(), f"Missing docstring on {name}"
                )
                sig = inspect.signature(fn)
                required = {
                    p.name
                    for p in sig.parameters.values()
                    if p.default is inspect.Parameter.empty
                }
                optional = {
                    p.name
                    for p in sig.parameters.values()
                    if p.default is not inspect.Parameter.empty
                }
                self.assertEqual(required, expected_required)
                self.assertEqual(optional, expected_optional)
                # Ensure Pydantic can build JSON schema for every tool parameter.
                schema = TypeAdapter(cast("Any", fn)).json_schema()
                self.assertIn("properties", schema)

    def test_mcp_server_registers_exact_tools_and_instructions(self) -> None:
        self.assertTrue(INSTRUCTIONS.strip())
        server = _build_server()
        self.assertEqual(server.instructions, INSTRUCTIONS)
        self.assertTrue(server.version)

        import asyncio

        tools = asyncio.run(server.list_tools())
        by_name = {t.name: t for t in tools}
        by_name_api = {fn.__name__: fn for fn in TOOLS}
        self.assertEqual(set(by_name), set(EXPECTED_TOOLS))
        for name, tool in by_name.items():
            with self.subTest(tool=name):
                self.assertIsNotNone(tool.annotations)
                self.assertIsNotNone(tool.output_schema)
                props = (tool.input_schema or {}).get("properties", {})
                for param_name, prop in props.items():
                    self.assertTrue(
                        prop.get("description"),
                        f"Missing description on {name}.{param_name}",
                    )
        for ro in ("plans", "status", "results", "offer", "offers", "events"):
            self.assertTrue(by_name[ro].annotations.read_only_hint)
            self.assertFalse(by_name[ro].annotations.open_world_hint)
        self.assertTrue(by_name["offer_photos"].annotations.read_only_hint)
        self.assertTrue(by_name["offer_photos"].annotations.open_world_hint)
        self.assertFalse(by_name["offer_photos"].annotations.destructive_hint)
        self.assertTrue(by_name["offer_photos"].annotations.idempotent_hint)
        self.assertTrue(by_name["sync"].annotations.open_world_hint)
        for dest in ("plan", "watch"):
            self.assertTrue(by_name[dest].annotations.destructive_hint)
        for idem in ("mark", "review", "review_batch"):
            self.assertTrue(by_name[idem].annotations.idempotent_hint)
        # Ensure MCP progress Context injection does not leak into sync input_schema
        # and parameter schemas match api.sync exactly (defaults, enums, bounds).
        api_sync_props = {
            k: {pk: pv for pk, pv in v.items() if pk != "title"}
            for k, v in TypeAdapter(cast("Any", by_name_api["sync"]))
            .json_schema()["properties"]
            .items()
        }
        mcp_sync_props = by_name["sync"].input_schema["properties"]
        self.assertEqual(set(mcp_sync_props), {"plan_id", "budget", "mode"})
        self.assertEqual(mcp_sync_props, api_sync_props)
        api_photo_props = {
            k: {pk: pv for pk, pv in v.items() if pk != "title"}
            for k, v in TypeAdapter(cast("Any", by_name_api["offer_photos"]))
            .json_schema()["properties"]
            .items()
        }
        mcp_photo_props = {
            k: {pk: pv for pk, pv in v.items() if pk != "title"}
            for k, v in by_name["offer_photos"].input_schema["properties"].items()
        }
        self.assertEqual(mcp_photo_props, api_photo_props)
        ev_schema = by_name["review"].input_schema["properties"]["evidence"]
        self.assertIsInstance(ev_schema.get("additionalProperties"), dict)

    def test_cli_actions_include_all_tools(self) -> None:
        tool_names = [fn.__name__ for fn in TOOLS]
        self.assertEqual(len(tool_names), len(set(tool_names)))
        stdout = io.StringIO()
        with (
            patch.object(sys, "argv", ["taberna", "--help"]),
            redirect_stdout(stdout),
            self.assertRaises(SystemExit) as ctx,
        ):
            main()
        self.assertEqual(ctx.exception.code, 0)
        help_text = stdout.getvalue()
        for name in (
            *tool_names,
            "mcp",
            "worker",
            "doctor",
            "export",
            "backup",
            "restore",
        ):
            with self.subTest(action=name):
                self.assertIn(name, help_text)

    def test_cli_and_mcp_version_match_project(self) -> None:
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        expected = tomllib.loads(project.read_text())["project"]["version"]
        self.assertEqual(__version__, expected)
        self.assertEqual(_build_server().version, expected)
        stdout = io.StringIO()
        with (
            patch.object(sys, "argv", ["taberna", "--version"]),
            redirect_stdout(stdout),
            self.assertRaises(SystemExit) as ctx,
        ):
            main()
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(stdout.getvalue().strip(), f"taberna {expected}")

    def test_cli_rejects_non_object_json(self) -> None:
        stderr = io.StringIO()
        with (
            patch.object(sys, "argv", ["taberna", "plans", "[]"]),
            redirect_stderr(stderr),
            self.assertRaises(SystemExit) as ctx,
        ):
            main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Expected JSON object", json.loads(stderr.getvalue())["error"])

    def test_cli_dispatches_admin_command(self) -> None:
        stdout = io.StringIO()
        with (
            patch.object(sys, "argv", ["taberna", "doctor"]),
            patch("taberna.ops.command", return_value={"ok": True}) as mock_cmd,
            redirect_stdout(stdout),
        ):
            main()
        mock_cmd.assert_called_once_with("doctor", None)
        self.assertEqual(json.loads(stdout.getvalue()), {"ok": True})

    def test_cli_mcp_runs_server(self) -> None:
        with (
            patch.object(sys, "argv", ["taberna", "mcp"]),
            patch("mcp.server.mcpserver.MCPServer.run") as mock_run,
        ):
            main()
        mock_run.assert_called_once_with()

    def test_mcp_contract_snapshot_matches_server(self) -> None:
        from pathlib import Path

        from scripts.gen_mcp_docs import SNAP_PATH, build_snapshot

        expected = json.loads(Path(SNAP_PATH).read_text(encoding="utf-8"))
        actual = build_snapshot()
        self.assertEqual(
            actual,
            expected,
            "MCP contract changed. Run `make docs-sync` and update instructions.md/guides if needed.",
        )

    def test_instructions_cover_tools_resources_prompts_and_modes(self) -> None:
        import asyncio
        import re
        from pathlib import Path

        from taberna import guides

        server = _build_server()
        tools = asyncio.run(server.list_tools())
        resources = asyncio.run(server.list_resources())
        templates = asyncio.run(server.list_resource_templates())
        prompts = asyncio.run(server.list_prompts())

        for tool in tools:
            with self.subTest(tool=tool.name):
                self.assertIn(tool.name, INSTRUCTIONS)
        for res in resources:
            with self.subTest(resource=str(res.uri)):
                self.assertIn(str(res.uri), INSTRUCTIONS)
        for tpl in templates:
            with self.subTest(template=tpl.uri_template):
                self.assertIn(tpl.uri_template, INSTRUCTIONS)
        for prompt in prompts:
            with self.subTest(prompt=prompt.name):
                self.assertIn(prompt.name, INSTRUCTIONS)
        for mode in ("resume", "full", "fresh", "retry"):
            with self.subTest(sync_mode=mode):
                self.assertIn(mode, INSTRUCTIONS)

        # Reverse anti-drift: every taberna:// URI referenced in instructions,
        # guides, or README must match a registered resource or template.
        registered_uris = {str(r.uri) for r in resources} | {
            t.uri_template for t in templates
        }
        texts = {
            "instructions.md": INSTRUCTIONS,
            "guides.py": Path(guides.__file__).read_text(encoding="utf-8"),
            "README.md": Path("README.md").read_text(encoding="utf-8"),
        }
        for label, text in texts.items():
            for match in re.findall(r"taberna://[a-z0-9_./{}-]+", text):
                uri = match.rstrip(".")
                with self.subTest(source=label, uri=uri):
                    self.assertIn(uri, registered_uris)

    def test_mcp_resource_templates_readable(self) -> None:
        import asyncio
        import os
        import tempfile

        from taberna import api
        from taberna.schemas import Config

        server = _build_server()
        templates = asyncio.run(server.list_resource_templates())
        self.assertEqual(
            {t.uri_template for t in templates},
            {"taberna://plan/{plan_id}", "taberna://status/{plan_id}"},
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"TABERNA_HOME": tmp}),
        ):
            created = api.plan(Config(goal="Widget", queries=["widget"]))
            plan_id = created["id"]
            plan_res = asyncio.run(server.read_resource(f"taberna://plan/{plan_id}"))
            plan_raw = (
                plan_res[0].content
                if hasattr(plan_res[0], "content")
                else str(plan_res[0])
            )
            self.assertEqual(json.loads(plan_raw)["id"], plan_id)

            status_res = asyncio.run(
                server.read_resource(f"taberna://status/{plan_id}")
            )
            status_raw = (
                status_res[0].content
                if hasattr(status_res[0], "content")
                else str(status_res[0])
            )
            self.assertEqual(json.loads(status_raw)["plan"]["id"], plan_id)

            from mcp.server.mcpserver.exceptions import (
                ResourceNotFoundError,
                ToolError,
            )

            with self.assertRaisesRegex(ResourceNotFoundError, "Not found"):
                asyncio.run(server.read_resource("taberna://plan/999"))
            with self.assertRaisesRegex(ResourceNotFoundError, "Not found"):
                asyncio.run(server.read_resource("taberna://status/999"))
            with self.assertRaisesRegex(ToolError, "Not found: offer 999"):
                asyncio.run(
                    server.call_tool("offer", {"plan_id": plan_id, "offer_id": 999})
                )
            with self.assertRaisesRegex(ToolError, "Not found"):
                asyncio.run(server.call_tool("sync", {"plan_id": 999}))

    def test_mcp_resources_and_prompts_readable(self) -> None:
        import asyncio
        import os
        import tempfile

        server = _build_server()
        resources = asyncio.run(server.list_resources())
        self.assertEqual(
            {str(r.uri) for r in resources},
            {
                "taberna://guide/rules",
                "taberna://guide/review-contract",
                "taberna://guide/workflows",
                "taberna://plans",
            },
        )
        for uri in (
            "taberna://guide/rules",
            "taberna://guide/review-contract",
            "taberna://guide/workflows",
        ):
            content = asyncio.run(server.read_resource(uri))
            self.assertTrue(content)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"TABERNA_HOME": tmp}),
        ):
            plans_res = asyncio.run(server.read_resource("taberna://plans"))
            self.assertTrue(plans_res)
            raw = (
                plans_res[0].content
                if hasattr(plans_res[0], "content")
                else str(plans_res[0])
            )
            self.assertEqual(json.loads(raw), {"plans": []})

        prompts = asyncio.run(server.list_prompts())
        self.assertEqual(
            {p.name for p in prompts},
            {"search_personal", "evaluate_resale", "triage_queue", "check_updates"},
        )
        p1 = asyncio.run(server.get_prompt("search_personal", {"goal": "widget"}))
        self.assertTrue(p1.messages)
        p2 = asyncio.run(
            server.get_prompt(
                "search_personal", {"goal": "widget", "budget_kzt": "10000"}
            )
        )
        self.assertIn("10000", str(p2.messages[0].content))
        p3 = asyncio.run(server.get_prompt("evaluate_resale", {"goal": "widget"}))
        self.assertTrue(p3.messages)
        p4 = asyncio.run(
            server.get_prompt(
                "evaluate_resale", {"goal": "widget", "target_profit_kzt": "5000"}
            )
        )
        self.assertIn("5000", str(p4.messages[0].content))
        p5 = asyncio.run(server.get_prompt("triage_queue", {"plan_id": "1"}))
        self.assertIn("plan 1", str(p5.messages[0].content))
        p6 = asyncio.run(server.get_prompt("check_updates", {"plan_id": "1"}))
        self.assertIn("plan 1", str(p6.messages[0].content))

    def test_offer_output_schema_accepts_olx_photo_dicts_and_str_seller_id(
        self,
    ) -> None:
        import asyncio
        import os
        import tempfile

        from taberna import api
        from taberna.schemas import Config

        fixture = {
            "*": {
                "0": {
                    "data": [
                        {
                            "id": 4242,
                            "title": "Sample item with photos",
                            "description": "Working condition",
                            "url": "https://www.olx.kz/d/obyavlenie/test-4242.html",
                            "status": "active",
                            "created_time": "2026-01-01T00:00:00+05:00",
                            "location": {"city": {"id": 1, "name": "Almaty"}},
                            "category": {"id": 458},
                            "user": {"id": "seller-str-1"},
                            "photos": [
                                {
                                    "id": 643242046,
                                    "link": "https://ireland.apollo.olxcdn.com/v1/files/abc/image;s={width}x{height}",
                                    "width": 1200,
                                    "height": 1600,
                                }
                            ],
                            "params": [
                                {
                                    "key": "price",
                                    "value": {
                                        "value": 15000,
                                        "currency": "KZT",
                                        "type": "price",
                                    },
                                }
                            ],
                        }
                    ]
                }
            }
        }
        server = _build_server()
        with tempfile.TemporaryDirectory() as tmp:
            fix = Path(tmp) / "input.json"
            fix.write_text(json.dumps(fixture), encoding="utf-8")
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                plan = api.plan(Config(goal="Photo schema test", queries=["sample"]))
                api.sync(plan["id"], budget=5)
                res = asyncio.run(
                    server.call_tool("offer", {"plan_id": plan["id"], "offer_id": 4242})
                )
        self.assertTrue(res)
