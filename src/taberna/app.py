"""MCP stdio server and minimal CLI entrypoint."""

import argparse
import base64
import functools
import json
import os
import sqlite3
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import PositiveInt, validate_call

from . import __version__, olx
from .db import backup_db, clear_access, connect, dump, home, plan_row, read_access
from .tools import (
    TOOLS,
    Budget,
    PhotoIndices,
    PhotoLimit,
    PhotoMaxDim,
    VerifyIds,
    run_sync,
)

INSTRUCTIONS = (
    files("taberna").joinpath("instructions.md").read_text(encoding="utf-8").strip()
)

_MIME_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def _wrap(fn):
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> str:
        try:
            return dump(fn(*args, **kwargs))
        except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapped


def _build_server():
    import anyio
    from mcp.server.mcpserver import Context, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import (
        CallToolResult,
        ContentBlock,
        ImageContent,
        TextContent,
        ToolAnnotations,
    )

    server = MCPServer(
        "Taberna",
        version=__version__,
        instructions=INSTRUCTIONS,
        log_level="WARNING",
    )

    ro = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    rw = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    destructive = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    )
    ext_ro = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
    ext_rw = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    )
    ann = {
        "plans": ro,
        "search": ro,
        "offers": ro,
        "plan": rw,
        "delete_plan": destructive,
        "review": rw,
        "photos": ext_ro,
        "sync": ext_rw,
    }

    async def sync_tool(
        plan_id: PositiveInt,
        ctx: Context,
        budget: Budget = 15,
        reset: bool = False,
        verify_ids: VerifyIds = None,
    ) -> str:
        def report(done: int, total: int, message: str) -> None:
            anyio.from_thread.run(ctx.report_progress, done, total, message)

        def run() -> dict[str, Any]:
            try:
                return run_sync(
                    plan_id,
                    budget=budget,
                    reset=reset,
                    verify_ids=verify_ids,
                    progress=report,
                )
            except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
                raise ToolError(str(exc)) from exc

        return dump(await anyio.to_thread.run_sync(run))

    async def photos_tool(
        plan_id: PositiveInt,
        offer_id: PositiveInt,
        indices: PhotoIndices = None,
        limit: PhotoLimit = None,
        max_dim: PhotoMaxDim = olx.PHOTO_DEFAULT_MAX_DIM,
    ) -> CallToolResult:
        def run():
            try:
                return olx.load_offer_photos(
                    plan_id, offer_id, indices=indices, limit=limit, max_dim=max_dim
                )
            except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
                raise ToolError(str(exc)) from exc

        meta, images = await anyio.to_thread.run_sync(run)
        blocks: list[ContentBlock] = [TextContent(type="text", text=dump(meta))]
        blocks.extend(
            ImageContent(
                type="image",
                data=base64.b64encode(img.data).decode("ascii"),
                mime_type=img.mime_type,
            )
            for img in images
        )
        return CallToolResult(content=blocks)

    for fn in TOOLS:
        if fn.__name__ == "sync":
            sync_tool.__doc__ = fn.__doc__
            server.tool(name="sync", annotations=ann["sync"], structured_output=False)(
                sync_tool
            )
        elif fn.__name__ == "photos":
            photos_tool.__doc__ = fn.__doc__
            server.tool(
                name="photos", annotations=ann["photos"], structured_output=False
            )(photos_tool)
        else:
            server.tool(
                name=fn.__name__, annotations=ann[fn.__name__], structured_output=False
            )(_wrap(fn))
    return server


def _doctor() -> dict[str, Any]:
    with connect() as db:
        counts = {
            t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("plans", "offers", "history", "plan_items")
        }
        return {
            "version": __version__,
            "home": str(home()),
            "curl": olx.curl_info(),
            "fixture": olx.fixture_path() is not None,
            "access": read_access(db),
            "counts": counts,
        }


def _unblock() -> dict[str, Any]:
    with connect() as db:
        access = clear_access(db)
        return {"ok": True, "access": access}


