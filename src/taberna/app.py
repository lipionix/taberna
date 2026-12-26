import argparse
import json
import os
import sqlite3
import sys
from importlib.resources import files

from pydantic import validate_call

from .api import TOOLS
from .db import dump

INSTRUCTIONS = (
    files("taberna").joinpath("instructions.md").read_text(encoding="utf-8").strip()
)


def main():
    os.umask(0o077)
    actions = {f.__name__: f for f in TOOLS}
    parser = argparse.ArgumentParser(
        description="Taberna · OLX.kz",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"{k}: {f.__doc__}" for k, f in actions.items()),
    )
    parser.add_argument(
        "action",
        choices=[*actions, "mcp", "worker", "doctor", "export", "backup", "restore"],
    )
    parser.add_argument(
        "args",
        nargs="?",
        help="JSON object (or - for stdin); file path for backup/restore",
    )
    args = parser.parse_args()
    try:
        if args.action == "mcp":
            from mcp.server.mcpserver import MCPServer

            server = MCPServer(
                "Taberna", instructions=INSTRUCTIONS, log_level="WARNING"
            )
            for name, fn in actions.items():
                server.tool(name=name)(fn)
            server.run()
            return
        if args.action in actions:
            data = json.loads(
                sys.stdin.read() if args.args == "-" else args.args or "{}"
            )
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            result = validate_call(actions[args.action])(**data)
        else:
            from .ops import command

            result = command(args.action, args.args)
        print(dump(result))
    except (ValueError, OSError, sqlite3.Error, OverflowError) as e:
        print(dump({"error": str(e)}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
