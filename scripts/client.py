"""Thin stdio MCP client. Pass one JSON [tool, args] per argument."""

import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult, TextContent


def server_parameters() -> StdioServerParameters:
    env = {k: v for k, v in os.environ.items() if k.startswith("TABERNA_")}
    return StdioServerParameters(
        command=sys.executable, args=["-m", "taberna.app", "mcp"], env=env
    )


def response_text(result: CallToolResult) -> str:
    if not result.content or not isinstance(result.content[0], TextContent):
        raise ValueError("Expected an MCP text response")
    return result.content[0].text


async def main():
    async with Client(server_parameters(), raise_exceptions=True) as client:
        if len(sys.argv) == 1:
            print(client.instructions)
            for tool in (await client.list_tools()).tools:
                print(tool.name, tool.description, json.dumps(tool.input_schema))
            return
        for line in sys.argv[1:]:
            name, args = json.loads(line)
            result = await client.call_tool(name, args)
            print(response_text(result), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
