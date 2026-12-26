import inspect
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, cast
from unittest.mock import patch

from mcp.server.mcpserver import MCPServer
from pydantic import TypeAdapter

from taberna.api import TOOLS
from taberna.app import INSTRUCTIONS, main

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
        server = MCPServer("Taberna", instructions=INSTRUCTIONS, log_level="WARNING")
        for fn in TOOLS:
            server.tool(name=fn.__name__)(fn)
        self.assertEqual(server.instructions, INSTRUCTIONS)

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
