"""Core offline tests for db, olx, crawl, catalog, and tools."""

from __future__ import annotations

import base64
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from taberna import catalog, db, olx, tools

# Valid 1x1 PNG image (67 bytes).
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _raw_offer(
    oid: int,
    title: str,
    price: float | None,
    *,
    previous_price: float | None = None,
    currency: str = "KZT",
    seller_id: int = 1,
    city: str = "Алматы",
    city_id: int = 1,
    region: str = "Алматинская область",
    district: str = "Бостандыкский район",
    category_id: int = 458,
    price_type: str = "price",
    business: bool = False,
    promoted: bool = False,
    created_time: str | None = None,
    last_refresh_time: str | None = None,
    description: str = "",
    photos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    params: list[dict[str, Any]] = []
    if price is not None or price_type != "price":
        pv: dict[str, Any] = {"value": price, "currency": currency, "type": price_type}
        if previous_price is not None:
            pv["previous_value"] = previous_price
        params.append({"key": "price", "value": pv})
    params.append({"key": "state", "name": "Состояние", "value": {"label": "Б/у"}})
    out: dict[str, Any] = {
        "id": oid,
        "title": title,
        "description": description,
        "status": "active",
        "url": f"https://www.olx.kz/d/obyavlenie/{oid}/",
        "category": {"id": category_id},
        "location": {
            "city": {"id": city_id, "name": city},
            "region": {"name": region},
            "district": {"name": district},
        },
        "user": {"id": seller_id},
        "business": business,
        "promotion": {"highlighted": promoted},
        "params": params,
        "photos": photos
        if photos is not None
        else [
            {
                "id": oid * 10,
                "link": f"https://apollo.olxcdn.com/v1/files/{oid}/image;s={{width}}x{{height}}",
                "width": 1600,
                "height": 1200,
            }
        ],
    }
    if created_time is not None:
        out["created_time"] = created_time
    if last_refresh_time is not None:
        out["last_refresh_time"] = last_refresh_time
    return out


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fixture_file = tmp_path / "fixture.json"
    home_dir = tmp_path / "home"
    monkeypatch.setenv("TABERNA_HOME", str(home_dir))
    monkeypatch.setenv("TABERNA_FIXTURE", str(fixture_file))
    olx.clear_photo_cache()
    return fixture_file


def _write_fixture(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_normalize_and_ru_stem() -> None:
    assert db.normalize("Ёлка DDR4") == "елка ddr4"
    assert db.normalize("прoдaм") == "продам"
    assert db.normalize("rtx3060С") == "rtx3060c"
    assert db.ru_stem("видеокарта") == "видеокарт"
    assert db.ru_stem("видеокарту") == "видеокарт"
    assert db.ru_stem("новый") == "нов"
    assert db.ru_stem("рабочий") == "рабоч"
    assert db.ru_stem("память") == "памят"
    assert db.ru_stem("памяти") == "памят"
    assert db.ru_stem("rtx3060") is None


def test_split_segment_non_overlapping() -> None:
    base = {"city_id": 1, "query": "ddr4"}
    s1 = olx.split_segment(base)
    assert [x["owner_type"] for x in s1] == ["private", "business"]
    s2 = olx.split_segment(s1[0])
    assert [x["photos"] for x in s2] == [0, 1]
    s3 = olx.split_segment(s2[0])
    assert len(s3) == 7
    # Price buckets must not overlap on boundaries.
    for prev, nxt in zip(s3, s3[1:], strict=False):
        assert prev["filter_float_price:to"] + 1 == nxt["filter_float_price:from"]
    # Binary split must not overlap on midpoint.
    s4 = olx.split_segment(s3[0])
    assert len(s4) == 2
    assert s4[0]["filter_float_price:to"] + 1 == s4[1]["filter_float_price:from"]


def test_build_scopes_geography() -> None:
    # Default Almaty
    assert olx.build_scopes(["ddr4"], [], False) == [{"city_id": 1, "query": "ddr4"}]
    # Whole Kazakhstan in a single pass (no duplicate Almaty)
    assert olx.build_scopes(["ddr4"], [], True) == [{"query": "ddr4"}]
    # Explicit Astana with radius
    assert olx.build_scopes(["ddr4"], [], False, city_id=2, distance=10) == [
        {"city_id": 2, "distance": 10, "query": "ddr4"}
    ]
    # Explicit region + district
    assert olx.build_scopes([], [458], False, region_id=5, district_id=9) == [
        {"region_id": 5, "district_id": 9, "category_id": 458}
    ]


def test_photo_url_validation_and_resolution() -> None:
    url, w, h = olx.resolve_photo_url(
        {
            "link": "https://apollo.olxcdn.com/v1/files/abc/image;s={width}x{height}",
            "width": 2000,
            "height": 1000,
        },
        max_dim=1000,
    )
    assert url == "https://apollo.olxcdn.com/v1/files/abc/image;s=1000x500"
    assert (w, h) == (1000, 500)

    for bad in (
        "http://apollo.olxcdn.com/a.jpg",
        "https://evil.example.com/a.jpg",
        "https://apollo.olxcdn.com/../etc/passwd",
        "https://apollo.olxcdn.com/a.jpg#frag",
        "https://apollo.olxcdn.com/a?x={width}",
    ):
        with pytest.raises(ValueError):
            olx.validate_photo_url(bad)


def test_plan_sync_search_median_resale_review_and_photos(env: Path) -> None:
    _write_fixture(
        env,
        {
            "ddr4": {
                "0": {
                    "data": [
                        _raw_offer(
                            101,
                            "DDR4 2x16GB Kingston",
                            15000,
                            previous_price=18000,
                            seller_id=10,
                            created_time="2026-12-30T10:00:00+05:00",
                            description="Рабочая память видеокарту не меняю",
                        ),
                        _raw_offer(
                            102,
                            "DDR4 2x16GB Corsair",
                            20000,
                            seller_id=20,
                            created_time="2026-12-31T08:00:00+05:00",
                        ),
                        _raw_offer(
                            103,
                            "DDR4 2x16GB G.Skill",
                            22000,
                            seller_id=30,
                            business=True,
                            promoted=True,
                            created_time="2026-12-20T08:00:00+05:00",
                        ),
                        _raw_offer(
                            104,
                            "DDR4 2x16GB Crucial",
                            24000,
                            seller_id=40,
                            created_time="2026-12-25T08:00:00+05:00",
                        ),
                        _raw_offer(
                            105, "DDR4 обмен", None, seller_id=50, price_type="exchange"
                        ),
                        {"id": 999, "title": None},  # malformed listing skipped
                    ],
                    "links": {
                        "next": {
                            "href": "https://www.olx.kz/api/v1/offers/?query=ddr4&offset=50"
                        }
                    },
                },
                "50": {
                    "data": [
                        _raw_offer(
                            106,
                            "DDR4 2x16GB Samsung",
                            19000,
                            seller_id=10,
                            city="Астана",
                            city_id=2,
                            created_time="2026-12-29T08:00:00+05:00",
                        ),
                    ],
                    "links": {},
                },
            },
            "photos": {
                "*": {
                    "data": base64.b64encode(PNG_1X1).decode("ascii"),
                    "mime_type": "image/png",
                }
            },
        },
    )

    p = tools.plan(goal="DDR4 2x16", queries=["ddr4"])
    pid = p["id"]

    # Budget=1 pauses after first page, then resumes cleanly.
    s1 = tools.sync(pid, budget=1)
    assert (
        not s1["done"]
        and s1["remaining_tasks"] == 1
        and s1["added"] == 5
        and s1["skipped"] == 1
    )
    s2 = tools.sync(pid, budget=5)
    assert s2["done"] and s2["added"] == 1 and s2["items_in_plan"] == 6

    # Unfiltered search: 4 independent sellers (seller 10 median = (15k+19k)/2 = 17k; 20k; 22k; 24k -> median 21k).
    all_res = tools.search(pid)
    assert all_res["peer_count"] == 4
    assert all_res["peer_median"] == 21000.0
    # Card 101 shows previous_price and district and discount_pct.
    c101 = next(x for x in all_res["items"] if x["id"] == 101)
    assert c101["previous_price"] == 18000.0
    assert c101["district"] == "Бостандыкский район"
    assert c101["discount_pct"] == 28.6
    assert c101["same_seller_count"] == 2

    # Scoped FTS5 search: Russian morphology matches "видеокарта" -> "видеокарту" in description.
    stem_res = tools.search(pid, query="видеокарта")
    assert [x["id"] for x in stem_res["items"]] == [101]
    assert stem_res["peer_count"] == 1 and stem_res["peer_median"] is None

    # Cyrillic case-insensitive city filter.
    almaty = tools.search(pid, city="алматы")
    assert 106 not in {x["id"] for x in almaty["items"]}
    assert 101 in {x["id"] for x in almaty["items"]}
    astana = tools.search(pid, city="астана")
    assert [x["id"] for x in astana["items"]] == [106]

    # Sort by real created_time ("newest").
    newest = tools.search(pid, sort="newest")
    assert newest["items"][0]["id"] == 102

    # Price bounds exclude unpriced unless include_unpriced=True.
    bounded = tools.search(pid, max_price=20000)
    assert {x["id"] for x in bounded["items"]} == {101, 102, 106}
    with_unpriced = tools.search(pid, max_price=20000, include_unpriced=True)
    assert 105 in {x["id"] for x in with_unpriced["items"]}

    # Multi-query search and seller_type filter.
    multi = tools.search(pid, queries=["corsair", "crucial"])
    assert {x["id"] for x in multi["items"]} == {102, 104}
    biz = tools.search(pid, seller_type="business")
    assert [x["id"] for x in biz["items"]] == [103]
    assert biz["items"][0]["promoted"] is True

    # Offers detail + resale math (with ROI & margin).
    det = tools.offers(
        pid, [101, 99999], resale_price=20000, costs=1000, shipping=500, min_profit=2000
    )
    assert det["missing"] == [99999]
    item101 = det["offers"][0]
    assert item101["resale"]["profit"] == 3500.0
    assert item101["resale"]["max_purchase"] == 16500.0
    assert item101["resale"]["roi_pct"] == 21.2
    assert item101["resale"]["margin_pct"] == 17.5
    assert item101["comparison"]["count"] == 3  # excludes self & same seller 106

    # Review batch + stale detection when price or photos change on re-sync.
    rev = tools.review(
        pid,
        [
            tools.ReviewItem(
                offer_id=101,
                decision="match",
                note="Great deal",
                favorite=True,
                unit="kit",
            ),
            tools.ReviewItem(offer_id=105, decision="exclude", hidden=True),
        ],
    )
    assert rev["saved_count"] == 2 and not rev["errors"]
    assert [x["id"] for x in tools.search(pid, decision="favorite")["items"]] == [101]
    assert [x["id"] for x in tools.search(pid, decision="hidden")["items"]] == [105]

    # Re-sync with photo change only on #101 -> updates photos and marks stale!
    new_photos = [
        {
            "id": 9999,
            "link": "https://apollo.olxcdn.com/v1/files/new101/image;s={width}x{height}",
            "width": 1200,
            "height": 900,
        }
    ]
    _write_fixture(
        env,
        {
            "ddr4": {
                "0": {
                    "data": [
                        _raw_offer(
                            101,
                            "DDR4 2x16GB Kingston",
                            13000,
                            seller_id=10,
                            description="Рабочая память видеокарту не меняю",
                            photos=new_photos,
                        )
                    ],
                    "links": {},
                }
            }
        },
    )
    s3 = tools.sync(pid, budget=5, reset=True)
    assert s3["updated"] == 1
    assert s3["price_drops"][0]["id"] == 101
    card101 = tools.search(pid, query="kingston")["items"][0]
    assert card101["initial_price"] == 15000.0
    assert card101["stale"] is True
    assert len(tools.offers(pid, [101])["offers"][0]["history"]) == 2

    # Photos via fixture.
    _write_fixture(
        env,
        {
            "photos": {
                "*": {
                    "data": base64.b64encode(PNG_1X1).decode("ascii"),
                    "mime_type": "image/png",
                }
            }
        },
    )
    meta = tools.photos(pid, 101, indices=[0, 5])
    assert len(meta["loaded"]) == 1 and meta["loaded"][0]["mime_type"] == "image/png"
    assert len(meta["errors"]) == 1

    # Backup + delete_plan cleans up orphans.
    backup_path = env.parent / "backup.sqlite"
    db.backup_db(backup_path)
    assert backup_path.exists()

    deleted = tools.delete_plan(plan_id=pid)
    assert deleted["deleted"] == pid and deleted["orphans_removed"] == 6
    assert tools.plans() == {"plans": []}
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM offers").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 0


def test_currency_and_junk_price_filtering_and_sorting(env: Path) -> None:
    _write_fixture(
        env,
        {
            "gpu": {
                "0": {
                    "data": [
                        _raw_offer(1, "RTX 3060 USD", 500, currency="USD", seller_id=1),
                        _raw_offer(
                            2,
                            "RTX 3060 договорная",
                            1,
                            price_type="arranged",
                            seller_id=2,
                        ),
                        _raw_offer(
                            3, "RTX 3060 обмен", 500, price_type="exchange", seller_id=3
                        ),
                        _raw_offer(4, "RTX 3060 KZT", 120000, seller_id=4),
                        _raw_offer(5, "RTX 3060 KZT 2", 140000, seller_id=5),
                    ],
                    "links": {},
                }
            }
        },
    )
    pid = tools.plan(goal="GPU", queries=["gpu"])["id"]
    tools.sync(pid, budget=5)

    # max_price=130000 must NOT match USD 500, arranged 1 KZT, or exchange 500!
    res = tools.search(pid, max_price=130000)
    assert [x["id"] for x in res["items"]] == [4]

    # price_asc must put valid KZT offers FIRST, pushing USD/arranged/exchange to the end.
    asc = tools.search(pid, sort="price_asc")
    assert [x["id"] for x in asc["items"][:2]] == [4, 5]


def test_peer_median_uses_seller_median_not_min(env: Path) -> None:
    _write_fixture(
        env,
        {
            "mac": {
                "0": {
                    "data": [
                        # Seller 1 has a 1000 KZT cable + two 200k laptops -> seller median = 200k (not 1000!)
                        _raw_offer(1, "MacBook cable", 1000, seller_id=1),
                        _raw_offer(2, "MacBook Air 1", 200000, seller_id=1),
                        _raw_offer(3, "MacBook Air 2", 200000, seller_id=1),
                        _raw_offer(4, "MacBook Air 3", 210000, seller_id=2),
                        _raw_offer(5, "MacBook Air 4", 220000, seller_id=3),
                    ],
                    "links": {},
                }
            }
        },
    )
    pid = tools.plan(goal="MacBook", queries=["mac"])["id"]
    tools.sync(pid, budget=5)
    res = tools.search(pid)
    # Seller medians: [200000, 210000, 220000] -> median = 210000
    assert res["peer_median"] == 210000.0


def test_network_error_preserves_task_and_retries(env: Path) -> None:
    _write_fixture(env, {"q1": {"0": "simulated curl timeout"}})
    pid = tools.plan(goal="Retry test", queries=["q1"])["id"]

    # Attempt 1 & 2: task stays queued!
    s1 = tools.sync(pid, budget=5)
    assert s1["error"] == "simulated curl timeout"
    assert s1["remaining_tasks"] == 1 and s1["failed_tasks"] == 0

    s2 = tools.sync(pid, budget=5)
    assert s2["remaining_tasks"] == 1 and s2["failed_tasks"] == 0

    # Now network recovers before attempt 3 -> succeeds!
    _write_fixture(
        env,
        {
            "q1": {
                "0": {"data": [_raw_offer(701, "Recovered item", 50000)], "links": {}}
            }
        },
    )
    s3 = tools.sync(pid, budget=5)
    assert s3["done"] and s3["added"] == 1 and s3["error"] is None


def test_http_429_302_403_and_unblock(env: Path) -> None:
    pid = tools.plan(goal="Access test", queries=["q"])["id"]

    # 302 redirect sets transient retry cooldown, NOT permanent blocked.
    _write_fixture(env, {"q": {"0": {"__http_error__": 302}}})
    s_302 = tools.sync(pid, budget=5)
    assert "Transient block" in (s_302["error"] or "")
    assert "blocked" not in s_302["access"]
    assert s_302["access"]["retry"] > time.time()
    assert s_302["remaining_tasks"] == 1

    # 429 with Retry-After sets retry deadline >= 60s.
    with db.connect() as conn:
        db.clear_access(conn)
    _write_fixture(env, {"q": {"0": {"__http_error__": 429, "retry_after": "120"}}})
    s_429 = tools.sync(pid, budget=5)
    assert "429" in (s_429["error"] or "")
    assert s_429["access"]["retry"] >= time.time() + 100

    # 403 sets blocked=1.0; clear_access resets it.
    with db.connect() as conn:
        db.clear_access(conn)
    _write_fixture(env, {"q": {"0": {"__http_error__": 403}}})
    s_403 = tools.sync(pid, budget=5)
    assert "taberna unblock" in (s_403["error"] or "")
    assert s_403["access"]["blocked"] == 1.0

    with db.connect() as conn:
        assert "blocked" not in db.clear_access(conn)


def test_proactive_split_and_overlap_pagination(env: Path) -> None:
    # 1. Proactive split at offset=0 when total > MAX_OFFSET + PAGE_LIMIT
    _write_fixture(
        env,
        {
            "city_id=1&query=big": {
                "0": {
                    "data": [_raw_offer(1, "Parent item", 10000)],
                    "metadata": {"visible_total_count": 2500},
                    "links": {
                        "next": {
                            "href": "https://www.olx.kz/api/v1/offers/?query=big&offset=50"
                        }
                    },
                }
            },
            "city_id=1&owner_type=private&query=big": {
                "0": {"data": [_raw_offer(2, "Private item", 12000)], "links": {}}
            },
            "city_id=1&owner_type=business&query=big": {
                "0": {"data": [_raw_offer(3, "Business item", 15000)], "links": {}}
            },
        },
    )
    pid = tools.plan(goal="Big", queries=["big"])["id"]
    res = tools.sync(pid, budget=10)
    assert res["done"] and res["requests"] == 3 and res["added"] == 3

    # 2. Missing links.next.href still paginates via PAGE_OVERLAP when page is full (50 rows).
    full_page = [_raw_offer(1000 + i, f"Item {i}", 10000 + i) for i in range(50)]
    _write_fixture(
        env,
        {
            "city_id=1&query=full": {
                "0": {
                    "data": full_page,
                    "metadata": {"total_elements": 60},
                    "links": {},
                },
                "45": {
                    "data": [_raw_offer(2000, "Page 2 item", 19000)],
                    "metadata": {"total_elements": 60},
                    "links": {},
                },
            }
        },
    )
    pid2 = tools.plan(goal="Full", queries=["full"])["id"]
    res2 = tools.sync(pid2, budget=5)
    assert res2["done"] and res2["requests"] == 2 and res2["items_in_plan"] == 51


def test_verify_ids_marks_sold_and_updates_active(env: Path) -> None:
    _write_fixture(
        env,
        {
            "phone": {
                "0": {
                    "data": [
                        _raw_offer(10, "iPhone 13", 200000, seller_id=1),
                        _raw_offer(11, "iPhone 13 Pro", 250000, seller_id=2),
                    ],
                    "links": {},
                }
            },
            "offer_details": {
                "10": "404",
                "11": {"data": _raw_offer(11, "iPhone 13 Pro", 230000, seller_id=2)},
            },
        },
    )
    pid = tools.plan(goal="Phones", queries=["phone"])["id"]
    tools.sync(pid, budget=5)

    ver = tools.sync(pid, verify_ids=[10, 11])
    assert ver["verified"] == 2 and ver["removed"] == 1 and ver["updated"] == 1

    det = tools.offers(pid, [10, 11])
    o10, o11 = det["offers"]
    assert o10["status"] == "removed" and len(o10["history"]) == 2
    assert o11["price"] == 230000.0 and len(o11["history"]) == 2


def test_offers_description_truncation_and_exclude_plan(env: Path) -> None:
    long_desc = "SEO " * 1000  # 4000 chars
    _write_fixture(
        env,
        {
            "p1": {
                "0": {
                    "data": [
                        _raw_offer(501, "Lot A", 10000, description=long_desc),
                        _raw_offer(502, "Lot B", 20000),
                    ],
                    "links": {},
                }
            },
            "p2": {
                "0": {
                    "data": [_raw_offer(501, "Lot A", 10000, description=long_desc)],
                    "links": {},
                },
            },
        },
    )
    pid1 = tools.plan(goal="P1", queries=["p1"])["id"]
    pid2 = tools.plan(goal="P2", queries=["p2"])["id"]
    tools.sync(pid1, budget=5)
    tools.sync(pid2, budget=5)

    det = tools.offers(pid1, [501], max_description_chars=500)["offers"][0]
    assert len(det["description"]) == 500
    assert det["description_truncated"] is True
    assert det["description_length"] == len(long_desc)

    diff = tools.search(pid1, exclude_plan_id=pid2)
    assert [x["id"] for x in diff["items"]] == [502]


def test_v4_to_v5_migration_preserves_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True)
    monkeypatch.setenv("TABERNA_HOME", str(home_dir))
    db_path = home_dir / "data.sqlite"

    # Create a v4 database manually.
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE plans (
            id INTEGER PRIMARY KEY, goal TEXT NOT NULL, queries TEXT NOT NULL DEFAULT '[]',
            categories TEXT NOT NULL DEFAULT '[]', other_cities INTEGER NOT NULL DEFAULT 0,
            crawl_state TEXT, created_at REAL NOT NULL, synced_at REAL
        );
        CREATE TABLE offers (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            price REAL, currency TEXT, price_type TEXT, city TEXT NOT NULL DEFAULT '',
            city_id INTEGER, category_id INTEGER, seller_id TEXT, seller_type TEXT,
            status TEXT NOT NULL, url TEXT, photos TEXT NOT NULL DEFAULT '[]',
            params TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
            first_seen REAL NOT NULL, last_seen REAL NOT NULL
        );
        CREATE TABLE history (
            offer_id INTEGER NOT NULL, version INTEGER NOT NULL, seen_at REAL NOT NULL,
            price REAL, title TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY (offer_id, version)
        );
        CREATE VIRTUAL TABLE search USING fts5(content);
        CREATE TABLE plan_items (
            plan_id INTEGER NOT NULL, offer_id INTEGER NOT NULL, decision TEXT NOT NULL DEFAULT 'pending',
            note TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0,
            hidden INTEGER NOT NULL DEFAULT 0, unit TEXT NOT NULL DEFAULT 'unknown',
            duplicate_of INTEGER, reviewed_version INTEGER, first_seen REAL NOT NULL,
            last_seen REAL NOT NULL, PRIMARY KEY (plan_id, offer_id)
        );
        CREATE TABLE settings (key TEXT PRIMARY KEY, value REAL NOT NULL);
        INSERT INTO plans(id, goal, queries, created_at) VALUES (1, 'Legacy', '["ram"]', 1000.0);
        INSERT INTO offers(id, title, price, currency, city, status, first_seen, last_seen)
            VALUES (42, 'DDR4 Legacy', 15000, 'KZT', 'Алматы', 'active', 1000.0, 1000.0);
        INSERT INTO plan_items(plan_id, offer_id, decision, note, first_seen, last_seen)
            VALUES (1, 42, 'match', 'keep me', 1000.0, 1000.0);
        PRAGMA user_version = 4;
        """
    )
    conn.close()

    # Connecting triggers automatic v4 -> v5 migration without data loss!
    with db.connect() as migrated:
        assert migrated.execute("PRAGMA user_version").fetchone()[0] == 5
        res = catalog.search_plan(migrated, 1, city="алматы")
        assert res["total"] == 1
        assert res["items"][0]["id"] == 42
        assert res["items"][0]["note"] == "keep me"


def test_status_allowlist_and_cyrillic_exchange_and_include_unpriced(env: Path) -> None:
    _write_fixture(
        env,
        {
            "q": {
                "0": {
                    "data": [
                        _raw_offer(1, "Lot active 1", 10000, seller_id=1),
                        _raw_offer(2, "Lot active 2", 20000, seller_id=2),
                        _raw_offer(3, "Lot active 3", 30000, seller_id=3),
                        {
                            **_raw_offer(4, "Lot outdated", 5000, seller_id=4),
                            "status": "outdated",
                        },
                        _raw_offer(
                            5, "Lot Обмен", 100, price_type="Обмен", seller_id=5
                        ),
                        _raw_offer(
                            6, "Lot arranged 1", 1, price_type="arranged", seller_id=6
                        ),
                    ],
                    "links": {},
                }
            }
        },
    )
    pid = tools.plan(goal="Statuses", queries=["q"])["id"]
    tools.sync(pid, budget=5)

    # Peer median excludes outdated (#4), Cyrillic Обмен (#5), and arranged 1 (#6).
    res = tools.search(pid)
    assert res["peer_count"] == 3 and res["peer_median"] == 20000.0
    card4 = next(x for x in res["items"] if x["id"] == 4)
    assert card4["status"] == "outdated"

    # max_price=25000 excludes Cyrillic Обмен (#5) and arranged 1 (#6).
    strict = tools.search(pid, max_price=25000)
    assert {x["id"] for x in strict["items"]} == {1, 2, 4}

    # include_unpriced=True brings back both arranged 1 (#6) and Cyrillic Обмен (#5).
    with_unpriced = tools.search(pid, max_price=25000, include_unpriced=True)
    assert {5, 6}.issubset({x["id"] for x in with_unpriced["items"]})


def test_proactive_split_at_olx_1000_cap_and_verify_budget(env: Path) -> None:
    _write_fixture(
        env,
        {
            "city_id=1&query=cap": {
                "0": {
                    "data": [
                        _raw_offer(1, "Cap item 1", 10000, seller_id=1),
                        _raw_offer(2, "Cap item 2", 20000, seller_id=2),
                        _raw_offer(3, "Cap item 3", 30000, seller_id=3),
                    ],
                    "metadata": {"visible_total_count": 1000},
                    "links": {
                        "next": {
                            "href": "https://www.olx.kz/api/v1/offers/?query=cap&offset=50"
                        }
                    },
                }
            },
            "city_id=1&owner_type=private&query=cap": {
                "0": {"data": [_raw_offer(4, "Priv", 12000, seller_id=4)], "links": {}}
            },
            "city_id=1&owner_type=business&query=cap": {
                "0": {"data": [_raw_offer(5, "Biz", 15000, seller_id=5)], "links": {}}
            },
            "offer_details": {
                "1": "404",
                "2": "404",
                "3": "404",
            },
        },
    )
    pid = tools.plan(goal="Cap", queries=["cap"])["id"]
    res = tools.sync(pid, budget=10)
    # Triggered proactive split at visible_total_count == 1000!
    assert res["done"] and res["requests"] == 3 and res["items_in_plan"] == 5

    # verify_ids respects budget and reports remaining_ids.
    ver = tools.sync(pid, budget=2, verify_ids=[1, 2, 3])
    assert ver["verified"] == 2 and ver["removed"] == 2
    assert ver["remaining_ids"] == [3]


def test_offers_peer_scope_matches_search(env: Path) -> None:
    _write_fixture(
        env,
        {
            "ram": {
                "0": {
                    "data": [
                        _raw_offer(1, "DDR4 16GB", 15000, seller_id=1, city="Алматы"),
                        _raw_offer(2, "DDR4 16GB", 20000, seller_id=2, city="Алматы"),
                        _raw_offer(3, "DDR4 16GB", 22000, seller_id=3, city="Алматы"),
                        _raw_offer(4, "DDR4 16GB", 24000, seller_id=4, city="Алматы"),
                        _raw_offer(
                            5, "DDR4 16GB", 90000, seller_id=5, city="Астана", city_id=2
                        ),
                    ],
                    "links": {},
                }
            }
        },
    )
    pid = tools.plan(goal="RAM", queries=["ram"])["id"]
    tools.sync(pid, budget=5)
    det = tools.offers(pid, [1], query="ddr4")["offers"][0]
    # Scoped to offer #1's city (алматы) and query, excluding Astana #5 and self #1.
    assert det["comparison"]["scope"]["city"] == "алматы"
    assert det["comparison"]["scope"]["query"] is True
    assert det["comparison"]["count"] == 3
    assert det["comparison"]["median"] == 22000.0


def test_enforce_rate_limit_blocks_and_unblocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TABERNA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TABERNA_FIXTURE", raising=False)

    with db.connect() as conn:
        db.set_access(conn, "blocked", 1.0)
        conn.commit()
        with pytest.raises(olx.Limited, match="taberna unblock"):
            olx._enforce_rate_limit(conn)

        db.clear_access(conn)
        db.set_access(conn, "retry", time.time() + 120)
        conn.commit()
        with pytest.raises(olx.Limited, match="Rate limited"):
            olx._enforce_rate_limit(conn)

        db.clear_access(conn)
        conn.commit()
        # No longer blocked or rate-limited (last=0 so no sleep).
        olx._enforce_rate_limit(conn)
        assert db.read_access(conn)["last"] > 0


def test_photo_cache_ttl_eviction_and_total_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    olx.clear_photo_cache()
    url1 = "https://apollo.olxcdn.com/v1/files/1/image"
    url2 = "https://apollo.olxcdn.com/v1/files/2/image"
    olx._put_cached_photo(url1, PNG_1X1, "image/png")
    assert olx._get_cached_photo(url1, 1000) == (PNG_1X1, "image/png")

    # Exceeding max_bytes raises ValueError.
    with pytest.raises(ValueError, match="size limit"):
        olx._get_cached_photo(url1, 10)

    # TTL expiry evicts entry.
    with olx._photo_cache_lock:
        olx._photo_cache[url1] = (time.monotonic() - 1.0, PNG_1X1, "image/png")
    assert olx._get_cached_photo(url1, 1000) is None

    # LRU max items eviction.
    monkeypatch.setattr(olx, "_PHOTO_CACHE_MAX_ITEMS", 1)
    olx._put_cached_photo(url1, PNG_1X1, "image/png")
    olx._put_cached_photo(url2, PNG_1X1, "image/png")
    assert olx._get_cached_photo(url1, 1000) is None
    assert olx._get_cached_photo(url2, 1000) is not None
    olx.clear_photo_cache()


def test_curl_parsing_and_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    # Retry-After: numeric, floor at RETRY_MIN_SECONDS, malformed -> default.
    now = 1_700_000_000.0
    assert olx._parse_retry_after(b"120", now=now) == now + 120
    assert olx._parse_retry_after(b"5", now=now) == now + olx.RETRY_MIN_SECONDS
    assert (
        olx._parse_retry_after(b"garbage", now=now) == now + olx.RETRY_DEFAULT_SECONDS
    )

    # curl_info() returns structured dict.
    info = olx.curl_info()
    assert set(info) == {"path", "version", "ok"}

    # _curl parses valid stdout and raises OSError on malformed stdout.
    class FakeProc:
        def __init__(self, rc: int, stdout: bytes, stderr: bytes = b"") -> None:
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    monkeypatch.setattr(
        olx.subprocess,
        "run",
        lambda *a, **kw: FakeProc(0, b'{"data":[]}\n200\napplication/json\n'),
    )
    rc, body, code, ct, ra = olx._curl("https://www.olx.kz/api/v1/offers/")
    assert (rc, body, code, ct, ra) == (
        0,
        b'{"data":[]}',
        200,
        b"application/json",
        b"",
    )

    monkeypatch.setattr(
        olx.subprocess,
        "run",
        lambda *a, **kw: FakeProc(28, b"bad", b"timed out"),
    )
    with pytest.raises(OSError, match="curl exit 28"):
        olx._curl("https://www.olx.kz/api/v1/offers/")


def test_watch_rotates_scopes_and_handles_blocked_and_busy(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from taberna import app

    _write_fixture(
        env,
        {
            "city_id=1&query=q1": {
                "0": {"data": [_raw_offer(1, "Q1", 10000)], "links": {}}
            },
            "city_id=1&query=q2": {
                "0": {"data": [_raw_offer(2, "Q2", 20000)], "links": {}}
            },
        },
    )
    pid = tools.plan(goal="Watch multi", queries=["q1", "q2"])["id"]
    monkeypatch.setattr(app.time, "sleep", lambda _s: None)

    # budget=1 across 2 scopes -> run 1 fetches q1 (done=False), run 2 fetches q2 (done=True)!
    app._watch({"plan_id": pid, "budget": 1, "interval": 10, "max_runs": 2})
    events = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert len(events) == 2
    assert events[0]["done"] is False and events[0]["added"] == 1
    assert events[1]["done"] is True and events[1]["added"] == 1

    # On blocked=1.0, watch stops immediately instead of looping.
    _write_fixture(env, {"city_id=1&query=q1": {"0": {"__http_error__": 403}}})
    app._watch({"plan_id": pid, "budget": 1, "interval": 10, "max_runs": 5})
    ev_blocked = [
        json.loads(line) for line in capsys.readouterr().out.strip().splitlines()
    ]
    assert len(ev_blocked) == 1 and ev_blocked[0]["stopped"] == "blocked"

    # Non-existent plan_id fails immediately instead of looping forever.
    with pytest.raises(ValueError, match="Plan 99999 not found"):
        app._watch({"plan_id": 99999, "budget": 1, "interval": 10, "max_runs": 2})
