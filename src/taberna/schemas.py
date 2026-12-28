"""Shared Pydantic schemas, parameter aliases, and output contracts for CLI/MCP."""

import re
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)

from .types import AccessState, PlanRow

Text = Annotated[str, Field(min_length=1, max_length=500)]
Pattern = Annotated[str, Field(min_length=1, max_length=200)]
Unit = Literal["unknown", "piece", "kit", "pair", "body"]
FactValue = str | int | float | bool | None

_BRACE_QUANT = re.compile(r"\{(\d+)(?:,(\d*))?\}")

OFFER_LIST_LIMIT = 20
OFFER_REVIEWS_LIMIT = 10
VIEW_TTL_SECONDS = 900
SEEN_IDS_LIMIT = 1000

PHOTO_DEFAULT_LIMIT = 3
PHOTO_MAX_COUNT = 4
PHOTO_DEFAULT_MAX_DIM = 1024
PHOTO_MIN_DIM = 320
PHOTO_MAX_DIM = 1600
PHOTO_MAX_BYTES = 2_000_000
PHOTO_MAX_TOTAL_BYTES = 5_000_000


class EvidenceItem(TypedDict):
    quote: Annotated[
        str,
        Field(description="Exact quote from title, description, or params."),
    ]
    source: NotRequired[
        Annotated[
            str,
            Field(description="Origin field such as title, description, or param key."),
        ]
    ]
    value: NotRequired[
        Annotated[FactValue, Field(description="Normalized value backed by the quote.")]
    ]


EvidenceValue = str | EvidenceItem | list[str | EvidenceItem]

# Shared tool parameter aliases (reused by api.py, app.py, and ReviewBatchItem).
PlanId = Annotated[PositiveInt, Field(description="Plan ID.")]
TargetPlanId = Annotated[PositiveInt, Field(description="Target plan ID.")]
OfferId = Annotated[PositiveInt, Field(description="Listing ID.")]
SeenId = Annotated[int, Field(gt=0, strict=True)]
TargetOfferId = Annotated[PositiveInt, Field(description="Target listing ID.")]
SyncBudget = Annotated[
    int,
    Field(ge=1, le=100, description="Max HTTP requests in this call."),
]
SyncMode = Annotated[
    Literal["resume", "full", "fresh", "retry"],
    Field(
        description="resume unfinished; full restart; fresh overlapping first pages; retry unresolved segments."
    ),
]
ReviewDecision = Annotated[
    Literal["match", "exclude", "check"],
    Field(description="Verdict; must be 'check' when conflict=true."),
]
ReviewReason = Annotated[Text, Field(description="Explanation.")]
ReviewFacts = Annotated[
    dict[str, FactValue],
    Field(description="Facts; known price_unit must match unit."),
]
ReviewEvidence = Annotated[
    dict[str, EvidenceValue],
    Field(
        description="Fact key -> quote string, {quote, source?, value?}, or list.",
        examples=[
            {
                "condition": "working",
                "price_unit": {
                    "quote": "price for the full set",
                    "source": "description",
                    "value": "kit",
                },
            }
        ],
    ),
]
ReviewUnit = Annotated[Unit, Field(description="Selling unit.")]
ReviewQuestion = Annotated[str, Field(description="Required if decision='check'.")]
ReviewConflict = Annotated[
    bool, Field(description="Boolean flag: true if sources disagree (not a text note).")
]
ReviewPhotoChecked = Annotated[
    bool,
    Field(
        description="True only after actually inspecting listing photos (e.g. via offer_photos)."
    ),
]
PhotoIndices = Annotated[
    Annotated[list[NonNegativeInt], Field(min_length=1, max_length=PHOTO_MAX_COUNT)]
    | None,
    Field(
        description=(
            "Optional 0-based photo indices to fetch (up to 4). "
            "Omit to load the first photos up to limit."
        )
    ),
]
PhotoLimit = Annotated[
    Annotated[int, Field(ge=1, le=PHOTO_MAX_COUNT)] | None,
    Field(
        description=(
            "Max photos to load in this call (1..4; defaults to 3 when indices is omitted). "
            "When indices is given, limit=None fetches all requested unique indices (up to 4)."
        )
    ),
]
PhotoMaxDim = Annotated[
    int,
    Field(
        ge=PHOTO_MIN_DIM,
        le=PHOTO_MAX_DIM,
        description=(
            "Max width/height in pixels for OLX photo template substitution "
            "(320..1600, default 1024; use up to 1600 when reading small stickers/tags)."
        ),
    ),
]
ReviewDuplicateOf = Annotated[
    PositiveInt | None,
    Field(description="Original listing ID in same revision."),
]
ReviewVersion = Annotated[PositiveInt, Field(description="Version from offer.")]
ReviewRevision = Annotated[PositiveInt, Field(description="Revision from offer.")]


