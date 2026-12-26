"""A thin stdio MCP client for acceptance testing. One JSON [tool, args] per line."""

import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters


async def main():
    env = {k: v for k, v in os.environ.items() if k.startswith("TABERNA_")}
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "taberna.app", "mcp"], env=env
    )
    async with Client(server, raise_exceptions=True) as client:
        if len(sys.argv) == 1:
            print(client.instructions)
            for tool in (await client.list_tools()).tools:
                print(tool.name, tool.description, json.dumps(tool.input_schema))
            return
        for line in sys.argv[1:]:
            name, args = json.loads(line)
            result = await client.call_tool(name, args)
            print(result.content[0].text, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
