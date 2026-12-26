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


class RunState(TypedDict, total=False):
    id: int
    plan: int
    revision: int
    started: float
    ended: float | None
    mode: str
    requests: int
    todo: list[dict[str, Any]]
    segments: dict[str, SegmentState]
    error: str | None
    unfinished_full: int | None
    unique: int
    gaps: list[str]
    coverage: dict[str, Any]


class AccessState(TypedDict, total=False):
    last: float
    retry: float
    blocked: float


class Analysis(TypedDict, total=False):
    decision: Literal["match", "exclude", "check"]
    reason: str
    facts: dict[str, Any]
    evidence: dict[str, Any]
    question: str
    unit: str
    conflict: bool
