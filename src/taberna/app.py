import argparse
import base64
import functools
import inspect
import json
import os
import sqlite3
import sys
from importlib.resources import files
from typing import Annotated, Any, cast

from pydantic import validate_call

from . import __version__, guides
from .api import TOOLS, StatusOut, plans, status
from .db import connect, dump, plan_row
from .schemas import (
    PHOTO_DEFAULT_MAX_DIM,
    OfferPhotosOut,
    PhotoIndices,
    PhotoLimit,
    PhotoMaxDim,
    PlanId,
    SyncBudget,
    SyncMode,
    TargetOfferId,
    TargetPlanId,
)

INSTRUCTIONS = (
    files("taberna").joinpath("instructions.md").read_text(encoding="utf-8").strip()
)


def _tool_annotations():
    from mcp.types import ToolAnnotations

    read_only = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    idempotent_write = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    destructive_write = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    )
    external_read = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )
    external_sync = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    )
    return {
        "plans": read_only,
        "status": read_only,
        "results": read_only,
        "offer": read_only,
        "offer_photos": external_read,
        "offers": read_only,
        "events": read_only,
        "mark": idempotent_write,
        "review": idempotent_write,
        "review_batch": idempotent_write,
        "plan": destructive_write,
        "watch": destructive_write,
        "sync": external_sync,
    }


def _wrap_tool(fn):
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapped


def _register_sync(server, annotation, doc: str) -> None:
    import anyio
    from mcp.server.mcpserver import Context
    from mcp.server.mcpserver.exceptions import ToolError

    from . import crawl

    async def sync_tool(
        plan_id: PlanId,
        ctx: Context,
        budget: SyncBudget = 8,
        mode: SyncMode = "resume",
    ) -> StatusOut:
        def report(done: int, total: int, message: str) -> None:
            anyio.from_thread.run(ctx.report_progress, done, total, message)

        def run() -> StatusOut:
            try:
                with connect() as db:
                    return cast(
                        "StatusOut",
                        crawl.sync(db, plan_id, budget, mode, progress=report),
                    )
            except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
                raise ToolError(str(exc)) from exc

        return await anyio.to_thread.run_sync(run)

    sync_tool.__doc__ = doc
    server.tool(
        name="sync",
        annotations=annotation,
        structured_output=True,
    )(sync_tool)


def _register_offer_photos(server, annotation, doc: str) -> None:
    import anyio
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, ContentBlock, ImageContent, TextContent

    from . import photos

    async def offer_photos_tool(
        plan_id: TargetPlanId,
        offer_id: TargetOfferId,
        indices: PhotoIndices = None,
        limit: PhotoLimit = None,
        max_dim: PhotoMaxDim = PHOTO_DEFAULT_MAX_DIM,
    ) -> Annotated[CallToolResult, OfferPhotosOut]:
        def run():
            try:
                return photos.load_offer_photos(
                    plan_id,
                    offer_id,
                    indices=indices,
                    limit=limit,
                    max_dim=max_dim,
                )
            except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
                raise ToolError(str(exc)) from exc

        meta, images = await anyio.to_thread.run_sync(run)
        content: list[ContentBlock] = [TextContent(type="text", text=dump(meta))]
        content.extend(
            ImageContent(
                type="image",
                data=base64.b64encode(img.data).decode("ascii"),
                mime_type=img.mime_type,
            )
            for img in images
        )
        return CallToolResult(content=content, structured_content=dict(meta))

    offer_photos_tool.__doc__ = doc
    server.tool(
        name="offer_photos",
        annotations=annotation,
        structured_output=True,
    )(offer_photos_tool)