class PlanOut(TypedDict):
    id: int
    config: dict[str, Any]
    state: str
    revision: int
    baseline: int
    full: float | None
    checked: float | None
    paused: float | None


class PlanSummary(PlanRow):
    items_in_scope: int
    pending_reviews: int
    favorites_count: int
    unfinished_full: int | None
    gaps_count: int
    checked_age_seconds: int | None


class PlansOut(TypedDict):
    plans: list[PlanSummary]


class CategorySeen(TypedDict):
    category_id: Annotated[int | None, Field(description="OLX category ID.")]
    count: Annotated[int, Field(description="Listings observed in this category.")]


class OverlapInfo(TypedDict):
    other_plan: Annotated[int, Field(description="Main plan ID compared against.")]
    other_revision: Annotated[int, Field(description="Revision of the compared plan.")]
    other_checked: Annotated[
        float | None, Field(description="Last check timestamp of the compared plan.")
    ]
    common: Annotated[int, Field(description="IDs present in both plans.")]
    only_here: Annotated[int, Field(description="IDs unique to this control plan.")]
    only_other: Annotated[int, Field(description="IDs unique to the compared plan.")]


class CoverageSummary(TypedDict):
    run_id: Annotated[int | None, Field(description="Run ID covered by this summary.")]
    search_ids: Annotated[
        int | None, Field(description="Distinct listing IDs found via search segments.")
    ]
    gaps_count: Annotated[int, Field(description="Number of recorded crawl gaps.")]
    remaining: Annotated[
        int,
        Field(
            description="Pending crawl segment tasks remaining in the sync run (same as top-level remaining; distinct from remaining_items)."
        ),
    ]


class CoverageInfo(TypedDict):
    run_id: Annotated[int, Field(description="Run ID covered by this snapshot.")]
    mode: Annotated[str, Field(description="Run mode (full, fresh, retry).")]
    requests: Annotated[int, Field(description="HTTP requests spent in this run.")]
    search_ids: Annotated[
        int, Field(description="Distinct listing IDs found via search segments.")
    ]
    single_segment_ids: Annotated[
        int, Field(description="IDs discovered by only one search segment.")
    ]
    exclusive_by_segment: Annotated[
        dict[str, int],
        Field(description="Segment key -> count of IDs found only there."),
    ]
    segment_states: Annotated[
        dict[str, int],
        Field(
            description="Count of search segments by state (observed, unresolved, untried, etc.)."
        ),
    ]


class RunInfo(TypedDict):
    id: Annotated[int, Field(description="Run ID.")]
    plan: Annotated[int, Field(description="Plan ID.")]
    revision: Annotated[int, Field(description="Plan revision when the run started.")]
    mode: Annotated[str, Field(description="Run mode (full, fresh, retry).")]
    started: Annotated[float, Field(description="Unix start timestamp.")]
    ended: Annotated[float | None, Field(description="Unix end timestamp or null.")]
    requests: Annotated[int, Field(description="HTTP requests performed in this run.")]
    todo: Annotated[
        list[dict[str, Any]], Field(description="Remaining queued segment tasks.")
    ]
    segments: Annotated[
        dict[str, Any],
        Field(description="Per-segment crawl state and pagination info."),
    ]
    error: Annotated[
        str | None,
        Field(
            description="Last error or stop reason; 'request budget' means the call paused cleanly after reaching budget HTTP requests (continue via sync mode='resume')."
        ),
    ]
    unfinished_full: Annotated[
        int | None,
        Field(description="ID of an unfinished full run for this plan, if any."),
    ]
    gaps: Annotated[
        list[str],
        Field(description="Segment keys that are not yet observed or split."),
    ]
    unique: Annotated[int, Field(description="Distinct listing IDs recorded in hits.")]
    coverage: CoverageInfo


