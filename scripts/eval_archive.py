"""Pack, inspect, compare, and unpack local MCP field-eval bundles.

Archives are stored under `.private/evals/<run_id>/` (outside Git and sdist).
This script is stdlib-only and never modifies live `data.sqlite` files.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BUNDLE_SCHEMA_VERSION = 1
DEFAULT_OUT_ROOT = Path(".private/evals")
REPO_ROOT = Path(__file__).resolve().parent.parent
_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)
_SCHEMA_VER_RE = re.compile(r"^SCHEMA_VERSION\s*=\s*(\d+)", re.MULTILINE)
_TRACKED_METHODS = frozenset({"tools/call", "resources/read", "prompts/get"})


def _utc_stamp() -> tuple[str, str]:
    now = datetime.now(UTC)
    return now.isoformat().replace("+00:00", "Z"), now.strftime("%Y%m%dT%H%M%SZ")


def _normalize_text(text: str) -> str:
    repo = str(REPO_ROOT)
    home = str(Path.home())
    out = text.replace(repo, "<repo>")
    if home:
        out = out.replace(home, "~")
    return out


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sanitize_slug(slug: str) -> str:
    cleaned = _SLUG_RE.sub("-", slug.strip()).strip("-_").lower()
    return cleaned or "run"


def _git_info() -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(  # noqa: S603
            ["git", "rev-parse", "--short=7", "HEAD"],  # noqa: S607
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(
            subprocess.check_output(  # noqa: S603
                ["git", "status", "--porcelain"],  # noqa: S607
                cwd=REPO_ROOT,
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        )
        return sha or "nogit", dirty
    except (OSError, subprocess.SubprocessError):
        return "nogit", False


def _read_taberna_version() -> str:
    pyproject = REPO_ROOT / "pyproject.toml"
    if pyproject.is_file():
        match = _VERSION_RE.search(pyproject.read_text(encoding="utf-8"))
        if match:
            return match.group(1)
    return "unknown"


def _read_current_schema_version() -> int | None:
    db_py = REPO_ROOT / "src/taberna/db.py"
    if db_py.is_file():
        match = _SCHEMA_VER_RE.search(db_py.read_text(encoding="utf-8"))
        if match:
            return int(match.group(1))
    return None


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _payload_has_results_or_offer(target: str, payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if target == "results":
        if any(
            isinstance(payload.get(k), list) and payload[k]
            for k in ("results", "items", "offers")
        ):
            return True
        return isinstance(payload.get("total"), int) and payload["total"] > 0
    return bool(payload.get("offer") or payload.get("id") is not None)


def _is_nonempty_results_or_offer(record: dict[str, Any]) -> bool:
    if record.get("method") != "tools/call":
        return False
    target = record.get("target")
    if target not in {"results", "offer"}:
        return False
    if record.get("protocol_error") is not None or record.get("is_error") is True:
        return False
    result = record.get("result")
    if not isinstance(result, dict):
        return False
    if _payload_has_results_or_offer(target, result.get("structuredContent")):
        return True
    content = result.get("content")
    if not isinstance(content, list):
        return False
    for block in content:
        if not (isinstance(block, dict) and isinstance(block.get("text"), str)):
            continue
        text = block["text"].strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return True
        if _payload_has_results_or_offer(target, payload):
            return True
    return False


def _count_review_excludes(record: dict[str, Any]) -> int:
    if record.get("method") != "tools/call":
        return 0
    if record.get("protocol_error") is not None or record.get("is_error") is True:
        return 0
    target = record.get("target")
    args = record.get("args")
    if not isinstance(args, dict):
        return 0
    if target == "review":
        return 1 if args.get("decision") == "exclude" else 0
    if target == "review_batch":
        items = args.get("items")
        if isinstance(items, list):
            return sum(
                1
                for item in items
                if isinstance(item, dict) and item.get("decision") == "exclude"
            )
    return 0


def _read_trace_records(trace_path: Path) -> list[dict[str, Any]]:
    opener = gzip.open if trace_path.suffix == ".gz" else open
    records: list[dict[str, Any]] = []
    with opener(trace_path, "rt", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                print(
                    f"WARNING: skipping malformed JSONL line {line_no} in {trace_path}",
                    file=sys.stderr,
                )
    return records


def _compute_trace_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    calls_by_method: dict[str, int] = {}
    calls_by_tool: dict[str, int] = {}
    response_chars_by_tool: dict[str, int] = {}
    duration_ms_by_tool: dict[str, float] = {}
    seen_tool_calls: set[tuple[str, str]] = set()
    protocol_errors = 0
    tool_errors = 0
    upstream_errors = 0
    duplicate_calls = 0
    guide_reads = 0
    prompt_reads = 0
    offer_photos_calls = 0
    review_exclude_count = 0
    response_chars_total = 0
    response_chars_max = 0
    duration_ms_total = 0.0
    tool_call_index = 0
    calls_to_first_results: int | None = None

    for rec in records:
        if rec.get("kind") != "exchange":
            continue
        method = str(rec.get("method") or "")
        if method not in _TRACKED_METHODS:
            continue
        target = str(rec.get("target") or "")
        calls_by_method[method] = calls_by_method.get(method, 0) + 1
        resp_chars = int(rec.get("response_chars") or 0)
        dur_ms = float(rec.get("duration_ms") or 0.0)
        response_chars_total += resp_chars
        response_chars_max = max(response_chars_max, resp_chars)
        duration_ms_total += dur_ms

        if rec.get("protocol_error") is not None:
            protocol_errors += 1
        if rec.get("is_error") is True:
            tool_errors += 1
        if rec.get("upstream_error") is True:
            upstream_errors += 1

        if (
            method == "resources/read"
            and target.startswith("taberna://guide/")
            and rec.get("protocol_error") is None
            and rec.get("is_error") is not True
        ):
            guide_reads += 1
        elif (
            method == "prompts/get"
            and rec.get("protocol_error") is None
            and rec.get("is_error") is not True
        ):
            prompt_reads += 1
        elif method == "tools/call":
            tool_call_index += 1
            calls_by_tool[target] = calls_by_tool.get(target, 0) + 1
            response_chars_by_tool[target] = (
                response_chars_by_tool.get(target, 0) + resp_chars
            )
            duration_ms_by_tool[target] = round(
                duration_ms_by_tool.get(target, 0.0) + dur_ms, 2
            )
            key = (target, _canonical_json(rec.get("args") or {}))
            if key in seen_tool_calls:
                duplicate_calls += 1
            else:
                seen_tool_calls.add(key)
            if target == "offer_photos":
                offer_photos_calls += 1
            review_exclude_count += _count_review_excludes(rec)
            if calls_to_first_results is None and _is_nonempty_results_or_offer(rec):
                calls_to_first_results = tool_call_index

    return {
        "calls_total": sum(calls_by_method.values()),
        "calls_by_method": calls_by_method,
        "calls_by_tool": calls_by_tool,
        "protocol_errors": protocol_errors,
        "tool_errors": tool_errors,
        "upstream_errors": upstream_errors,
        "calls_to_first_results": calls_to_first_results,
        "duplicate_calls": duplicate_calls,
        "guide_reads": guide_reads,
        "prompt_reads": prompt_reads,
        "response_chars_total": response_chars_total,
        "response_chars_max": response_chars_max,
        "response_chars_by_tool": response_chars_by_tool,
        "offer_photos_calls": offer_photos_calls,
        "review_exclude_count": review_exclude_count,
        "duration_ms_total": round(duration_ms_total, 2),
        "duration_ms_by_tool": duration_ms_by_tool,
    }


def _extract_db_summary(db: sqlite3.Connection) -> tuple[int, dict[str, Any]]:
    schema_version = int(db.execute("PRAGMA user_version").fetchone()[0])
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    summary: dict[str, Any] = {
        "plans": 0,
        "offers": 0,
        "reviews": 0,
        "events": 0,
        "last_run_todo": None,
        "last_run_error": None,
    }
    for name, query in (
        ("plans", "SELECT count(*) FROM plans"),
        ("offers", "SELECT count(*) FROM offers"),
        ("reviews", "SELECT count(*) FROM reviews"),
        ("events", "SELECT count(*) FROM events"),
    ):
        if name in tables:
            summary[name] = int(db.execute(query).fetchone()[0])
    if "runs" in tables:
        row = db.execute(
            "SELECT todo, error FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            raw_todo, raw_error = row[0], row[1]
            if raw_todo is not None:
                try:
                    summary["last_run_todo"] = json.loads(raw_todo)
                except (TypeError, json.JSONDecodeError):
                    summary["last_run_todo"] = raw_todo
            summary["last_run_error"] = raw_error
    return schema_version, summary


def _snapshot_db(src_path: Path, dest_gz: Path) -> tuple[int, dict[str, Any]]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        snap_path = Path(tmp_dir) / "snapshot.sqlite"
        with (
            closing(sqlite3.connect(f"{src_path.as_uri()}?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(snap_path)) as dst,
        ):
            src.backup(dst)
        with closing(sqlite3.connect(snap_path)) as dst:
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute("VACUUM")
            check = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"Snapshot integrity_check failed: {check}")
            schema_version, db_summary = _extract_db_summary(dst)
        with (
            snap_path.open("rb") as src_fh,
            gzip.open(dest_gz, "wb", compresslevel=6) as out_fh,
        ):
            shutil.copyfileobj(src_fh, out_fh)
    return schema_version, db_summary


def _unique_run_dir(out_root: Path, base_id: str) -> tuple[str, Path]:
    candidate_id = base_id
    candidate = out_root / candidate_id
    suffix = 2
    while candidate.exists():
        candidate_id = f"{base_id}-{suffix}"
        candidate = out_root / candidate_id
        suffix += 1
    return candidate_id, candidate


def _resolve_run_dir(out_root: Path, run_ref: str) -> Path:
    if not out_root.is_dir():
        raise SystemExit(f"Archive root does not exist: {out_root}")
    exact = out_root / run_ref
    if exact.is_dir():
        return exact
    matches = sorted(
        p for p in out_root.iterdir() if p.is_dir() and p.name.startswith(run_ref)
    )
    if not matches:
        raise SystemExit(f"Run not found: {run_ref}")
    if len(matches) > 1:
        names = ", ".join(m.name for m in matches)
        raise SystemExit(f"Ambiguous run prefix '{run_ref}': {names}")
    return matches[0]


def _load_meta(run_dir: Path) -> dict[str, Any]:
    meta_path = run_dir / "meta.json"
    if not meta_path.is_file():
        raise SystemExit(f"Missing meta.json in {run_dir}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    ver = meta.get("bundle_schema_version")
    if ver != BUNDLE_SCHEMA_VERSION:
        print(
            f"WARNING: {run_dir.name} uses bundle_schema_version={ver} "
            f"(expected {BUNDLE_SCHEMA_VERSION})",
            file=sys.stderr,
        )
    return meta


def _dir_size_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def cmd_pack(args: argparse.Namespace) -> int:
    home_dir = Path(args.home).expanduser().resolve()
    db_path = home_dir / "data.sqlite"
    if not db_path.is_file() and args.status != "failed":
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        return 1
    trace_path = Path(args.trace).expanduser().resolve()
    if not trace_path.is_file():
        print(f"Error: trace not found at {trace_path}", file=sys.stderr)
        return 1

    records = _read_trace_records(trace_path)
    metrics = _compute_trace_metrics(records)
    git_sha, git_dirty = _git_info()
    created_at, stamp = _utc_stamp()
    slug = _sanitize_slug(args.slug)
    out_root = Path(args.out_root).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)
    run_id, final_dir = _unique_run_dir(out_root, f"{stamp}_{git_sha}_{slug}")
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".tmp-{run_id}-", dir=out_root))

    try:
        db_archived = False
        db_schema_version: int | None = None
        db_summary: dict[str, Any] | None = None
        if db_path.is_file():
            db_schema_version, db_summary = _snapshot_db(
                db_path, tmp_dir / "db.sqlite.gz"
            )
            db_archived = True

        with (
            trace_path.open("rb") as src_fh,
            gzip.open(tmp_dir / "mcp_trace.jsonl.gz", "wb", compresslevel=6) as out_fh,
        ):
            shutil.copyfileobj(src_fh, out_fh)

        if args.stderr_log:
            stderr_src = Path(args.stderr_log).expanduser()
            if stderr_src.is_file() and stderr_src.stat().st_size > 0:
                shutil.copy2(stderr_src, tmp_dir / "stderr.log")

        if args.report:
            report_src = Path(args.report).expanduser()
            if report_src.is_file():
                shutil.copy2(report_src, tmp_dir / "report.md")

        meta: dict[str, Any] = {
            "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
            "run_id": run_id,
            "created_at": created_at,
            "status": args.status,
            "git_sha": git_sha,
            "git_dirty": git_dirty,
            "taberna_version": _read_taberna_version(),
            "python_version": sys.version.split()[0],
            "db_schema_version": db_schema_version,
            "db_archived": db_archived,
            "instructions_sha256": _sha256_file(
                REPO_ROOT / "src/taberna/instructions.md"
            ),
            "mcp_contract_sha256": _sha256_file(
                REPO_ROOT / "tests/mcp_contract.snapshot.json"
            ),
            "scenario_id": args.scenario_id,
            "category": args.category,
            "subagent_model": args.model,
            "prompt": _normalize_text(args.prompt),
            "tags": [_normalize_text(t) for t in args.tag],
            **metrics,
            "db_summary": db_summary,
        }
        (tmp_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_dir, final_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    size_kb = _dir_size_bytes(final_dir) / 1024.0
    print(
        f"Packed {run_id} -> {final_dir} "
        f"({size_kb:.1f} KiB, calls={metrics['calls_total']}, "
        f"errs={metrics['protocol_errors']}/{metrics['tool_errors']}/{metrics['upstream_errors']}, "
        f"db={'yes' if db_archived else 'no'})"
    )
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    out_root = Path(args.out_root).expanduser()
    if not out_root.is_dir():
        print("[]" if args.json else f"No archives found in {out_root}")
        return 0
    run_dirs = sorted(
        (
            p
            for p in out_root.iterdir()
            if p.is_dir() and not p.name.startswith(".tmp-")
        ),
        key=lambda p: p.name,
    )
    if args.last is not None:
        run_dirs = run_dirs[-args.last :] if args.last > 0 else []

    rows: list[dict[str, Any]] = []
    total_bytes = 0
    for rdir in run_dirs:
        if not (rdir / "meta.json").is_file():
            continue
        meta = _load_meta(rdir)
        size_b = _dir_size_bytes(rdir)
        total_bytes += size_b
        rows.append(
            {
                "run_id": meta.get("run_id", rdir.name),
                "status": meta.get("status", "?"),
                "model": meta.get("subagent_model", "?"),
                "category": meta.get("category", "?"),
                "git": f"{meta.get('git_sha', '?')}{'*' if meta.get('git_dirty') else ''}",
                "calls": meta.get("calls_total", 0),
                "errs": (
                    f"{meta.get('protocol_errors', 0)}/"
                    f"{meta.get('tool_errors', 0)}/"
                    f"{meta.get('upstream_errors', 0)}"
                ),
                "dup": meta.get("duplicate_calls", 0),
                "first_res": meta.get("calls_to_first_results"),
                "resp_kb": round(
                    (meta.get("response_chars_total", 0) or 0) / 1024.0, 1
                ),
                "size_kb": round(size_b / 1024.0, 1),
            }
        )

    if args.json:
        print(
            json.dumps(
                {"runs": rows, "total_runs": len(rows), "total_bytes": total_bytes},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    header = (
        f"{'RUN_ID':<34} {'STATUS':<10} {'MODEL':<14} {'CATEGORY':<14} "
        f"{'GIT':<9} {'CALLS':>5} {'P/T/U':>7} {'DUP':>4} {'1ST':>4} {'RESP_KB':>8} {'SIZE_KB':>8}"
    )
    print(header)
    for row in rows:
        first_res = "-" if row["first_res"] is None else str(row["first_res"])
        print(
            f"{row['run_id']:<34} {row['status']:<10} {str(row['model'])[:14]:<14} "
            f"{str(row['category'])[:14]:<14} {row['git']:<9} {row['calls']:>5} "
            f"{row['errs']:>7} {row['dup']:>4} {first_res:>4} "
            f"{row['resp_kb']:>8.1f} {row['size_kb']:>8.1f}"
        )
    print(f"Total: {len(rows)} run(s), {total_bytes / 1024.0:.1f} KiB")
    return 0


def _format_error_excerpt(rec: dict[str, Any]) -> str:
    label = f"{rec.get('method')}({rec.get('target') or ''})"
    proto = rec.get("protocol_error")
    if isinstance(proto, dict):
        return f"[protocol] {label}: {proto.get('code')} {proto.get('message')}"
    parts: list[str] = []
    if rec.get("is_error"):
        parts.append("tool")
    if rec.get("upstream_error"):
        parts.append("upstream")
    msg = ""
    result = rec.get("result")
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    lines = block["text"].strip().splitlines()
                    if lines:
                        msg = lines[0][:140]
                        break
        if not msg:
            structured = result.get("structuredContent")
            if isinstance(structured, dict) and isinstance(structured.get("run"), dict):
                err = structured["run"].get("error")
                if err:
                    msg = str(err)[:140]
    return f"[{'+'.join(parts) or 'err'}] {label}: {msg}"


def _print_trace_details(run_dir: Path) -> None:
    trace_gz = run_dir / "mcp_trace.jsonl.gz"
    if not trace_gz.is_file():
        return
    records = _read_trace_records(trace_gz)
    errors: list[str] = []
    dups: dict[tuple[str, str], int] = {}
    heaviest: list[tuple[int, str]] = []
    for rec in records:
        if rec.get("kind") != "exchange":
            continue
        method = str(rec.get("method") or "")
        target = str(rec.get("target") or "")
        if (
            rec.get("protocol_error") is not None
            or rec.get("is_error") is True
            or rec.get("upstream_error") is True
        ):
            errors.append(_format_error_excerpt(rec))
        if method == "tools/call":
            key = (target, _canonical_json(rec.get("args") or {}))
            dups[key] = dups.get(key, 0) + 1
        chars = int(rec.get("response_chars") or 0)
        if chars > 0:
            heaviest.append((chars, f"{method}({target})"))

    if errors:
        print("Errors:")
        for line in errors[:20]:
            print(f"  - {line}")
    repeated = [(k, v) for k, v in dups.items() if v > 1]
    if repeated:
        print("Duplicate calls:")
        for (tool, args_str), count in sorted(repeated, key=lambda x: -x[1])[:10]:
            print(f"  - {count}x {tool}({args_str[:120]})")
    if heaviest:
        print("Heaviest responses:")
        for chars, label in sorted(heaviest, reverse=True)[:5]:
            print(f"  - {chars:>8} chars  {label}")


def cmd_show(args: argparse.Namespace) -> int:
    run_dir = _resolve_run_dir(Path(args.out_root).expanduser(), args.run_id)
    meta = _load_meta(run_dir)
    print(f"Run: {meta.get('run_id')} [{meta.get('status')}]")
    print(
        f"Scenario: {meta.get('scenario_id')} | Category: {meta.get('category')} "
        f"| Model: {meta.get('subagent_model')}"
    )
    print(
        f"Git: {meta.get('git_sha')}{'*' if meta.get('git_dirty') else ''} | "
        f"Taberna: {meta.get('taberna_version')} | Python: {meta.get('python_version')} | "
        f"DB schema: {meta.get('db_schema_version')}"
    )
    print(f"Prompt: {meta.get('prompt')}")
    if meta.get("tags"):
        print(f"Tags: {', '.join(meta['tags'])}")
    print(
        f"Calls: {meta.get('calls_total')} | First result: {meta.get('calls_to_first_results')} | "
        f"Duplicates: {meta.get('duplicate_calls')} | Guide reads: {meta.get('guide_reads')} | "
        f"Prompt reads: {meta.get('prompt_reads')}"
    )
    print(
        f"Errors (P/T/U): {meta.get('protocol_errors')}/"
        f"{meta.get('tool_errors')}/{meta.get('upstream_errors')}"
    )
    print(
        f"Response chars: total={meta.get('response_chars_total')} "
        f"max={meta.get('response_chars_max')} | Duration: {meta.get('duration_ms_total')} ms"
    )
    print(
        f"offer_photos: {meta.get('offer_photos_calls')} | "
        f"review exclude: {meta.get('review_exclude_count')}"
    )
    if meta.get("db_summary"):
        print(f"DB summary: {json.dumps(meta['db_summary'], ensure_ascii=False)}")
    files = [
        name
        for name in ("db.sqlite.gz", "mcp_trace.jsonl.gz", "report.md", "stderr.log")
        if (run_dir / name).is_file()
    ]
    print(f"Files: {', '.join(files)}")
    _print_trace_details(run_dir)
    return 0


def _fmt_delta(a: Any, b: Any) -> str:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        diff = b - a
        if isinstance(diff, float):
            return f"{diff:+.2f}"
        return f"{diff:+d}"
    return "-"


def cmd_compare(args: argparse.Namespace) -> int:
    out_root = Path(args.out_root).expanduser()
    dir_a = _resolve_run_dir(out_root, args.run_a)
    dir_b = _resolve_run_dir(out_root, args.run_b)
    meta_a = _load_meta(dir_a)
    meta_b = _load_meta(dir_b)

    if meta_a.get("scenario_id") != meta_b.get("scenario_id") or meta_a.get(
        "category"
    ) != meta_b.get("category"):
        print(
            "WARNING: comparing different scenarios/categories "
            f"({meta_a.get('scenario_id')}/{meta_a.get('category')} vs "
            f"{meta_b.get('scenario_id')}/{meta_b.get('category')})"
        )

    print(f"A: {meta_a.get('run_id')}")
    print(f"B: {meta_b.get('run_id')}")
    print(
        f"git_sha: {meta_a.get('git_sha')} -> {meta_b.get('git_sha')} | "
        f"instructions_sha256: "
        f"{str(meta_a.get('instructions_sha256') or '')[:8]} -> "
        f"{str(meta_b.get('instructions_sha256') or '')[:8]}"
    )

    fields = (
        "calls_total",
        "calls_to_first_results",
        "duplicate_calls",
        "protocol_errors",
        "tool_errors",
        "upstream_errors",
        "guide_reads",
        "response_chars_total",
        "response_chars_max",
        "duration_ms_total",
    )
    print(f"{'METRIC':<24} {'A':>12} {'B':>12} {'DELTA':>12}")
    for key in fields:
        va = meta_a.get(key)
        vb = meta_b.get(key)
        print(f"{key:<24} {str(va):>12} {str(vb):>12} {_fmt_delta(va, vb):>12}")

    db_a = meta_a.get("db_summary") or {}
    db_b = meta_b.get("db_summary") or {}
    for key in ("plans", "offers", "reviews", "events"):
        va = db_a.get(key)
        vb = db_b.get(key)
        print(f"db.{key:<21} {str(va):>12} {str(vb):>12} {_fmt_delta(va, vb):>12}")
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    run_dir = _resolve_run_dir(Path(args.out_root).expanduser(), args.run_id)
    meta = _load_meta(run_dir)
    db_gz = run_dir / "db.sqlite.gz"
    if not db_gz.is_file():
        print(f"Error: no db.sqlite.gz in {run_dir}", file=sys.stderr)
        return 1
    dest_dir = Path(args.dest_dir).expanduser().resolve()
    dest_db = dest_dir / "data.sqlite"
    if dest_db.exists():
        print(
            f"Error: refusing to overwrite existing {dest_db}",
            file=sys.stderr,
        )
        return 1
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_db = dest_dir / ".data.sqlite.tmp"
    try:
        with gzip.open(db_gz, "rb") as src_fh, tmp_db.open("wb") as out_fh:
            shutil.copyfileobj(src_fh, out_fh)
        os.replace(tmp_db, dest_db)
    except Exception:
        tmp_db.unlink(missing_ok=True)
        raise

    current_ver = _read_current_schema_version()
    archived_ver = meta.get("db_schema_version")
    if (
        current_ver is not None
        and archived_ver is not None
        and archived_ver != current_ver
    ):
        print(
            f"WARNING: archived db_schema_version={archived_ver} differs from "
            f"current SCHEMA_VERSION={current_ver}",
            file=sys.stderr,
        )
    print(f"Unpacked {db_gz} -> {dest_db}")
    print(f"Hint: TABERNA_HOME={dest_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts.eval_archive",
        description="Pack, list, show, compare, and unpack Taberna MCP field-eval bundles.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pack = sub.add_parser(
        "pack", help="Pack a field-eval run into an archive bundle."
    )
    p_pack.add_argument("--home", required=True, help="TABERNA_HOME directory.")
    p_pack.add_argument("--trace", required=True, help="Path to mcp_trace.jsonl.")
    p_pack.add_argument("--slug", required=True, help="Short slug for run_id.")
    p_pack.add_argument("--category", required=True, help="Evaluated category name.")
    p_pack.add_argument("--scenario-id", required=True, help="Scenario identifier.")
    p_pack.add_argument("--model", required=True, help="Subagent model name.")
    p_pack.add_argument("--prompt", required=True, help="User prompt used in scenario.")
    p_pack.add_argument("--report", default=None, help="Optional report.md path.")
    p_pack.add_argument("--stderr-log", default=None, help="Optional stderr.log path.")
    p_pack.add_argument(
        "--status",
        choices=("completed", "incomplete", "failed"),
        default="completed",
        help="Run completion status.",
    )
    p_pack.add_argument(
        "--tag",
        action="append",
        default=[],
        help="Repeatable tag (e.g. P0:...).",
    )
    p_pack.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    p_pack.set_defaults(func=cmd_pack)

    p_list = sub.add_parser("list", help="List archived eval bundles.")
    p_list.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    p_list.add_argument("--last", type=int, default=None)
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="Show summary and diagnostics for a run.")
    p_show.add_argument("run_id")
    p_show.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    p_show.set_defaults(func=cmd_show)

    p_cmp = sub.add_parser("compare", help="Compare two archived eval runs.")
    p_cmp.add_argument("run_a")
    p_cmp.add_argument("run_b")
    p_cmp.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    p_cmp.set_defaults(func=cmd_compare)

    p_unpack = sub.add_parser(
        "unpack", help="Unpack db.sqlite.gz into dest_dir/data.sqlite."
    )
    p_unpack.add_argument("run_id")
    p_unpack.add_argument("dest_dir")
    p_unpack.add_argument("--out-root", default=str(DEFAULT_OUT_ROOT))
    p_unpack.set_defaults(func=cmd_unpack)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