def _register_resources(server) -> None:
    for uri, (name, description, content) in guides.RESOURCE_GUIDES.items():

        def make_reader(text: str):
            def read_guide() -> str:
                return text

            return read_guide

        server.resource(
            uri,
            name=name,
            description=description,
            mime_type="text/markdown",
        )(make_reader(content))

    @server.resource(
        "taberna://plans",
        name="plans-list",
        description="Current saved plans including paused and archived searches (JSON).",
        mime_type="application/json",
    )
    def read_plans() -> str:
        return dump(plans())

    @server.resource(
        "taberna://plan/{plan_id}",
        name="plan-detail",
        description="Saved configuration and state for a single plan ID (JSON).",
        mime_type="application/json",
    )
    def read_plan(plan_id: str) -> str:
        from mcp.server.mcpserver.exceptions import ResourceNotFoundError

        try:
            with connect() as db:
                return dump(plan_row(db, int(plan_id)))
        except ValueError as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @server.resource(
        "taberna://status/{plan_id}",
        name="plan-status",
        description="Current run status, coverage, gaps, categories_seen, items_in_scope, and pending_reviews for a plan ID (JSON).",
        mime_type="application/json",
    )
    def read_status(plan_id: str) -> str:
        from mcp.server.mcpserver.exceptions import ResourceNotFoundError

        try:
            return dump(status(int(plan_id)))
        except ValueError as exc:
            raise ResourceNotFoundError(str(exc)) from exc


def _register_prompts(server) -> None:
    server.prompt(
        name="search_personal",
        description="End-to-end personal search workflow on OLX.kz with control plan and triage.",
    )(guides.prompt_search_personal)
    server.prompt(
        name="evaluate_resale",
        description="End-to-end Almaty resale evaluation workflow with break-even scenarios.",
    )(guides.prompt_evaluate_resale)
    server.prompt(
        name="triage_queue",
        description="Batch-triage pending listings using offers and review_batch.",
    )(guides.prompt_triage_queue)
    server.prompt(
        name="check_updates",
        description="Check active monitoring status and new events for a plan.",
    )(guides.prompt_check_updates)
    server.prompt(
        name="compare_shortlist",
        description="Compare 2–5 listings in one plan. Pass comma-separated offer_ids.",
    )(guides.prompt_compare_shortlist)


def _build_server():
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    class _StrictMCPServer(MCPServer):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._allowed_args: dict[str, frozenset[str]] = {}

        async def list_tools(self):
            tools = await super().list_tools()
            return [
                t.model_copy(
                    update={
                        "input_schema": {
                            **(t.input_schema or {}),
                            "additionalProperties": False,
                        }
                    }
                )
                for t in tools
            ]

        async def call_tool(
            self,
            name: str,
            arguments: dict[str, Any],
            context: Any = None,
        ):
            allowed = self._allowed_args.get(name)
            if allowed is not None and isinstance(arguments, dict):
                unknown = sorted(set(arguments) - allowed)
                if unknown:
                    allowed_label = ", ".join(sorted(allowed)) or "(none)"
                    raise ToolError(
                        f"Error executing tool {name}: Unexpected argument(s): "
                        f"{', '.join(unknown)}. Allowed: {allowed_label}"
                    )
            return await super().call_tool(name, arguments, context)

    annotations = _tool_annotations()
    server = _StrictMCPServer(
        "Taberna",
        version=__version__,
        instructions=INSTRUCTIONS,
        log_level="WARNING",
    )
    for fn in TOOLS:
        server._allowed_args[fn.__name__] = frozenset(inspect.signature(fn).parameters)
        if fn.__name__ == "sync":
            _register_sync(server, annotations["sync"], fn.__doc__ or "")
            continue
        if fn.__name__ == "offer_photos":
            _register_offer_photos(
                server, annotations["offer_photos"], fn.__doc__ or ""
            )
            continue
        server.tool(
            name=fn.__name__,
            annotations=annotations[fn.__name__],
            structured_output=True,
        )(_wrap_tool(fn))
    _register_resources(server)
    _register_prompts(server)
    return server


def main():
    os.umask(0o077)
    actions = {f.__name__: f for f in TOOLS}
    parser = argparse.ArgumentParser(
        description="Taberna · OLX.kz",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"{k}: {f.__doc__}" for k, f in actions.items()),
    )
    parser.add_argument("--version", action="version", version=f"taberna {__version__}")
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
            _build_server().run()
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