def _watch(data: dict[str, Any]) -> None:
    plan_id = int(data["plan_id"])
    budget = int(data.get("budget", 5))
    interval = max(10, int(data.get("interval", 300)))
    max_runs = int(data.get("max_runs", 0))
    if plan_id <= 0 or not 1 <= budget <= 100 or max_runs < 0:
        raise ValueError("Invalid watch parameters")
    with connect() as db:
        plan_row(db, plan_id)

    runs = 0
    next_reset = True
    try:
        while True:
            runs += 1
            sleep_for = interval
            try:
                res = run_sync(plan_id, budget=budget, reset=next_reset)
                next_reset = bool(res.get("done"))
                access = res.get("access") or {}
                event: dict[str, Any] = {
                    "run": runs,
                    "ts": round(time.time(), 1),
                    "plan_id": plan_id,
                    "done": res["done"],
                    "remaining_tasks": res["remaining_tasks"],
                    "added": res["added"],
                    "updated": res["updated"],
                    "new_offer_ids": res["new_offer_ids"],
                    "price_drops": res["price_drops"],
                    "error": res["error"],
                }
                if access.get("blocked"):
                    event["stopped"] = "blocked"
                    print(dump(event), flush=True)
                    break
                retry_until = float(access.get("retry", 0.0))
                wait_retry = int(retry_until - time.time()) + 1
                if wait_retry > sleep_for:
                    sleep_for = wait_retry
                print(dump(event), flush=True)
            except (ValueError, OSError, sqlite3.Error) as exc:
                msg = str(exc)
                print(
                    dump(
                        {
                            "run": runs,
                            "ts": round(time.time(), 1),
                            "plan_id": plan_id,
                            "error": msg,
                        }
                    ),
                    flush=True,
                )
                if f"Plan {plan_id} not found" in msg:
                    break
            if max_runs and runs >= max_runs:
                break
            time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass


def _cli_photos(data: dict[str, Any], save_dir: str | None) -> dict[str, Any]:
    def _validate(
        plan_id: PositiveInt,
        offer_id: PositiveInt,
        indices: PhotoIndices = None,
        limit: PhotoLimit = None,
        max_dim: PhotoMaxDim = olx.PHOTO_DEFAULT_MAX_DIM,
    ) -> tuple[dict[str, Any], list[olx.LoadedPhoto]]:
        return olx.load_offer_photos(
            plan_id, offer_id, indices=indices, limit=limit, max_dim=max_dim
        )

    meta, images = validate_call(_validate)(**data)
    if save_dir:
        out_dir = Path(save_dir).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        saved_files: list[str] = []
        oid = meta["offer_id"]
        for img in images:
            ext = _MIME_EXT.get(img.mime_type, "bin")
            dest = out_dir / f"{oid}_{img.index}.{ext}"
            dest.write_bytes(img.data)
            saved_files.append(str(dest))
        meta["saved_files"] = saved_files
    return meta


def main() -> None:
    os.umask(0o077)
    actions = {f.__name__: f for f in TOOLS}
    parser = argparse.ArgumentParser(
        description="Taberna — local OLX.kz search via MCP and CLI"
    )
    parser.add_argument("--version", action="version", version=f"taberna {__version__}")
    parser.add_argument(
        "action", choices=[*actions, "mcp", "doctor", "unblock", "watch", "backup"]
    )
    parser.add_argument(
        "args", nargs="?", help="JSON object (or - for stdin); output path for backup"
    )
    parser.add_argument(
        "--save-dir",
        dest="save_dir",
        help="Directory to save downloaded images (for `photos` CLI action)",
    )
    parsed = parser.parse_args()
    try:
        if parsed.action == "mcp":
            _build_server().run()
            return
        if parsed.action == "doctor":
            print(dump(_doctor()))
            return
        if parsed.action == "unblock":
            print(dump(_unblock()))
            return
        if parsed.action == "backup":
            if not parsed.args:
                raise ValueError("Specify backup destination path")
            dest = backup_db(Path(parsed.args))
            print(dump({"ok": True, "path": str(dest)}))
            return
        raw = sys.stdin.read() if parsed.args == "-" else (parsed.args or "{}")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        if parsed.action == "watch":
            _watch(data)
            return
        if parsed.action == "photos":
            print(dump(_cli_photos(data, parsed.save_dir)))
            return
        result = validate_call(actions[parsed.action])(**data)
        print(dump(result))
    except (ValueError, KeyError, OSError, sqlite3.Error, OverflowError) as exc:
        print(dump({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
