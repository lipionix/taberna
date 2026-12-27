"""Contract and regression tests for providers/base.py and providers/olx_kz.py."""

import json
import unittest
from collections.abc import Iterator, Mapping
from typing import Any
from unittest.mock import patch

from taberna import api, crawl, db, ingest
from taberna.providers import (
    OLX_KZ,
    MalformedListing,
    MalformedResponse,
    NormalizedListing,
    PageResult,
)
from taberna.providers.olx_kz import MAX_OFFSET, PAGE_LIMIT, PRICE_RANGE_GAP
from taberna.schemas import Config

from .sample import Case, lot


class OlxKzProviderTests(unittest.TestCase):
    def test_normalize_listing_exact_shape_and_sidecar_timestamps(self) -> None:
        raw = lot(101, 55000, "Продам ноутбук", city=1)
        raw["last_refresh_time"] = "2026-12-01T10:00:00+05:00"
        raw["pushup_time"] = "2026-12-02T11:00:00+05:00"
        raw["photos"] = [
            {
                "id": 9,
                "link": "https://ireland.apollo.olxcdn.com/v1/files/abc/image;s={width}x{height}",
                "width": 1600,
                "height": 1200,
                "filename": "ignored.jpg",
            }
        ]
        result = OLX_KZ.normalize_listing(raw)
        self.assertIsInstance(result, NormalizedListing)
        self.assertEqual(result.refresh_time, "2026-12-01T10:00:00+05:00")
        self.assertEqual(result.push_time, "2026-12-02T11:00:00+05:00")
        self.assertNotIn("last_refresh_time", result.offer)
        self.assertNotIn("pushup_time", result.offer)
        self.assertEqual(
            set(result.offer.keys()),
            {
                "id",
                "title",
                "description",
                "url",
                "status",
                "category",
                "created_time",
                "offer_type",
                "city",
                "city_id",
                "location",
                "seller_id",
                "seller_type",
                "photos",
                "params",
                "price",
                "currency",
                "price_type",
            },
        )
        self.assertEqual(
            result.offer["photos"],
            [
                {
                    "id": 9,
                    "link": "https://ireland.apollo.olxcdn.com/v1/files/abc/image;s={width}x{height}",
                    "width": 1600,
                    "height": 1200,
                }
            ],
        )

    def test_normalize_listing_errors_response_vs_listing(self) -> None:
        base = lot(1, 1000, "Товар")
        for bad in (
            "not-a-dict",
            {},
            {**base, "id": "1"},
            {**base, "location": "bad"},
            {**base, "location": {"city": {"id": "1", "name": "Almaty"}}},
            {**base, "last_refresh_time": 123},
            {**base, "pushup_time": 123},
        ):
            with self.subTest(bad=bad), self.assertRaises(MalformedResponse) as ctx:
                OLX_KZ.normalize_listing(bad)  # ty: ignore[invalid-argument-type]
            self.assertNotIsInstance(ctx.exception, MalformedListing)

        for bad in (
            {**base, "status": ""},
            {**base, "title": None},
            {**base, "description": 123},
            {**base, "user": "bad"},
            {**base, "user": {"id": [1]}},
            {**base, "business": "yes"},
            {**base, "business": 1},
            {**base, "photos": ["bad"]},
            {**base, "params": [{"no_key": 1}]},
            {
                **base,
                "params": [
                    {"key": "price", "value": {"value": 1, "currency": "KZT"}},
                    {"key": "price", "value": {"value": 2, "currency": "KZT"}},
                ],
            },
            {**base, "params": [{"key": "price", "value": {"value": "100"}}]},
            {**base, "params": [{"key": "price", "value": {"currency": 123}}]},
        ):
            with self.subTest(bad=bad), self.assertRaises(MalformedListing):
                OLX_KZ.normalize_listing(bad)

    def test_normalize_listing_seller_type(self) -> None:
        base = lot(202, 15000, "Товар", city=1)
        self.assertIsNone(OLX_KZ.normalize_listing(base).offer["seller_type"])
        self.assertEqual(
            OLX_KZ.normalize_listing({**base, "business": True}).offer["seller_type"],
            "business",
        )
        self.assertEqual(
            OLX_KZ.normalize_listing({**base, "business": False}).offer["seller_type"],
            "private",
        )
        self.assertIsNone(
            OLX_KZ.normalize_listing({**base, "business": None}).offer["seller_type"]
        )

    def test_scopes_and_split_segment_gap_reason(self) -> None:
        cfg = {
            "queries": ["item"],
            "categories": [37],
            "ranked": [{"query": "item", "category_id": 37}],
            "other_cities": True,
        }
        scopes = list(OLX_KZ.scopes(cfg))
        self.assertEqual(len(scopes), 6)
        self.assertEqual(scopes[0], {"city_id": 1, "query": "item"})
        self.assertEqual(scopes[1], {"query": "item"})
        self.assertEqual(scopes[2]["sort_by"], "relevance:desc")

        children, gap = OLX_KZ.split_segment({"query": "x"})
        self.assertIsNone(gap)
        self.assertEqual([c["owner_type"] for c in children], ["private", "business"])

        children, gap = OLX_KZ.split_segment({"query": "x", "owner_type": "private"})
        self.assertIsNone(gap)
        self.assertEqual([c["photos"] for c in children], [0, 1])

        children, gap = OLX_KZ.split_segment(
            {"query": "x", "owner_type": "private", "photos": 1}
        )
        self.assertEqual(gap, PRICE_RANGE_GAP)
        self.assertEqual(len(children), 7)

        bisected, gap = OLX_KZ.split_segment(children[0], allow_bisect=True)
        self.assertIsNone(gap)
        self.assertEqual(len(bisected), 2)

        stopped, gap = OLX_KZ.split_segment(children[0], allow_bisect=False)
        self.assertIsNone(gap)
        self.assertEqual(stopped, [])

    def test_segment_key_roundtrip_and_urls(self) -> None:
        filters = {
            "city_id": 1,
            "category_id": 37,
            "photos": 1,
            "filter_float_price:from": 50000,
            "filter_float_price:to": 150000,
            "query": "laptop",
            "owner_type": "private",
        }
        key = OLX_KZ.segment_key(filters)
        self.assertEqual(OLX_KZ.parse_segment_key(key), filters)
        self.assertIsNone(OLX_KZ.parse_segment_key(""))
        self.assertEqual(OLX_KZ.build_search_params(filters, 50)["limit"], PAGE_LIMIT)
        self.assertEqual(
            OLX_KZ.build_url({}, detail=42), "https://www.olx.kz/api/v1/offers/42/"
        )
        self.assertEqual(OLX_KZ.fixture_key({"query": "q"}), "q")
        self.assertEqual(OLX_KZ.fixture_key({"category_id": 37}), "37")

    def test_parse_page_and_extract_detail(self) -> None:
        page = {
            "data": [lot(1, 10000, "A")],
            "metadata": {
                "visible_total_count": 10,
                "total_elements": 12,
                "source": {"organic": [1]},
            },
            "links": {"next": {"href": "https://www.olx.kz/api/v1/offers/?offset=50"}},
        }
        pr = OLX_KZ.parse_page(page, 0)
        self.assertEqual(pr, PageResult(page["data"], 12, True, 1, 50))
        self.assertEqual(OLX_KZ.max_offset, MAX_OFFSET)

        for bad in (
            {"data": "bad"},
            {"data": [], "metadata": "bad"},
            {"data": [], "metadata": {"total_elements": -1}},
            {"data": [], "links": "bad"},
            {"data": [], "metadata": {"source": "bad"}},
            {"data": [], "metadata": {"source": {"organic": "bad"}}},
            {
                "data": [],
                "links": {"next": {"href": "https://example.com/?nooffset=1"}},
            },
            {"data": [], "links": {"next": {"href": 123}}},
        ):
            with self.subTest(bad=bad), self.assertRaises(MalformedResponse):
                OLX_KZ.parse_page(bad, 0)

        self.assertIsNone(OLX_KZ.extract_detail({"data": None}, 5))
        self.assertEqual(OLX_KZ.extract_detail({"data": {"id": 5}}, 5), {"id": 5})
        with self.assertRaises(MalformedResponse):
            OLX_KZ.extract_detail({"data": {"id": 6}}, 5)


