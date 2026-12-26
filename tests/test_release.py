import os
import sqlite3
from unittest.mock import patch

from taberna import api, ops, source
from taberna.db import connect
from taberna.market import assess, quote

from .sample import RAM_RULES, Case, lot, sample
from .test_market import RAM, offer


class Release(Case):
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
        partial = api.sync(1, budget=1)["run"]["coverage"]
        self.assertEqual(partial["segment_states"], {"pending": 1, "untried": 1})
        full = api.sync(1)["run"]["coverage"]
        self.assertEqual(full["search_ids"], 2)
        self.assertEqual(full["single_segment_ids"], 1)
        self.assertEqual(full["exclusive_by_segment"], {"city_id=1&category_id=458": 1})
        view = api.results(1, group="check", limit=1)
        self.assertEqual(view["coverage"], full)
        self.assertEqual(view["items"][0]["id"], 12)
        self.assertEqual(set(view["items"][0]["variants"]["module_gb"]), {8, 16})
        self.assertIsNone(view["items"][0]["facts"]["module_gb"])
        api.sync(1, budget=1, mode="fresh")
        self.assertEqual(api.results(1, cursor=view["cursor"])["coverage"], full)

    def test_old_database_and_new_scope(self):
        self.create()
        api.sync(1)
        api.mark(1, 1, note="saved")
        with connect() as db:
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
        data = sample()
        data["жедел жад"]["0"]["data"].append(lot(44))
        self.feed(data)
        with connect() as db:
            db.execute("update runs set started=started-350,ended=ended-20")
        ops.tick()
        fresh = api.status(1)["run"]
        self.assertEqual(fresh["mode"], "fresh")
        self.assertEqual(fresh["unfinished_full"], full["id"])
        self.assertEqual(api.events(1)["events"][-1]["id"], 44)
        ops.tick()
        current = api.status(1)["run"]
        self.assertEqual(current["id"], full["id"])
        self.assertFalse(current["todo"])
        self.assertIsNone(current["unfinished_full"])
        self.assertEqual(api.offer(1, 44)["offer"]["status"], "active")

    def test_broken_segment_does_not_starve_others(self):
        self.create()
        data = sample()
        data["жедел жад"]["0"] = "offline"
        self.feed(data)
        self.assertEqual(api.sync(1)["run"]["error"], "offline")
        self.assertEqual(api.sync(1)["run"]["unique"], 7)
        self.feed(sample())
        self.assertEqual(api.sync(1)["run"]["unique"], 9)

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
            self.assertEqual(api.sync(1)["run"]["error"], "429")
        self.assertIsNone(api.offer(1, 1)["comparison"]["discount_pct"])
        run = api.sync(1)["run"]
        self.assertEqual(run["unique"], 9)
        self.assertEqual(run["coverage"]["search_ids"], 8)
        self.assertNotIn("detail", run["coverage"]["exclusive_by_segment"])
        self.assertEqual(api.offer(1, 1)["comparison"]["discount_pct"], 25)
        self.assertEqual(len(api.offer(1, 2)["history"]), 1)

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

        def split_page(_db, params, detail):
            if detail:
                self.assertEqual(detail, 1)
                return {"data": None}
            if "owner_type" in params:
                return {"data": []}
            return {"data": [lot(2)], "links": {"next": {"href": "?offset=1050"}}}

        with patch("taberna.crawl.fetch", side_effect=split_page):
            run = api.sync(1)["run"]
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
        data = sample()
        data["458"]["0"] = "offline"
        self.feed(data)
        self.assertEqual(api.sync(1, mode="fresh")["run"]["error"], "offline")
        self.feed(sample())
        ops.tick(True)
        self.assertEqual(api.status(1)["run"]["id"], full["id"])