class ComparisonInfo(TypedDict):
    count: Annotated[int, Field(description="Number of comparable peers used.")]
    examples: Annotated[
        list[dict[str, Any]],
        Field(description="Peer listing examples (id, url, city, price)."),
    ]
    median: Annotated[
        float | None, Field(description="Median asking price of peers in KZT.")
    ]
    range: Annotated[
        list[float] | None, Field(description="Min/max asking price of peers in KZT.")
    ]
    discount_pct: Annotated[
        float | None,
        Field(
            description="Discount vs peer median in percent (positive means cheaper)."
        ),
    ]
    reason: Annotated[
        str, Field(description="Explanation when comparison is unavailable.")
    ]
    calculated_at: Annotated[int, Field(description="Unix timestamp of calculation.")]
    criteria: Annotated[str, Field(description="Criteria string used for comparison.")]
    warnings: Annotated[
        list[str], Field(description="Pricing and assumption warnings.")
    ]
    shipping_limit: Annotated[
        float | None,
        Field(description="Max shipping KZT before losing advantage."),
    ]
    shipping_limit_after_costs: NotRequired[
        Annotated[
            float | None,
            Field(description="Max shipping KZT remaining after other costs."),
        ]
    ]
    break_even_resale: Annotated[
        float | None, Field(description="Minimum exit price KZT to break even.")
    ]
    break_even_purchase: Annotated[
        float | None, Field(description="Max purchase price KZT to break even.")
    ]
    max_purchase: Annotated[
        float | None,
        Field(description="Max purchase price KZT to hit scenario minimum_profit."),
    ]
    profit: Annotated[
        float | None, Field(description="Estimated net profit at ask price in KZT.")
    ]
    bargain_profit: Annotated[
        float | None,
        Field(description="Estimated net profit after bargain discount in KZT."),
    ]
    net_savings: NotRequired[
        Annotated[
            float | None,
            Field(
                description="Estimated net savings vs peer median after shipping/costs."
            ),
        ]
    ]


class PhotoInfo(TypedDict):
    id: Annotated[int | str | None, Field(description="OLX photo ID.")]
    link: Annotated[
        str | None,
        Field(
            description=(
                "OLX photo URL template (typically contains {width}x{height} placeholders; "
                "use offer_photos to inspect images)."
            )
        ),
    ]
    width: Annotated[int | None, Field(description="Photo width in pixels.")]
    height: Annotated[int | None, Field(description="Photo height in pixels.")]


class PhotoLoadedItem(TypedDict):
    index: Annotated[
        int, Field(description="0-based index in the listing photos list.")
    ]
    id: Annotated[int | str | None, Field(description="OLX photo ID.")]
    url: Annotated[str, Field(description="Validated HTTPS URL fetched from CDN.")]
    mime_type: Annotated[
        str,
        Field(
            description="Verified MIME type from magic bytes (image/jpeg, image/png, image/webp)."
        ),
    ]
    width: Annotated[
        int | None,
        Field(description="Requested (or original for static URL) width in pixels."),
    ]
    height: Annotated[
        int | None,
        Field(description="Requested (or original for static URL) height in pixels."),
    ]
    bytes: Annotated[int, Field(description="Decoded image size in bytes.")]


class PhotoErrorItem(TypedDict):
    index: Annotated[
        int, Field(description="0-based index in the listing photos list.")
    ]
    id: Annotated[int | str | None, Field(description="OLX photo ID if in range.")]
    error: Annotated[str, Field(description="Short failure or skip reason.")]


class OfferPhotosOut(TypedDict):
    plan_id: int
    offer_id: int
    version: int
    revision: int
    photos_total: int
    requested_indices: list[int]
    loaded: list[PhotoLoadedItem]
    errors: list[PhotoErrorItem]
    loaded_count: int
    error_count: int
    total_bytes: int


