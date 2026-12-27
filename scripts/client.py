"""Thin stdio MCP client. Pass one JSON [tool, args] per argument."""

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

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


def format_result(
    result: CallToolResult,
    *,
    save_images: Path | None = None,
    prefix: str = "image",
) -> str:
    if not result.content:
        raise ValueError("Expected an MCP response with content")
    parts: list[str] = []
    loaded_indices: list[Any] = []
    for block in result.content:
        if isinstance(block, TextContent):
            try:
                payload = json.loads(block.text)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("loaded"), list):
                loaded_indices = [
                    item.get("index")
                    for item in payload["loaded"]
                    if isinstance(item, dict)
                ]
    img_idx = 0
    for block in result.content:
        if isinstance(block, TextContent):
            parts.append(block.text)
        elif isinstance(block, ImageContent):
            mime = getattr(block, "mime_type", None) or getattr(
                block, "mimeType", "image"
            )
            size = len(block.data) if isinstance(block.data, str) else 0
            if save_images is not None and isinstance(block.data, str):
                save_images.mkdir(parents=True, exist_ok=True)
                ext = mime.split("/")[-1].split(";")[0] if "/" in mime else "bin"
                is_offer_photos = bool(loaded_indices)
                idx_label = (
                    loaded_indices[img_idx]
                    if img_idx < len(loaded_indices)
                    and loaded_indices[img_idx] is not None
                    else img_idx
                )
                out_path = save_images / f"{prefix}_idx{idx_label}.{ext}"
                if not is_offer_photos and out_path.exists():
                    suffix = 1
                    while (
                        candidate := save_images
                        / f"{prefix}_idx{idx_label}_{suffix}.{ext}"
                    ).exists():
                        suffix += 1
                    out_path = candidate
                out_path.write_bytes(base64.b64decode(block.data))
                parts.append(f"[image saved: {out_path} ({mime}, {size} b64 chars)]")
                img_idx += 1
            else:
                parts.append(
                    f"[image {mime} {size} b64 chars; CLI does not display images, "
                    "pass --save-images <dir> to save]"
                )
        else:
            raise ValueError(f"Unsupported MCP content block: {type(block).__name__}")
    return "\n".join(parts)


def _format_resource_contents(contents: list[object]) -> str:
    parts: list[str] = []
    for item in contents:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            parts.append(repr(item))
    return "\n".join(parts)


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Thin stdio MCP client. Pass one JSON [tool, args] per argument."
    )
    parser.add_argument("--trace", default=None, help="Path to MCP tap trace file.")
    parser.add_argument(
        "--resource",
        action="append",
        default=[],
        help="Read an MCP resource URI (e.g. taberna://guide/rules).",
    )
    parser.add_argument(
        "--save-images",
        type=Path,
        default=None,
        help="Directory to save ImageContent blocks instead of printing size only.",
    )
    parser.add_argument(
        "calls",
        nargs="*",
        help="Tool calls as JSON arrays, e.g. '[\"plans\", {}]'.",
    )
    args = parser.parse_args()
    async with Client(server_parameters(args.trace), raise_exceptions=True) as client:
        if not args.calls and not args.resource:
            print(client.instructions)
            for tool in (await client.list_tools()).tools:
                print(tool.name, tool.description, json.dumps(tool.input_schema))
            return
        for uri in args.resource:
            res = await client.read_resource(uri)
            print(_format_resource_contents(list(res.contents)), flush=True)
        for call_idx, line in enumerate(args.calls):
            name, tool_args = json.loads(line)
            result = await client.call_tool(name, tool_args)
            if (
                name == "offer_photos"
                and isinstance(tool_args, dict)
                and "plan_id" in tool_args
                and "offer_id" in tool_args
            ):
                prefix = f"p{tool_args['plan_id']}_o{tool_args['offer_id']}"
            else:
                prefix = f"{call_idx}_{name}"
            print(
                format_result(
                    result,
                    save_images=args.save_images,
                    prefix=prefix,
                ),
                flush=True,
            )


if __name__ == "__main__":
    asyncio.run(main())
