import os
import sqlite3
from unittest.mock import patch

from taberna import api, ops, source
from taberna.db import connect
from taberna.market import assess, quote

from .sample import RAM_RULES, Case, lot, sample
from .test_market import RAM, offer


class Release(Case):
    def test_plan_summary_scope_and_age(self):
        self.create()
        self.assertIsNone(api.plans()["plans"][0]["checked_age_seconds"])
        self.assertIsNone(api.status(1)["checked_age_seconds"])
        self.assertIsNone(api.results(1)["checked_age_seconds"])
        api.sync(1, budget=1)
        api.mark(1, 1, favorite=True, hidden=True)
        status = api.status(1)
        run = status["run"]
        assert run is not None
        summary = api.plans()["plans"][0]
        self.assertNotIn("favorites_count", status["plan"])
        self.assertEqual(summary["favorites_count"], 1)
        self.assertEqual(summary["items_in_scope"], status["items_in_scope"])
        self.assertEqual(summary["pending_reviews"], status["pending_reviews"])
        self.assertEqual(summary["unfinished_full"], run["id"])
        self.assertEqual(summary["gaps_count"], len(run["gaps"]))
        self.assertGreater(summary["gaps_count"], 0)
        api.sync(1)
        checked = api.status(1)["plan"]["checked"]
        assert checked is not None
        with patch("time.time", return_value=checked + 31.6):
            self.assertEqual(api.plans()["plans"][0]["checked_age_seconds"], 31)
            self.assertEqual(api.status(1)["checked_age_seconds"], 31)
            page = api.results(1, limit=1)
            self.assertEqual(page["checked_age_seconds"], 31)
        with patch("time.time", return_value=checked + 42):
            self.assertEqual(
                api.results(1, cursor=page["cursor"])["checked_age_seconds"], 42
            )
        api.watch(1, "delete")
        deleted = api.plans()["plans"][0]
        self.assertEqual(
            (
                deleted["items_in_scope"],
                deleted["pending_reviews"],
                deleted["favorites_count"],
                deleted["gaps_count"],
            ),
            (0, 0, 0, 0),
        )
        self.assertIsNone(deleted["checked_age_seconds"])
        self.assertIsNone(deleted["unfinished_full"])

    def test_missing_price_budget_and_cursor(self):
        self.create()
        items = [lot(1), lot(2, None), lot(3, None), lot(4, 40000), lot(5, None)]
        items[-1]["params"][0]["value"]["type"] = "arranged"
        self.feed({"*": {"0": {"data": items}}})
        api.sync(1)
        api.mark(1, 3, hidden=True)
        self.assertEqual(api.results(1)["unpriced_excluded"], 0)
        self.assertEqual(
            api.results(1, min_price=1, group="hidden")["unpriced_excluded"], 1
        )
        self.assertEqual(
            api.results(1, max_price=20000, category_id=458)["unpriced_excluded"], 0
        )
        self.assertEqual(
            api.results(1, max_price=20000, text="absent")["unpriced_excluded"], 0
        )
        filtered = api.results(1, max_price=20000, exclude_arranged=True)
        self.assertEqual(filtered["unpriced_excluded"], 1)
        self.assertEqual([x["id"] for x in filtered["items"]], [1])
        self.assertIn("ddr", filtered["items"][0]["comparison"]["criteria"])
        pending = api.results(1, group="pending", max_price=20000)
        self.assertEqual(
            pending["items"][0]["criteria"],
            filtered["items"][0]["comparison"]["criteria"],
        )
        for sort in ("price_asc", "price_desc"):
            page = api.results(
                1, max_price=20000, include_unpriced=True, sort=sort, limit=1
            )
            self.assertEqual(page["unpriced_excluded"], 0)
            self.assertEqual(page["total"], 3)
            self.assertEqual(page["items"][0]["id"], 1)
            self.assertIsNone(
                api.results(1, cursor=page["cursor"])["items"][0]["price"]
            )
            with self.assertRaisesRegex(ValueError, "Cursor filters"):
                api.results(1, max_price=20000, sort=sort, cursor=page["cursor"])

    def test_cursor_from_previous_response_schema_requires_refresh(self):
        self.create()
        api.sync(1)
        page = api.results(1, limit=1)
        with connect() as db:
            db.execute("update views set body=json_remove(body, '$.unpriced_excluded')")
        with self.assertRaisesRegex(ValueError, "Refresh results"):
            api.results(1, cursor=page["cursor"])

    def test_non_match_comparison_reason(self):
        self.create()
        api.sync(1)
        card = next(x for x in api.results(1, group="check")["items"] if x["id"] == 8)
        self.assertIn("decision=match", card["comparison"]["reason"])

    def test_no_peer_scan_for_ambiguous_offer(self):
        self.create()
        api.sync(1)
        with patch("taberna.market.assess", wraps=assess) as evaluate:
            result = api.offer(1, 8)
        self.assertEqual(result["offer"]["analysis"]["decision"], "check")
        self.assertEqual(evaluate.call_count, 1)

    def test_scenario_validation(self):
        values = dict(resale_price=20000, resale_basis="fixture", costs=0)
        for override in [
            dict(resale_basis="  "),
            dict(costs=float("nan")),
            dict(minimum_profit=-1),
            dict(shipping=-1),
        ]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                api.ResaleScenario.model_validate(values | override)
        api.plan(api.Config(goal="ОЗУ", queries=["жедел жад"]))
        api.sync(1)
        with self.assertRaisesRegex(ValueError, "resale plan"):
            api.offer(1, 1, api.ResaleScenario.model_validate(values))

    def test_search_coverage_and_variants(self):
        self.create()
        pair = lot(12, 50000, "ОЗУ DDR4 разные 2*8GB, 2*16GB")
        self.feed(
            {
                "жедел жад": {"0": {"data": [pair]}},
                "458": {"0": {"data": [pair, lot(2, 2000, "Оперативка")]}},
            }
        )
        partial_run = api.sync(1, budget=1)["run"]
        assert partial_run is not None
        partial = partial_run["coverage"]
        self.assertEqual(partial["segment_states"], {"pending": 1, "untried": 1})
        full_run = api.sync(1)["run"]
        assert full_run is not None
        full = full_run["coverage"]
        self.assertEqual(full["search_ids"], 2)
        self.assertEqual(full["single_segment_ids"], 1)
        self.assertEqual(full["exclusive_by_segment"], {"city_id=1&category_id=458": 1})
        view = api.results(1, group="check", limit=1, compact=False)
        self.assertEqual(view["coverage"], full)
        self.assertEqual(view["items"][0]["id"], 12)
        self.assertEqual(set(view["items"][0]["variants"]["module_gb"]), {8, 16})
        self.assertIsNone(view["items"][0]["facts"]["module_gb"])
        compact = api.results(1, group="check", limit=1)
        self.assertNotIn("coverage", compact)
        self.assertNotIn("gaps", compact)
        summary = compact["coverage_summary"]
        assert summary is not None
        self.assertEqual(summary["search_ids"], 2)
        self.assertEqual(summary["gaps_count"], 0)
        self.assertEqual(compact["page_size"], 1)
        self.assertEqual(compact["offset"], 0)
        self.assertEqual(compact["remaining_items"], compact["total"] - 1)
        self.assertEqual(compact["truncated"], compact["total"] > 1)
        api.sync(1, budget=1, mode="fresh")
        self.assertEqual(
            api.results(1, cursor=view["cursor"], compact=False)["coverage"], full
        )

    def test_old_database_and_new_scope(self):
        self.create()
        api.sync(1)
        api.mark(1, 1, note="saved")
        with connect() as db:
            db.execute("drop index if exists items_plan_scope")
            db.execute("alter table items drop column scope")
            db.execute("pragma user_version=1")
        self.assertEqual(api.results(1)["total"], 9)
        api.plan(api.Config(goal="Рубашка", queries=["рубашка"]), 1)
        self.assertEqual(api.results(1)["total"], 0)
        api.watch(1, "start")
        self.feed({"*": {"0": {"data": [lot(50, desc="Рубашка")]}}})
        ops.tick()
        self.assertEqual(api.results(1)["total"], 1)
        self.assertEqual(api.offer(1, 1)["offer"]["note"], "saved")
        self.assertFalse(api.offer(1, 1)["offer"]["in_scope"])
        self.create()
        self.feed({"*": {"0": {"data": [lot(1, 9000)]}}})
        api.sync(2)
        self.assertEqual([e["kind"] for e in api.events(1)["events"]], ["summary"])

    def test_full_fresh_resume(self):
        self.create()
        api.watch(1, "start")
        ops.tick()
        full = api.sync(1, budget=1)["run"]
        assert full is not None
        data = sample()
        data["жедел жад"]["0"]["data"].append(lot(44))
        self.feed(data)
        with connect() as db:
            db.execute("update runs set started=started-350,ended=ended-20")
        ops.tick()
        fresh = api.status(1)["run"]
        assert fresh is not None
        self.assertEqual(fresh["mode"], "fresh")
        self.assertEqual(fresh["unfinished_full"], full["id"])
        self.assertEqual(api.events(1)["events"][-1]["id"], 44)
        ops.tick()
        current = api.status(1)["run"]
        assert current is not None
        self.assertEqual(current["id"], full["id"])
        self.assertFalse(current["todo"])
        self.assertIsNone(current["unfinished_full"])
        self.assertEqual(api.offer(1, 44)["offer"]["status"], "active")

    def test_broken_segment_does_not_starve_others(self):
        self.create()
        data = sample()
        data["жедел жад"]["0"] = "offline"
        self.feed(data)
        run_off = api.sync(1)["run"]
        assert run_off is not None
        self.assertEqual(run_off["error"], "offline")
        run_partial = api.sync(1)["run"]
        assert run_partial is not None
        self.assertEqual(run_partial["unique"], 7)
        self.feed(sample())
        run_all = api.sync(1)["run"]
        assert run_all is not None
        self.assertEqual(run_all["unique"], 9)

    def test_invalid_page_atomic(self):
        self.create()
        for bad in (dict(last_refresh_time=[]), dict(id=2**64), dict(city_id=[])):
            row = lot(2)
            if "city_id" in bad:
                row["location"]["city"]["id"] = []
            else:
                row.update(bad)
            self.feed({"*": {"0": {"data": [lot(1), row]}}})
            run = api.sync(1, mode="full")["run"]
            assert run is not None and run["error"] is not None
            self.assertIn("Invalid OLX response", run["error"])
            self.assertEqual(run["unique"], 0)

    def test_quiet_queue(self):
        api.plan(
            api.Config(
                goal="ОЗУ",
                mode="resale",
                queries=["ram"],
                alert_checks=False,
                rules=RAM_RULES,
            )
        )
        self.feed({})
        api.watch(1, "start")
        ops.tick()
        self.feed({"*": {"0": {"data": [lot(1), lot(2, desc="ОЗУ DDR4 без тестов")]}}})
        api.sync(1)
        self.assertEqual([x["id"] for x in api.events(1)["events"]], [None, 1])
        self.assertEqual(api.results(1, "pending")["total"], 2)
        self.assertEqual(api.results(1, "check")["items"][0]["id"], 2)

    def test_same_seller_and_uncertain_peers(self):
        target = offer(1, seller_id=20)
        peers = [
            offer(2, seller_id=20),
            offer(3, 19000, seller_id=30),
            offer(4, 18000, seller_id=30),
            offer(5, 21000, seller_id=40),
        ]
        item = offer(6)
        item["analysis"] = dict(assess(item, RAM), decision="check")
        q = quote(target, [*peers, item], RAM)
        self.assertEqual([x["id"] for x in q["examples"]], [4, 5])
        self.assertIsNone(q["discount_pct"])
        self.assertIsNone(quote(offer(7, last_seen=1), peers, RAM)["median"])

    def test_ambiguous_language(self):
        for title in (
            "неисправностей нет",
            "не проверял, предположительно рабочая",
            "рабочая? не знаю",
        ):
            self.assertEqual(
                assess({"title": "DDR-4 2x16 " + title}, RAM)["decision"], "check"
            )
        self.assertEqual(
            assess(offer(1, title="Системный блок", description=""), RAM)["decision"],
            "check",
        )
        for goal, title in (
            ("iPhone 14 Pro 256 ГБ", "iPhone 13 128 ГБ"),
            ("Trek Marlin 7", "Trek Marlin 5"),
            ("ThinkPad T14 Gen 2", "ThinkPad T14 Gen 1"),
        ):
            self.assertEqual(
                assess({"title": title}, {"goal": goal})["decision"], "check"
            )

    def test_block_page(self):
        del os.environ["TABERNA_FIXTURE"]
        with connect() as db, patch("taberna.source.subprocess.run") as request:
            request.return_value.stdout = b"access challenge\n200\ntext/html\n"
            request.return_value.returncode = 0
            with self.assertRaises(source.Limited):
                source.fetch(db, {})
            with self.assertRaises(source.Limited):
                source.fetch(db, {})
            self.assertEqual(request.call_count, 1)

    def test_invalid_restore_schema(self):
        self.create()
        backup = self.path.parent / "copy.sqlite"
        ops.command("backup", backup)
        db = sqlite3.connect(backup)
        try:
            db.execute("drop index if exists items_plan_scope")
            db.execute("alter table items drop column scope")
        finally:
            db.close()
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            ops.command("restore", backup)
        self.assertEqual(api.plans()["plans"][0]["revision"], 1)

    def test_missing_during_baseline_and_detail_failure(self):
        self.create()
        api.sync(1)
        data = sample()
        removed = data["458"]["0"]["data"].pop(0)
        data["details"] = {"2": {"data": removed}}
        self.feed(data)
        api.watch(1, "start")
        api.sync(1, budget=4)
        card = api.results(1, "check")["items"]
        self.assertTrue(any(x["id"] == 2 and x["pending_detail"] for x in card))
        with patch("taberna.crawl.fetch", side_effect=source.Limited("429")):
            run_429 = api.sync(1)["run"]
            assert run_429 is not None
            self.assertEqual(run_429["error"], "429")
        self.assertIsNone(api.offer(1, 1)["comparison"]["discount_pct"])
        run = api.sync(1)["run"]
        assert run is not None
        self.assertEqual(run["unique"], 9)
        self.assertEqual(run["coverage"]["search_ids"], 8)
        self.assertNotIn("detail", run["coverage"]["exclusive_by_segment"])
        self.assertEqual(api.offer(1, 1)["comparison"]["discount_pct"], 25)
        self.assertNotIn("history", api.offer(1, 2))
        self.assertEqual(api.offer(1, 2)["history_count"], 1)
        self.assertEqual(len(api.offer(1, 2, include_history=True)["history"]), 1)

    def test_null_detail_is_not_404(self):
        del os.environ["TABERNA_FIXTURE"]
        with connect() as db, patch("taberna.source.subprocess.run") as request:
            request.return_value.stdout = b'{"data":null}\n200\napplication/json\n'
            request.return_value.returncode = 0
            with self.assertRaises(ValueError):
                source.fetch(db, {}, 1)

    def test_lens_compatibility(self):
        cfg = {
            "goal": "Камера Sony A7 III",
            "rules": {
                "extract": [
                    {"key": "lens", "pattern": r"\bс\s+объектив\w*\b", "value": True},
                    {
                        "key": "lens_range",
                        "pattern": r"(?<![\d-])(\d{2}\s*[-–]\s*\d{2})(?![\d-])",
                    },
                ],
                "compare_keys": ["model", "lens", "lens_range"],
                "unit_default": "kit",
            },
        }

        def camera(i, lens):
            return offer(
                i, title="Камера Sony A7 III с объективом " + lens, description=""
            )

        target = camera(1, "28–70")
        peers = [camera(2, "28-70 мм"), camera(3, "24-70"), camera(4, "")]
        self.assertEqual([x["id"] for x in quote(target, peers, cfg)["examples"]], [])
        self.assertEqual(quote(peers[-1], [target], cfg)["count"], 0)
        self.assertEqual(
            quote(camera(5, "35mm"), [camera(6, "50 мм")], cfg)["count"], 0
        )
        self.assertNotIn(
            "lens_range", assess(camera(7, "куплен 2026-12-26"), cfg)["facts"]
        )

    def test_unknown_city(self):
        data = sample()
        del data["жедел жад"]["0"]["data"][0]["location"]
        self.feed(data)
        self.create()
        api.plan(api.Config(goal="ОЗУ", queries=["жедел жад"]))
        for pid, decision in [(1, "exclude"), (2, "check")]:
            api.sync(pid)
            self.assertEqual(
                api.offer(pid, 1)["offer"]["analysis"]["decision"], decision
            )

    def test_resume_restarts_interrupted_watch(self):
        self.create()
        api.watch(1, "start")
        ops.tick()
        api.sync(1, budget=1, mode="full")
        api.watch(1, "pause")
        data = sample()
        data["жедел жад"]["0"]["data"].append(lot(56))
        self.feed(data)
        api.watch(1, "resume")
        ops.tick()
        self.assertEqual(api.events(1)["events"][-1]["id"], 56)

    def test_reconcile_after_split_and_settings_change(self):
        cfg = api.Config(goal="ОЗУ", queries=["ram"])
        api.plan(cfg)
        self.feed({"*": {"0": {"data": [lot(1)]}}})
        api.sync(1)
        cfg.interval = 360
        api.plan(cfg, 1)
        self.assertIsNone(api.status(1)["run"])

        def split_page(_db, params, detail, **_kwargs):
            if detail:
                self.assertEqual(detail, 1)
                return {"data": None}
            if "owner_type" in params:
                return {"data": []}
            return {"data": [lot(2)], "links": {"next": {"href": "?offset=1050"}}}

        with patch("taberna.crawl.fetch", side_effect=split_page):
            run = api.sync(1)["run"]
        assert run is not None
        self.assertFalse(run["gaps"])
        self.assertEqual(api.offer(1, 1)["offer"]["status"], "unavailable")

    def test_no_remote_leak_or_inconsistent_unit(self):
        api.plan(api.Config(goal="ОЗУ", queries=["жедел жад"], categories=[458]))
        api.sync(1)
        self.assertFalse(api.results(1, "remote")["total"])
        analysis = api.offer(1, 1)["offer"]["analysis"]
        analysis["unit"] = "piece"
        with self.assertRaisesRegex(ValueError, "price_unit"):
            api.review(1, 1, 1, 1, **analysis)

    def test_failing_fresh_does_not_block_full(self):
        self.create()
        api.watch(1, "start")
        ops.tick()
        full = api.sync(1, budget=1)["run"]
        assert full is not None
        data = sample()
        data["458"]["0"] = "offline"
        self.feed(data)
        fresh_err = api.sync(1, mode="fresh")["run"]
        assert fresh_err is not None
        self.assertEqual(fresh_err["error"], "offline")
        self.feed(sample())
        ops.tick(True)
        resumed = api.status(1)["run"]
        assert resumed is not None
        self.assertEqual(resumed["id"], full["id"])

    def test_results_filters_sort_cursor_and_categories(self):
        self.create()
        arranged = lot(4, 15000, "Товар 4")
        arranged["params"][0]["value"]["type"] = "arranged"
        items = [
            {**lot(1, 10000, "Товар 1"), "category": {"id": 100}},
            {**lot(2, 20000, "Товар 2"), "category": {"id": 100}},
            {**lot(3, 30000, "Товар 3"), "category": {"id": 200}},
            {**arranged, "category": {"id": 100}},
            {**lot(5, 25000, "Товар 5"), "category": {"id": 200}},
        ]
        self.feed({"жедел жад": {"0": {"data": items}}, "458": {"0": {"data": []}}})
        status = api.sync(1)
        self.assertEqual(
            status["categories_seen"],
            [{"category_id": 100, "count": 3}, {"category_id": 200, "count": 2}],
        )
        # Cursor preserves initial limit (page_size)
        page1 = api.results(1, limit=2, sort="price_asc")
        self.assertEqual([x["id"] for x in page1["items"]], [1, 4])
        self.assertEqual(page1["page_size"], 2)
        self.assertEqual(page1["offset"], 0)
        self.assertEqual(page1["remaining_items"], 3)
        self.assertTrue(page1["truncated"])
        self.assertEqual(page1["categories_seen"], status["categories_seen"])
        self.assertEqual(page1["items"][0]["category_id"], 100)
        page2 = api.results(1, cursor=page1["cursor"])
        self.assertEqual([x["id"] for x in page2["items"]], [2, 5])
        self.assertEqual(page2["offset"], 2)
        self.assertEqual(page2["page_size"], 2)
        self.assertEqual(page2["remaining_items"], 1)
        # Filters & sorts
        self.assertEqual(
            [
                x["id"]
                for x in api.results(
                    1,
                    min_price=15000,
                    max_price=25000,
                    exclude_arranged=True,
                    sort="price_desc",
                )["items"]
            ],
            [5, 2],
        )
        self.assertEqual(
            [x["id"] for x in api.results(1, category_id=200, sort="newest")["items"]],
            [3, 5],
        )
        self.assertEqual(
            len(api.results(1, sort="discount")["items"]),
            5,
        )
        with self.assertRaisesRegex(ValueError, "min_price"):
            api.results(1, min_price=30000, max_price=10000)

    def test_results_price_filter_keeps_peer_pool_intact(self):
        self.create()
        items = [
            {
                **lot(1, 15000, "DDR4 2x16 рабочая за комплект"),
                "user": {"id": 1},
                "category": {"id": 458},
            },
            {
                **lot(2, 20000, "DDR4 2x16 рабочая за комплект"),
                "user": {"id": 2},
                "category": {"id": 458},
            },
            {
                **lot(3, 25000, "DDR4 2x16 рабочая за комплект"),
                "user": {"id": 3},
                "category": {"id": 458},
            },
            {
                **lot(4, 30000, "DDR4 2x16 рабочая за комплект"),
                "user": {"id": 4},
                "category": {"id": 458},
            },
        ]
        self.feed({"жедел жад": {"0": {"data": items}}, "458": {"0": {"data": []}}})
        api.sync(1)
        unfiltered = api.results(1, group="match")["items"]
        filtered = api.results(1, group="match", max_price=16000)["items"]
        self.assertEqual([x["id"] for x in filtered], [1])
        base_cmp = next(x["comparison"] for x in unfiltered if x["id"] == 1)
        self.assertEqual(filtered[0]["comparison"], base_cmp)
        self.assertEqual(filtered[0]["comparison"]["median"], 25000)
        self.assertEqual(filtered[0]["comparison"]["discount_pct"], 40.0)

    def test_offer_summary_photos_total_and_status_counts(self):
        self.create()
        pre_sync = api.status(1)
        self.assertEqual(pre_sync["items_in_scope"], 0)
        self.assertEqual(pre_sync["pending_reviews"], 0)

        photos = [
            {
                "id": idx,
                "link": f"https://ireland.apollo.olxcdn.com/v1/files/p{idx}/image;s={{width}}x{{height}}",
                "width": 800,
                "height": 600,
            }
            for idx in range(25)
        ]
        items = [
            {**lot(1, 15000, "DDR4 2x16 рабочая за комплект"), "photos": photos},
            {**lot(2, 16000, "DDR4 2x16 рабочая за комплект")},
            {**lot(3, 17000, "DDR4 2x16 рабочая за комплект")},
            {**lot(4, 18000, "DDR4 2x16 рабочая за комплект"), "status": "removed"},
        ]
        self.feed({"жедел жад": {"0": {"data": items}}, "458": {"0": {"data": []}}})
        synced = api.sync(1)
        self.assertEqual(synced["items_in_scope"], 4)
        self.assertEqual(synced["pending_reviews"], 3)

        detail = api.offer(1, 1)
        self.assertEqual(detail["photos_total"], 25)
        self.assertEqual(detail["offer"]["photos_total"], 25)
        self.assertEqual(len(detail["offer"]["photos"]), 20)

        # Hiding one and reviewing one must match results(group="pending")["pending_reviews"].
        api.mark(1, 2, hidden=True)
        api.review(
            plan_id=1,
            offer_id=1,
            version=detail["offer"]["version"],
            revision=detail["revision"],
            decision="match",
            reason="checked",
            facts={"price_unit": "kit"},
            evidence={"price_unit": "за комплект"},
            unit="kit",
        )
        after = api.status(1)
        pending = api.results(1, group="pending")
        self.assertEqual(after["items_in_scope"], 4)
        self.assertEqual(after["pending_reviews"], 1)
        self.assertEqual(after["pending_reviews"], pending["pending_reviews"])