class _StubProvider:
    name = "stub"
    display_name = "StubMarket"
    max_offset = 100
    price_range_gap_reason = None

    def scopes(self, config: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        for q in config["queries"]:
            yield {"q": q}

    def split_segment(
        self, filters: Mapping[str, Any], *, allow_bisect: bool = True
    ) -> tuple[list[dict[str, Any]], str | None]:
        del filters, allow_bisect
        return [], None

    def segment_key(self, filters: Mapping[str, Any]) -> str:
        return f"q={filters['q']}"

    def parse_segment_key(self, key: str) -> dict[str, Any] | None:
        return {"q": key.removeprefix("q=")} if key.startswith("q=") else None

    def build_search_params(
        self, filters: Mapping[str, Any], offset: int
    ) -> dict[str, Any]:
        return {"q": filters["q"], "offset": offset}

    def build_url(self, params: Mapping[str, Any], detail: int | None = None) -> str:
        return (
            f"https://stub.example/items/{detail}"
            if detail
            else f"https://stub.example/search?q={params['q']}&offset={params['offset']}"
        )

    def fixture_key(self, params: Mapping[str, Any]) -> str:
        return str(params["q"])

    def parse_page(self, page: dict[str, Any], offset: int) -> PageResult:
        rows = page["items"]
        return PageResult(rows, len(rows), False, max(len(rows), 1), offset + len(rows))

    def extract_detail(
        self, page: dict[str, Any], expected_id: int
    ) -> dict[str, Any] | None:
        item = page["item"]
        if item is None:
            return None
        if item["id"] != expected_id:
            raise MalformedResponse("mismatch")
        return item

    def raw_listing_id(self, raw: Any) -> Any:
        return raw.get("id") if isinstance(raw, dict) else None

    def normalize_listing(self, raw: dict[str, Any]) -> NormalizedListing:
        return NormalizedListing(
            offer={
                "id": raw["id"],
                "title": raw["title"],
                "description": "",
                "url": f"https://stub.example/{raw['id']}",
                "status": raw["status"],
                "category": {"id": 1},
                "created_time": "2026-12-01T00:00:00Z",
                "offer_type": "private",
                "city": "Almaty",
                "city_id": 1,
                "location": {"city": {"id": 1, "name": "Almaty"}},
                "seller_id": 99,
                "photos": [],
                "params": [],
                "price": raw["price"],
                "currency": "KZT",
                "price_type": "fixed",
            },
            refresh_time=raw.get("refreshed"),
            push_time=None,
        )

    def validate_photo_url(self, url: str) -> str:
        return url

    def resolve_photo_url(
        self, photo: Mapping[str, Any], max_dim: int
    ) -> tuple[str, int | None, int | None]:
        return str(photo["link"]), max_dim, max_dim


class StubProviderIntegrationTests(Case):
    def test_sync_and_mark_unavailable_with_stub_provider(self) -> None:
        plan = api.plan(Config(goal="stub item", queries=["widget"]))
        stub = _StubProvider()
        search_page = {
            "items": [
                {
                    "id": 500,
                    "title": "stub item",
                    "status": "active",
                    "price": 12000,
                    "refreshed": "2026-12-01T01:00:00Z",
                }
            ]
        }
        with db.connect() as conn:
            with patch("taberna.crawl.fetch", return_value=search_page):
                state = crawl.sync(conn, plan["id"], budget=2, provider=stub)
            self.assertEqual(state["run"]["unique"], 1)
            updates_before = conn.execute(
                "select count(*) from updates where id=500"
            ).fetchone()[0]
            self.assertEqual(updates_before, 1)

            conn.execute("BEGIN IMMEDIATE")
            changed = ingest.mark_unavailable(
                conn, plan["id"], 500, state["run"]["id"], 9999.0
            )
            conn.commit()
            self.assertFalse(changed)

            row = conn.execute(
                "select version, body from offers where id=500"
            ).fetchone()
            self.assertEqual(row["version"], 2)
            self.assertEqual(json.loads(row["body"])["status"], "unavailable")
            updates_after = conn.execute(
                "select count(*) from updates where id=500"
            ).fetchone()[0]
            self.assertEqual(updates_after, 1)
            history_count = conn.execute(
                "select count(*) from history where id=500"
            ).fetchone()[0]
            self.assertEqual(history_count, 2)

            summary = crawl.plan_summary(
                conn, db.plan_row(conn, plan["id"]), provider=stub
            )
            self.assertEqual(summary["gaps_count"], 0)
            st = crawl.status(conn, plan["id"], provider=stub)
            self.assertEqual(st["run"]["gaps"], [])
            self.assertEqual(
                crawl._gaps(
                    {}, [{"filters": {"q": "stub item"}, "offset": 0}], provider=stub
                ),
                ["q=stub item"],
            )
