"""Transparent stdio JSON-RPC proxy that traces MCP traffic to JSONL.

Usage:
    python -m scripts.mcp_tap --trace <path.jsonl> [--stderr-log <path.log>] [-- <cmd...>]
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import subprocess
import sys
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

DEFAULT_SERVER_CMD = [sys.executable, "-m", "taberna.app", "mcp"]

_UPSTREAM_MARKERS = (
    "http 429",
    "status 429",
    "429 ",
    "rate limit",
    "limited",
    "access denied",
    "http 403",
    "403 forbidden",
    "cloudflare",
    "curl:",
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _extract_target_and_args(
    method: str, params: Any
) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(params, dict):
        return None, None
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        return (
            name if isinstance(name, str) else None,
            args if isinstance(args, dict) else {},
        )
    if method == "resources/read":
        uri = params.get("uri")
        return uri if isinstance(uri, str) else None, None
    if method == "prompts/get":
        name = params.get("name")
        args = params.get("arguments")
        return (
            name if isinstance(name, str) else None,
            args if isinstance(args, dict) else None,
        )
    return None, None


def _sanitize_image_block(block: dict[str, Any]) -> tuple[dict[str, Any], int]:
    mime = block.get("mimeType") or block.get("mime_type") or "application/octet-stream"
    raw_data = block.get("data")
    decoded_len = 0
    digest = ""
    if isinstance(raw_data, str):
        try:
            payload = base64.b64decode(raw_data, validate=False)
            decoded_len = len(payload)
            digest = hashlib.sha256(payload).hexdigest()[:12]
        except (binascii.Error, ValueError):
            decoded_len = len(raw_data)
            digest = hashlib.sha256(
                raw_data.encode("utf-8", errors="replace")
            ).hexdigest()[:12]
    elif isinstance(raw_data, bytes):
        decoded_len = len(raw_data)
        digest = hashlib.sha256(raw_data).hexdigest()[:12]
    return (
        {
            "type": "image",
            "mimeType": str(mime),
            "bytes": decoded_len,
            "sha256": digest,
        },
        decoded_len,
    )


def _sanitize_content_list(items: list[Any]) -> tuple[list[Any], int, int, int]:
    sanitized: list[Any] = []
    text_chars = 0
    image_bytes = 0
    image_count = 0
    for item in items:
        if not isinstance(item, dict):
            sanitized.append(item)
            continue
        if item.get("type") == "image":
            clean, byte_len = _sanitize_image_block(item)
            sanitized.append(clean)
            image_bytes += byte_len
            image_count += 1
        elif item.get("type") == "text" and isinstance(item.get("text"), str):
            text_chars += len(item["text"])
            sanitized.append(item)
        else:
            sanitized.append(item)
    return sanitized, text_chars, image_bytes, image_count


def _sanitize_resources_contents(items: list[Any]) -> tuple[list[Any], int, int, int]:
    sanitized: list[Any] = []
    text_chars = 0
    image_bytes = 0
    image_count = 0
    for item in items:
        if not isinstance(item, dict):
            sanitized.append(item)
            continue
        if isinstance(item.get("text"), str):
            text_chars += len(item["text"])
            sanitized.append(item)
        elif isinstance(item.get("blob"), str):
            try:
                blob_len = len(base64.b64decode(item["blob"], validate=False))
            except (binascii.Error, ValueError):
                blob_len = len(item["blob"])
            clean = {k: v for k, v in item.items() if k != "blob"}
            clean["blob_bytes"] = blob_len
            sanitized.append(clean)
            image_bytes += blob_len
        else:
            sanitized.append(item)
    return sanitized, text_chars, image_bytes, image_count


def sanitize_result(result: Any) -> tuple[Any, int, int, int]:
    """Return (sanitized_result, response_chars, image_bytes, image_count)."""
    if not isinstance(result, dict):
        return result, 0, 0, 0
    out = dict(result)
    text_chars = 0
    image_bytes = 0
    image_count = 0
    if isinstance(result.get("content"), list):
        clean, text_chars, image_bytes, image_count = _sanitize_content_list(
            result["content"]
        )
        out["content"] = clean
    elif isinstance(result.get("contents"), list):
        clean, text_chars, image_bytes, image_count = _sanitize_resources_contents(
            result["contents"]
        )
        out["contents"] = clean
    elif isinstance(result.get("messages"), list):
        for msg in result["messages"]:
            if isinstance(msg, dict) and isinstance(msg.get("content"), dict):
                content = msg["content"]
                if content.get("type") == "text" and isinstance(
                    content.get("text"), str
                ):
                    text_chars += len(content["text"])
    return out, text_chars, image_bytes, image_count


def _detect_upstream_error(
    sanitized_result: Any, is_error: bool, protocol_error: Any
) -> bool:
    haystack_parts: list[str] = []
    if isinstance(sanitized_result, dict):
        structured = sanitized_result.get("structuredContent")
        if isinstance(structured, dict):
            run = structured.get("run")
            if isinstance(run, dict):
                run_error = run.get("error")
                if run_error and run_error != "request budget":
                    return True
            top_error = structured.get("error")
            if top_error and top_error != "request budget":
                haystack_parts.append(str(top_error))
        if is_error:
            content = sanitized_result.get("content")
            if isinstance(content, list):
                haystack_parts.extend(
                    block["text"]
                    for block in content
                    if isinstance(block, dict) and isinstance(block.get("text"), str)
                )
    if isinstance(protocol_error, dict) and protocol_error.get("message"):
        haystack_parts.append(str(protocol_error["message"]))
    if not haystack_parts:
        return False
    lowered = " ".join(haystack_parts).casefold()
    return any(marker in lowered for marker in _UPSTREAM_MARKERS)


class _TraceWriter:
    def __init__(self, trace_path: Path) -> None:
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        self._file = trace_path.open("a", encoding="utf-8")
        self._lock = threading.Lock()
        self._pending: dict[
            int | str, tuple[str, str | None, dict[str, Any] | None, float]
        ] = {}

    def write_record(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            if self._file.closed:
                return
            self._file.write(line)
            self._file.flush()

    def record_client_message(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        method = msg.get("method")
        if not isinstance(method, str):
            return
        msg_id = msg.get("id")
        if msg_id is None:
            self.write_record(
                {
                    "kind": "notification",
                    "ts": _utc_now_iso(),
                    "direction": "client",
                    "method": method,
                    "params": msg.get("params"),
                }
            )
            return
        if isinstance(msg_id, (int, str)) and not isinstance(msg_id, bool):
            target, args = _extract_target_and_args(method, msg.get("params"))
            with self._lock:
                self._pending[msg_id] = (method, target, args, time.monotonic())

    def record_server_message(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        msg_id = msg.get("id")
        if msg_id is None:
            method = msg.get("method")
            if isinstance(method, str):
                self.write_record(
                    {
                        "kind": "notification",
                        "ts": _utc_now_iso(),
                        "direction": "server",
                        "method": method,
                        "params": msg.get("params"),
                    }
                )
            return
        if not isinstance(msg_id, (int, str)) or isinstance(msg_id, bool):
            return
        with self._lock:
            pending = self._pending.pop(msg_id, None)
        if pending is None:
            return
        method, target, args, started = pending
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        error = msg.get("error")
        has_protocol_error = error is not None
        raw_result = msg.get("result")
        sanitized_result, response_chars, image_bytes, image_count = sanitize_result(
            raw_result
        )
        is_error = bool(
            isinstance(sanitized_result, dict)
            and sanitized_result.get("isError") is True
        )
        upstream_error = _detect_upstream_error(sanitized_result, is_error, error)
        self.write_record(
            {
                "kind": "exchange",
                "ts": _utc_now_iso(),
                "id": msg_id,
                "method": method,
                "target": target,
                "args": args,
                "duration_ms": duration_ms,
                "protocol_error": error if has_protocol_error else None,
                "is_error": is_error,
                "upstream_error": upstream_error,
                "response_chars": response_chars,
                "image_bytes": image_bytes,
                "image_count": image_count,
                "result": sanitized_result if raw_result is not None else None,
            }
        )

    def flush_orphans(self) -> None:
        now = time.monotonic()
        with self._lock:
            items = list(self._pending.items())
            self._pending.clear()
        for msg_id, (method, target, args, started) in items:
            self.write_record(
                {
                    "kind": "orphan",
                    "ts": _utc_now_iso(),
                    "id": msg_id,
                    "method": method,
                    "target": target,
                    "args": args,
                    "duration_ms": round((now - started) * 1000.0, 2),
                }
            )

    def close(self) -> None:
        self.flush_orphans()
        with self._lock:
            self._file.close()


def _pump_client_to_child(src: BinaryIO, dst: BinaryIO, writer: _TraceWriter) -> None:
    try:
        while True:
            line = src.readline()
            if not line:
                break
            writer.record_client_message(line)
            dst.write(line)
            dst.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        with suppress(OSError):
            dst.close()


def _pump_child_to_client(src: BinaryIO, dst: BinaryIO, writer: _TraceWriter) -> None:
    try:
        while True:
            line = src.readline()
            if not line:
                break
            writer.record_server_message(line)
            dst.write(line)
            dst.flush()
    except (BrokenPipeError, OSError):
        pass


def _pump_stderr(src: BinaryIO, dst: BinaryIO, log_file: BinaryIO | None) -> None:
    try:
        while True:
            chunk = src.readline()
            if not chunk:
                break
            dst.write(chunk)
            dst.flush()
            if log_file is not None:
                log_file.write(chunk)
                log_file.flush()
    except (BrokenPipeError, OSError):
        pass


def _split_argv(argv: list[str]) -> tuple[list[str], list[str]]:
    if "--" in argv:
        idx = argv.index("--")
        return argv[:idx], argv[idx + 1 :]
    return argv, []


def run_proxy(trace_path: Path, stderr_log: Path | None, server_cmd: list[str]) -> int:
    writer = _TraceWriter(trace_path)
    log_handle: BinaryIO | None = None
    if stderr_log is not None:
        stderr_log.parent.mkdir(parents=True, exist_ok=True)
        log_handle = stderr_log.open("ab")

    try:
        proc = subprocess.Popen(  # noqa: S603
            server_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None  # noqa: S101
        assert proc.stdout is not None  # noqa: S101
        assert proc.stderr is not None  # noqa: S101

        t_in = threading.Thread(
            target=_pump_client_to_child,
            args=(sys.stdin.buffer, proc.stdin, writer),
            daemon=True,
        )
        t_out = threading.Thread(
            target=_pump_child_to_client,
            args=(proc.stdout, sys.stdout.buffer, writer),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_pump_stderr,
            args=(proc.stderr, sys.stderr.buffer, log_handle),
            daemon=True,
        )
        t_in.start()
        t_out.start()
        t_err.start()

        returncode = proc.wait()
        t_out.join(timeout=5.0)
        t_err.join(timeout=5.0)
        t_in.join(timeout=0.5)
        return returncode
    finally:
        writer.close()
        if log_handle is not None:
            log_handle.close()


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    own_argv, cmd_argv = _split_argv(raw_argv)
    parser = argparse.ArgumentParser(
        prog="scripts.mcp_tap",
        description="Transparent stdio JSON-RPC proxy tracing MCP traffic to JSONL.",
    )
    parser.add_argument(
        "--trace",
        type=Path,
        required=True,
        help="Path to output JSONL trace file.",
    )
    parser.add_argument(
        "--stderr-log",
        type=Path,
        default=None,
        help="Optional path to tee server stderr output.",
    )
    args = parser.parse_args(own_argv)
    server_cmd = cmd_argv if cmd_argv else list(DEFAULT_SERVER_CMD)
    return run_proxy(args.trace, args.stderr_log, server_cmd)


if __name__ == "__main__":
    raise SystemExit(main())