class OfferSummary(TypedDict):
    id: Annotated[int, Field(description="OLX listing ID.")]
    version: Annotated[int, Field(description="Current stored version of the listing.")]
    title: Annotated[str, Field(description="Listing title.")]
    description: NotRequired[Annotated[str, Field(description="Listing description.")]]
    price: Annotated[float | None, Field(description="Listed price in KZT or null.")]
    price_type: NotRequired[
        Annotated[
            str | None,
            Field(
                description="Price type (e.g. price, arranged = price with bargaining on OLX.kz, exchange)."
            ),
        ]
    ]
    currency: Annotated[str | None, Field(description="Price currency code.")]
    url: Annotated[str | None, Field(description="OLX listing URL.")]
    city: Annotated[str | None, Field(description="Listing city name.")]
    city_id: NotRequired[Annotated[int | None, Field(description="OLX city ID.")]]
    location: NotRequired[
        Annotated[dict[str, Any] | None, Field(description="Raw location metadata.")]
    ]
    category: NotRequired[
        Annotated[dict[str, Any] | None, Field(description="OLX category metadata.")]
    ]
    category_id: NotRequired[
        Annotated[int | None, Field(description="OLX category ID.")]
    ]
    seller_id: NotRequired[
        Annotated[int | str | None, Field(description="OLX seller user ID.")]
    ]
    seller_type: NotRequired[
        Annotated[
            Literal["private", "business"] | None,
            Field(
                description="Seller account type ('private' or 'business') when reported by the marketplace."
            ),
        ]
    ]
    params: NotRequired[
        Annotated[list[dict[str, Any]], Field(description="Listing attribute pairs.")]
    ]
    status: NotRequired[
        Annotated[str | None, Field(description="OLX listing availability status.")]
    ]
    note: NotRequired[
        Annotated[str, Field(description="Personal note attached to this listing.")]
    ]
    missing: NotRequired[
        Annotated[
            float | None, Field(description="Timestamp when missing from search.")
        ]
    ]
    favorite: NotRequired[Annotated[int | bool, Field(description="Favorite flag.")]]
    hidden: NotRequired[Annotated[int | bool, Field(description="Hidden flag.")]]
    in_scope: Annotated[
        bool,
        Field(description="True if the listing belongs to the current plan revision."),
    ]
    pending_detail: Annotated[
        bool | int,
        Field(
            description="True/1 if missing from search and awaiting direct card check."
        ),
    ]
    review_state: Annotated[
        str, Field(description="Host review state: current, stale, or unreviewed.")
    ]
    photos: Annotated[
        list[PhotoInfo], Field(description="Photo metadata objects (capped to 20).")
    ]
    photos_total: Annotated[
        int,
        Field(
            description="Total number of photos on the listing (photos list is capped to 20)."
        ),
    ]
    analysis: Annotated[
        dict[str, Any],
        Field(
            description="Current assessment or saved review (decision, facts, evidence, unit, photo_checked)."
        ),
    ]


class StatusOut(TypedDict):
    checked_age_seconds: int | None
    plan: PlanRow
    run: RunInfo | None
    categories_seen: list[CategorySeen]
    items_in_scope: Annotated[
        int, Field(description="Total listings in the current plan revision.")
    ]
    pending_reviews: Annotated[
        int,
        Field(
            description="Active, non-hidden listings in the current revision without a current review."
        ),
    ]
    access: AccessState


class EventsOut(TypedDict):
    events: list[dict[str, Any]]
    more: bool


class MarkOut(TypedDict):
    plan: int
    id: int
    first_seen: float
    last_seen: float
    scope: int
    favorite: int
    hidden: int
    note: str
    missing: float | None


class ReviewOut(TypedDict):
    decision: str
    reason: str
    facts: dict[str, FactValue]
    evidence: dict[str, EvidenceValue]
    unit: Unit
    question: str
    conflict: bool
    photo_checked: bool
    duplicate_of: int | None


class OfferOut(TypedDict):
    offer: OfferSummary
    revision: int
    history_count: int
    reviews: list[dict[str, Any]]
    reviews_total: int
    comparison: ComparisonInfo
    same_seller: list[dict[str, Any]]
    same_seller_total: int
    possible_reposts: list[dict[str, Any]]
    possible_reposts_total: int
    sources: list[dict[str, Any]]
    updates: list[dict[str, Any]]
    updates_total: int
    photos_total: int
    unavailable_after_seconds: float | None
    gaps: list[dict[str, Any]]
    history: NotRequired[list[dict[str, Any]]]


class OffersOut(TypedDict):
    revision: int
    offers: list[dict[str, Any]]
    missing: list[int]


class ReviewBatchOut(TypedDict):
    saved: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    saved_count: int
    error_count: int


