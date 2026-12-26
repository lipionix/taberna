"""Shared Pydantic schemas, parameter aliases, and output contracts for CLI/MCP."""

import re
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from .types import AccessState, PlanRow

Text = Annotated[str, Field(min_length=1, max_length=500)]
Pattern = Annotated[str, Field(min_length=1, max_length=200)]
Unit = Literal["unknown", "piece", "kit", "pair", "body"]
FactValue = str | int | float | bool | None

_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")

OFFER_LIST_LIMIT = 20
OFFER_REVIEWS_LIMIT = 10
VIEW_TTL_SECONDS = 900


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
ReviewConflict = Annotated[bool, Field(description="True if sources disagree.")]
ReviewPhotoChecked = Annotated[bool, Field(description="True if photos inspected.")]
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


class PlansOut(TypedDict):
    plans: list[PlanRow]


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
    remaining: Annotated[int, Field(description="Pending segments/pages in the run.")]


class StatusOut(TypedDict):
    plan: PlanRow
    run: Any
    categories_seen: list[CategorySeen]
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
    offer: dict[str, Any]
    revision: int
    history_count: int
    reviews: list[dict[str, Any]]
    reviews_total: int
    comparison: dict[str, Any]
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
    source: str
    snapshot: float
    checked: float | None
    revision: int
    group: str
    geography: str
    error: str | None
    unfinished_full: int | None
    remaining: int
    overlap: OverlapInfo | None
    visible_decisions: dict[str, int]
    pending_reviews: int
    categories_seen: list[CategorySeen]
    total: int
    items: list[dict[str, Any]]
    page_size: int
    offset: int
    remaining_items: int
    truncated: bool
    cursor: str | None
    coverage: NotRequired[dict[str, Any] | None]
    gaps: NotRequired[list[Any]]
    coverage_summary: NotRequired[CoverageSummary | None]


def _compile_safe_regex(pattern: str) -> None:
    if _NESTED_QUANTIFIER.search(pattern):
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
        description="Case-insensitive regex. If value is omitted, capture group 1 (or the full match) is stored uppercased."
    )
    value: FactValue = Field(
        default=None,
        description="Fixed value assigned on match; overrides pattern capture group.",
    )
    required: bool = Field(
        default=False,
        description="If true, listings without this extracted fact are held in check.",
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
        description="Case-insensitive regexes excluding listings by full text.",
    )
    require_text: list[Pattern] = Field(
        default_factory=list,
        max_length=30,
        description="Regexes that must all match the listing text.",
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
        description="Fact keys used (alongside unit) to group comparable price peers.",
    )
    unit_default: Unit = Field(
        default="unknown",
        description="Default selling unit when listing text does not specify one.",
    )
    require_unit: Literal["piece", "kit", "pair", "body"] | None = Field(
        default=None,
        description="Exclude or hold listings whose detected unit differs.",
    )

    @field_validator("exclude_title", "exclude_text", "require_text")
    @classmethod
    def valid_regex_list(cls, items: list[str]) -> list[str]:
        for pat in items:
            _compile_safe_regex(pat)
        return items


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
        description="Expected negotiation discount percent (0 to <100).",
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
        description="Expected negotiation discount percent (0 to <100).",
    )
    minimum_profit: NonNegativeFloat = Field(
        default=0, description="Target minimum net profit in KZT."
    )
