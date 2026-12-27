"""Shared TypedDict contracts for internal Taberna records."""

from typing import Any, Literal, TypedDict


class PlanRow(TypedDict):
    id: int
    config: dict[str, Any]
    revision: int
    state: Literal["once", "active", "paused", "deleted"]
    baseline: int
    checked: float | None
    full: float | None
    paused: float | None


class SegmentState(TypedDict, total=False):
    started: float
    last: float
    requests: int
    unique: int
    reported: int | None
    state: str
    reason: str
    skipped_malformed: int
    malformed_offset: int
    failures: int
    offset: int | None


class AccessState(TypedDict, total=False):
    last: float
    retry: float
    blocked: float