class ResultsOut(TypedDict):
    checked_age_seconds: int | None
    unpriced_excluded: Annotated[
        int,
        Field(
            description="Count of price=null listings excluded by min_price/max_price before final group routing."
        ),
    ]
    seen_excluded: NotRequired[
        Annotated[
            int,
            Field(
                description="Cards skipped by seen_ids after pricing and group routing."
            ),
        ]
    ]
    source: str
    snapshot: float
    checked: float | None
    revision: int
    group: str
    geography: str
    error: str | None
    unfinished_full: int | None
    remaining: Annotated[
        int,
        Field(
            description="Pending crawl segment tasks remaining in the sync run (0 means sync queue is empty; see remaining_items for unread local result items)."
        ),
    ]
    overlap: OverlapInfo | None
    visible_decisions: Annotated[
        dict[str, int],
        Field(
            description="Visible analysis decision counts after text, price, category, new_to_plan and exclude_arranged filters, before group routing (including unpriced and shipping checks). Hidden listings are omitted."
        ),
    ]
    pending_reviews: int
    categories_seen: list[CategorySeen]
    total: int
    items: list[dict[str, Any]]
    page_size: int
    offset: int
    remaining_items: Annotated[
        int,
        Field(
            description="Unread local items remaining in this results snapshot after the current page (paginate via cursor)."
        ),
    ]
    truncated: bool
    cursor: str | None
    coverage: NotRequired[dict[str, Any] | None]
    gaps: NotRequired[list[Any]]
    coverage_summary: NotRequired[CoverageSummary | None]


def _read_repeating_quantifier(pattern: str, pos: int) -> tuple[bool, int]:
    """Return (is_repeating, next_pos) for a quantifier starting at pos."""
    n = len(pattern)
    if pos >= n:
        return False, pos
    ch = pattern[pos]
    if ch in ("+", "*"):
        nxt = pos + 1
        if nxt < n and pattern[nxt] in ("?", "+"):
            nxt += 1
        return True, nxt
    if ch == "?":
        nxt = pos + 1
        if nxt < n and pattern[nxt] in ("?", "+"):
            nxt += 1
        return False, nxt
    if ch == "{":
        m = _BRACE_QUANT.match(pattern, pos)
        if m:
            lo = int(m.group(1))
            hi_raw = m.group(2)
            hi = lo if hi_raw is None else (None if hi_raw == "" else int(hi_raw))
            repeating = hi is None or hi > 1
            nxt = m.end()
            if nxt < n and pattern[nxt] in ("?", "+"):
                nxt += 1
            return repeating, nxt
    return False, pos


def _has_duplicate_alternation(body: str) -> bool:
    """Detect duplicate top-level alternatives inside a group (e.g. a|a)."""
    if body.startswith("?:"):
        body = body[2:]
    elif re.match(r"\?[aiLmsux-]+:", body):
        body = body.split(":", 1)[1]
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_class = False
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            buf.append(body[i : i + 2])
            i += 2
            continue
        if in_class:
            buf.append(ch)
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "|" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    if len(parts) < 2:
        return False
    seen: set[str] = set()
    for part in parts:
        if part in seen:
            return True
        seen.add(part)
    return False


def _skip_char_class(pattern: str, pos: int) -> int:
    """Advance past a regex character class starting at '[' at pos."""
    n = len(pattern)
    i = pos + 1
    if i < n and pattern[i] == "^":
        i += 1
    if i < n and pattern[i] == "]":
        i += 1
    while i < n:
        if pattern[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if pattern[i] == "]":
            return i + 1
        i += 1
    return i


def _has_unsafe_quantifier(pattern: str) -> bool:
    """Scan regex for nested repeating quantifiers or duplicate alternations under repetition."""
    stack: list[list[Any]] = []  # [start_idx, has_inner_repeat]
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            i += 2
        elif ch == "[":
            i = _skip_char_class(pattern, i)
        elif ch == "(":
            stack.append([i, False])
            i += 1
        elif ch == ")":
            if not stack:
                i += 1
                continue
            start_idx, has_inner = stack.pop()
            repeating, nxt = _read_repeating_quantifier(pattern, i + 1)
            if repeating:
                if has_inner or _has_duplicate_alternation(pattern[start_idx + 1 : i]):
                    return True
                if stack:
                    stack[-1][1] = True
            elif has_inner and stack:
                stack[-1][1] = True
            i = nxt
        elif ch in ("+", "*", "{"):
            repeating, nxt = _read_repeating_quantifier(pattern, i)
            if repeating and stack:
                stack[-1][1] = True
            i = nxt if nxt > i else i + 1
        else:
            i += 1
    return False


def _compile_safe_regex(pattern: str) -> None:
    if _has_unsafe_quantifier(pattern):
        raise ValueError(f"Unsafe regex (nested quantifier): '{pattern}'")
    try:
        re.compile(pattern, re.I)
    except re.error as exc:
        raise ValueError(f"Invalid regex '{pattern}': {exc}") from exc


class RankedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: Text = Field(description="Search text sorted by OLX relevance.")
    category_id: PositiveInt | None = Field(
        default=None, description="Optional OLX category ID to scope the ranked search."
    )


class ExtractRule(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "key": "brand",
                    "pattern": r"\b(acme|globex)\b",
                    "required": True,
                },
                {
                    "key": "price_unit",
                    "pattern": r"\bfor the set\b",
                    "value": "kit",
                },
            ]
        },
    )
    key: Text = Field(description="Fact key stored in analysis.facts and evidence.")
    pattern: Pattern = Field(
        description=(
            "Case-insensitive regex (max 200 chars). If value is omitted, "
            "capture group 1 (or the full match) is stored uppercased."
        )
    )
    value: FactValue = Field(
        default=None,
        description="Fixed value assigned on match; overrides pattern capture group.",
    )
    required: bool = Field(
        default=False,
        description="If true, listings without this extracted fact are held in check.",
    )
    scope: Literal["all", "title", "params", "title_params", "title_first"] = Field(
        default="all",
        description=(
            "Sources scanned for this rule: all (default), title, params, "
            "title_params, or title_first (fallback to other sources only if title yields no match)."
        ),
    )

    @field_validator("pattern")
    @classmethod
    def valid_regex(cls, v: str) -> str:
        _compile_safe_regex(v)
        return v


