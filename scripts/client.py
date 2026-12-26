"""Thin stdio MCP client. Pass one JSON [tool, args] per argument."""

import argparse
import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult, ImageContent, TextContent


def server_parameters(trace_path: str | None = None) -> StdioServerParameters:
    env = {k: v for k, v in os.environ.items() if k.startswith("TABERNA_")}
    trace = trace_path or os.environ.get("MCP_TAP_TRACE")
    if trace:
        return StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "scripts.mcp_tap",
                "--trace",
                trace,
                "--",
                sys.executable,
                "-m",
                "taberna.app",
                "mcp",
            ],
            env=env,
        )
    return StdioServerParameters(
        command=sys.executable, args=["-m", "taberna.app", "mcp"], env=env
    )


def response_text(result: CallToolResult) -> str:
    if not result.content:
        raise ValueError("Expected an MCP response with content")
    parts = [block.text for block in result.content if isinstance(block, TextContent)]
    if not parts:
        raise ValueError("Expected an MCP text response")
    return "\n".join(parts)


def format_result(result: CallToolResult) -> str:
    if not result.content:
        raise ValueError("Expected an MCP response with content")
    parts: list[str] = []
    for block in result.content:
        if isinstance(block, TextContent):
            parts.append(block.text)
        elif isinstance(block, ImageContent):
            mime = getattr(block, "mime_type", None) or getattr(
                block, "mimeType", "image"
            )
            size = len(block.data) if isinstance(block.data, str) else 0
            parts.append(f"[image {mime} {size} b64 chars]")
        else:
            raise ValueError(f"Unsupported MCP content block: {type(block).__name__}")
    return "\n".join(parts)


async def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--trace", default=None)
    args, calls = parser.parse_known_args()
    async with Client(server_parameters(args.trace), raise_exceptions=True) as client:
        if not calls:
            print(client.instructions)
            for tool in (await client.list_tools()).tools:
                print(tool.name, tool.description, json.dumps(tool.input_schema))
            return
        for line in calls:
            name, tool_args = json.loads(line)
            result = await client.call_tool(name, tool_args)
            print(format_result(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