class Rules(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "require_working": True,
                    "require_unit": "piece",
                    "exclude_title": [r"\bcase only\b"],
                    "compare_keys": ["brand", "capacity"],
                    "extract": [
                        {
                            "key": "brand",
                            "pattern": r"\b(acme|globex)\b",
                            "required": True,
                        }
                    ],
                }
            ]
        },
    )
    exclude_title: list[Pattern] = Field(
        default_factory=list,
        max_length=50,
        description="Case-insensitive regexes excluding listings by title.",
    )
    exclude_text: list[Pattern] = Field(
        default_factory=list,
        max_length=50,
        description="Case-insensitive regexes excluding listings by title and description only. Use exclude_params for structured fields.",
    )
    require_text: list[Pattern] = Field(
        default_factory=list,
        max_length=30,
        description="Regexes that must all match the listing text.",
    )
    flag_text: list[Pattern] = Field(
        default_factory=list,
        max_length=30,
        description="Soft risk regexes: matching listings are held in check instead of excluded.",
    )
    require_categories: list[PositiveInt] = Field(
        default_factory=list,
        max_length=20,
        description="If non-empty, listings outside these OLX category IDs are held in check.",
    )
    exclude_categories: list[PositiveInt] = Field(
        default_factory=list,
        max_length=20,
        description="OLX category IDs to exclude explicitly.",
    )
    require_params: dict[str, list[Pattern]] = Field(
        default_factory=dict,
        description="Map of param key to regexes; missing or non-matching params hold listing in check.",
    )
    exclude_params: dict[str, list[Pattern]] = Field(
        default_factory=dict,
        description="Map of param key to regexes; matching params exclude the listing.",
    )
    require_working: bool = Field(
        default=False,
        description="Require explicit working-condition wording before matching.",
    )
    extract: list[ExtractRule] = Field(
        default_factory=list,
        max_length=30,
        description="Declarative regex rules to extract normalized facts.",
    )
    compare_keys: list[Text] = Field(
        default_factory=list,
        max_length=20,
        description="Fact keys used alongside unit to group comparable price peers. When rules is omitted (null), Taberna defaults to ['model']; inside rules, [] compares broadly by unit without auto-extracting model (pass ['model'] to opt in).",
    )
    compare_same_category: bool = Field(
        default=False,
        description="If true, price comparison peers must share the same OLX category_id.",
    )
    unit_default: Unit = Field(
        default="unknown",
        description="Default selling unit when listing text does not specify one.",
    )
    require_unit: Literal["piece", "kit", "pair", "body"] | None = Field(
        default=None,
        description="Exclude or hold listings whose detected unit differs.",
    )

    @field_validator("exclude_title", "exclude_text", "require_text", "flag_text")
    @classmethod
    def valid_regex_list(cls, items: list[str]) -> list[str]:
        for pat in items:
            _compile_safe_regex(pat)
        return items

    @field_validator("require_params", "exclude_params")
    @classmethod
    def valid_param_regex_map(
        cls, mapping: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        for patterns in mapping.values():
            for pat in patterns:
                _compile_safe_regex(pat)
        return mapping


class Config(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    goal: Text = Field(description="Concise description of the target product or need.")
    queries: list[Text] = Field(
        default_factory=list,
        max_length=30,
        description="Separate cross-category OLX search queries (newest first).",
    )
    ranked: list[RankedQuery] = Field(
        default_factory=list,
        max_length=30,
        description="Relevance-sorted queries (optionally scoped to a category) to find older listings.",
    )
    categories: list[PositiveInt] = Field(
        default_factory=list,
        max_length=20,
        description="Broad OLX category IDs to scan directly.",
    )
    mode: Literal["personal", "resale"] = Field(
        default="personal",
        description="personal allows other cities; resale is restricted to Almaty.",
    )
    criteria: str = Field(
        default="",
        description="Human-readable decisive criteria shown in context.",
    )
    rules: Rules | None = Field(
        default=None,
        description="Optional declarative category rules (filters, regex extractors, compare keys, units).",
    )
    other_cities: bool = Field(
        default=False,
        description="Include cities outside Almaty (personal mode only).",
    )
    shipping: NonNegativeFloat | None = Field(
        default=None,
        description="Expected shipping cost in KZT; set 0 for local pickup.",
    )
    costs: NonNegativeFloat = Field(
        default=0,
        description="Additional non-shipping expenses in KZT (inspection, accessories, fees).",
    )
    resale_price: NonNegativeFloat | None = Field(
        default=None,
        description="Assumed resale exit price in KZT (resale mode).",
    )
    resale_basis: str = Field(
        default="",
        description="Evidence or rationale backing resale_price.",
    )
    bargain: float = Field(
        default=0,
        ge=0,
        lt=100,
        description="Expected negotiation discount percent (0 to <100, not a KZT amount).",
    )
    alert_checks: bool = Field(
        default=True,
        description="Also notify on uncertain matches. Disabling can miss relevant listings. All remain in results.",
    )
    alerts: list[Literal["new", "drop", "edit"]] = Field(
        default=["new", "drop", "edit"],
        description="Event kinds emitted by monitoring.",
    )
    interval: int = Field(
        default=300,
        ge=60,
        description="Fresh check interval in seconds (>=60).",
    )
    full_interval: int = Field(
        default=86400,
        ge=300,
        description="Full crawl interval in seconds (>=interval and >=300).",
    )

    @model_validator(mode="after")
    def require_scope(self):
        if not (self.queries or self.ranked or self.categories):
            raise ValueError("Specify queries, ranked or categories")
        if self.full_interval < self.interval:
            raise ValueError("full_interval must be >= interval")
        self.alerts = list(dict.fromkeys(self.alerts))
        return self


class ReviewBatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offer_id: OfferId
    version: Annotated[PositiveInt, Field(description="Version from offer/offers.")]
    revision: Annotated[PositiveInt, Field(description="Revision from offer/offers.")]
    decision: ReviewDecision
    reason: ReviewReason
    facts: ReviewFacts
    evidence: ReviewEvidence
    unit: ReviewUnit
    question: ReviewQuestion = ""
    conflict: ReviewConflict = False
    photo_checked: ReviewPhotoChecked = False
    duplicate_of: ReviewDuplicateOf = None


class ResaleScenario(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "resale_price": 18000,
                    "resale_basis": "Median of 4 comparable Almaty listings",
                    "costs": 1000,
                    "shipping": 500,
                    "bargain": 0,
                    "minimum_profit": 2500,
                }
            ]
        },
    )
    resale_price: Annotated[
        float, Field(gt=0, description="Assumed exit price in KZT.")
    ]
    resale_basis: Text = Field(
        description="Explicit rationale or comparable basis for resale_price."
    )
    costs: NonNegativeFloat = Field(description="Full non-shipping costs in KZT.")
    shipping: NonNegativeFloat | None = Field(
        default=None, description="Shipping cost in KZT; set 0 for pickup."
    )
    bargain: float = Field(
        default=0,
        ge=0,
        lt=100,
        description="Expected negotiation discount percent (0 to <100, not a KZT amount).",
    )
    minimum_profit: NonNegativeFloat = Field(
        default=0, description="Target minimum net profit in KZT."
    )
