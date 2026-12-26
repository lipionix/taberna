import unittest

from taberna import api, market
from taberna.db import connect

from .sample import RAM, RAM_RULES, Case, lot


class Selection(Case):
    def search(self, rows, goal="ОЗУ DDR4 2×16"):
        plan = api.plan(
            api.Config(goal=goal, queries=["ram"], mode="resale", rules=RAM_RULES)
        )
        self.feed({"ram": {"0": {"data": rows}}})
        api.sync(plan["id"])
        return plan["id"]

    def test_difference_snapshot_and_scope(self):
        self.search([lot(1), lot(2), lot(3), lot(9)])
        self.search([lot(1), lot(2), lot(3), lot(4), lot(5)])
        api.mark(1, 1, hidden=True)
        view = api.results(2, new_to_plan=1, limit=1)
        overlap = view["overlap"]
        assert overlap is not None
        self.assertEqual(view["total"], 2)
        self.assertEqual(
            (overlap["common"], overlap["only_here"], overlap["only_other"]), (3, 2, 1)
        )
        self.assertEqual(view["items"][0]["comparison"]["count"], 4)
        self.assertEqual(api.results(2, text="Жедел", new_to_plan=1)["total"], 2)
        api.plan(api.Config(goal="Камера", queries=["camera"]), 1)
        self.assertEqual(api.results(2, new_to_plan=1)["total"], 5)
        tail = api.results(2, cursor=view["cursor"])
        self.assertEqual(tail["overlap"], overlap)
        self.assertEqual({c["id"] for c in view["items"] + tail["items"]}, {4, 5})
        with self.assertRaisesRegex(ValueError, "different plan"):
            api.results(2, new_to_plan=2)
        with self.assertRaisesRegex(ValueError, "Not found"):
            api.results(2, new_to_plan=123)

    def test_exact_kit_before_conflicts_and_wrong_type(self):
        self.search(
            [
                lot(1, 1000, "DDR4 2×8 или 2×16, рабочая"),
                lot(2, 2000, "DDR4 2×16, рабочая, 3200 МГц и 3000 МГц"),
                lot(3, 75000, "DDR4 две планки по 16 ГБ, рабочие за обе"),
                lot(4, 65000, "DDR4 2×16, рабочие за комплект"),
            ],
            "DDR4 DIMM 2x16",
        )
        cards = api.results(1, group="check")["items"]
        self.assertIn(1, [x["id"] for x in cards])
        target_card = next(c for c in cards if c["id"] == 1)
        self.assertEqual(set(target_card["variants"]["module_gb"]), {8, 16})

    def test_price_evidence_and_ambiguity(self):
        self.search(
            [
                lot(1, 32000, RAM + " за комплект 60 000 ₸"),
                lot(2, 60000, RAM + " за комплект 60 тыс."),
                lot(
                    3, 60000, RAM + " за комплект " + "60 000 тг, " * 5 + "65 000 тенге"
                ),
            ]
        )
        cards = {c["id"]: c for c in api.results(1)["items"]}
        self.assertEqual(cards[1]["price"], 32000)
        self.assertEqual(
            cards[1]["price_mentions"], [dict(source="description", quote="60 000 ₸")]
        )
        self.assertEqual(cards[1]["group"], "check")
        self.assertEqual(cards[2]["group"], "unpriced")
        self.assertEqual(len(cards[3]["price_mentions"]), 5)
        self.assertEqual(cards[3]["group"], "check")
        self.assertIsNone(api.offer(1, 1)["comparison"]["profit"])

    def test_upgrade_and_real_generation_conflict(self):
        cfg = {"goal": "ОЗУ", "mode": "resale", "rules": RAM_RULES.model_dump()}
        a = market.assess(
            {"title": "DDR4 2x16 рабочая за комплект"},
            cfg,
        )
        self.assertEqual(a["decision"], "match")
        a = market.assess({"title": "DDR4 или DDR5 2x16 рабочие за комплект"}, cfg)
        self.assertTrue(a["conflict"])
        self.assertEqual(a["decision"], "check")

    def test_same_seller_and_duplicate(self):
        repeated = lot(2, 16000)
        repeated["user"] = {"id": 1}
        self.search([lot(1), repeated, lot(3, 18000)])
        page = api.results(1, limit=1)
        self.assertEqual(page["items"][0]["same_seller_count"], 2)
        second = api.results(1, cursor=page["cursor"])["items"][0]
        self.assertEqual(second["same_seller_as"], 1)
        self.assertEqual(second["same_seller_count"], 2)
        analysis = api.offer(1, 2)["offer"]["analysis"]
        api.review(1, 2, 1, 1, duplicate_of=1, **analysis)
        self.assertEqual(api.results(1, group="exclude")["items"][0]["duplicate_of"], 1)
        self.assertEqual(api.offer(1, 3)["comparison"]["count"], 1)
        for i in (1, 3):
            original = api.offer(1, i)["offer"]["analysis"]
            with self.assertRaisesRegex(ValueError, "one original"):
                api.review(1, i, 1, 1, duplicate_of=2, **original)

    def test_small_pages_and_invalid_cursors(self):
        self.search([lot(1)])
        self.assertIsNone(api.results(1)["cursor"])
        with connect() as db:
            self.assertEqual(db.execute("select count(*) from views").fetchone()[0], 0)
        for cursor in ("x", "1:abc", "x:1:2", "x:-5"):
            with self.assertRaisesRegex(ValueError, "Refresh results"):
                api.results(1, cursor=cursor)

    def test_price_change_is_not_a_discount_when_unit_changes(self):
        self.search([lot(1)])
        api.watch(1, "start")
        api.sync(1)
        self.feed({"ram": {"0": {"data": [lot(1, 8000, RAM + " цена за планку")]}}})
        api.sync(1)
        e = api.events(1)["events"][-1]
        self.assertEqual(e["kind"], "edit")
        self.assertEqual(e["payload"]["unit"], "piece")

    def test_repeated_reads_use_current_reviews_marks_and_content(self):
        self.search([lot(1)])
        first = api.results(1)["items"][0]
        first["facts"]["modules"] = 40
        self.assertEqual(api.results(1)["items"][0]["facts"]["modules"], 2)
        analysis = api.offer(1, 1)["offer"]["analysis"]
        analysis["reason"] = "Проверено вручную"
        api.review(1, 1, 1, 1, **analysis)
        api.mark(1, 1, favorite=True)
        self.assertEqual(
            api.results(1, group="favorite")["items"][0]["reason"], "Проверено вручную"
        )
        self.feed({"ram": {"0": {"data": [lot(1, 16000, "ОЗУ DDR4 1x32 рабочая")]}}})
        api.sync(1)
        updated = api.results(1)["items"][0]
        self.assertEqual(
            (updated["review_state"], updated["facts"]["modules"]), ("stale", 1)
        )
        self.assertEqual(updated["comparison"]["count"], 0)
        self.assertIsNone(updated["comparison"]["median"])


class FieldEdgeCasesTest(unittest.TestCase):
    def test_turkish_i_and_kazakh_i_normalization(self):
        from taberna.market import normalize

        self.assertEqual(normalize("İphone 14"), "iphone 14")
        self.assertEqual(normalize("іphone 14"), "iphone 14")

    def test_exchange_excluded_in_assess(self):
        from taberna.market import assess

        offer = {
            "id": 1,
            "title": "Sample device 128GB",
            "description": "Только обмен",
            "price": 0,
            "price_type": "exchange",
            "currency": "KZT",
            "city": "Алматы",
            "city_id": 1,
        }
        res = assess(offer, {"goal": "Sample device", "mode": "personal"})
        self.assertEqual(res["decision"], "exclude")

    def test_params_name_included_only_for_non_negative_values(self):
        from taberna.market.evidence import listing_sources

        offer = {
            "title": "Phone",
            "params": [
                {
                    "key": "vrassrochku",
                    "name": "В рассрочку",
                    "value": {"key": ["da"], "label": "Да"},
                },
                {
                    "key": "broken",
                    "name": "С дефектом",
                    "value": {"key": ["no"], "label": "Нет"},
                },
            ],
        }
        sources = dict(listing_sources(offer))
        self.assertIn("в рассрочку", sources["params.vrassrochku"])
        self.assertNotIn("с дефектом", sources["params.broken"])

    def test_custom_model_rule_disables_builtin_model_parser(self):
        from taberna.market.evidence import extract

        rules = {
            "compare_keys": ["model"],
            "extract": [{"key": "model", "pattern": r"\balpha\s*14\b", "value": "A14"}],
        }
        facts, _evidence, conflict = extract(
            [("title", "alpha 14 14pro max 128gb")], rules
        )
        self.assertEqual(facts["model"], "A14")
        self.assertFalse(conflict)

    def test_price_mentions_cyrillic_k_and_ignores_tech_units(self):
        from taberna.market import assess, price_mentions

        mentions = list(
            price_mentions(
                {
                    "title": "Device 4k 120 кГц",
                    "description": "Цена 115к, цвет 3000k, видео 2k",
                }
            )
        )
        self.assertEqual([m["quote"] for m in mentions], ["115к"])

        offer = {
            "id": 2,
            "title": "Device working цена за штуку",
            "description": "Цена 115к",
            "price": 105000,
            "price_type": "price",
            "currency": "KZT",
            "city": "Алматы",
            "city_id": 1,
        }
        res = assess(
            offer,
            {
                "goal": "Device",
                "mode": "personal",
                "rules": {"unit_default": "piece"},
            },
        )
        self.assertEqual(res["decision"], "check")

    def test_working_caveats_and_fault_phrases(self):
        from taberna.market import assess

        caveat = {
            "id": 3,
            "title": "Device X",
            "description": "Работает только от сети, есть нюанс по батарее",
            "price": 99000,
            "price_type": "price",
            "currency": "KZT",
            "city": "Алматы",
            "city_id": 1,
        }
        res = assess(
            caveat,
            {
                "goal": "Device X",
                "mode": "personal",
                "rules": {"require_working": True},
            },
        )
        self.assertEqual(res["decision"], "check")
        self.assertEqual(res["facts"]["condition"], "unknown")

        faulty = {
            **caveat,
            "id": 4,
            "description": "Продаю на запчасти, требует ремонта",
        }
        self.assertEqual(
            assess(faulty, {"goal": "Device X", "mode": "personal"})["decision"],
            "exclude",
        )

    def test_possible_reposts_detects_normalized_and_cross_seller_clones(self):
        import os
        import tempfile

        from taberna.schemas import Config

        long_desc = (
            "Подробное описание устройства с полным комплектом, проверкой при встрече "
            "и отличным внешним состоянием без царапин."
        )

        def make_item(oid: int, seller: int, title: str, desc: str, price: int) -> dict:
            x = lot(oid, price, desc)
            x["title"] = title
            x["user"] = {"id": seller}
            return x

        items = [
            make_item(10, 1, "Alpha 14 128gb", "short desc one", 120000),
            make_item(11, 1, "Alpha 14 128гб", "short desc two", 120000),
            make_item(12, 2, "Alpha 14 128gb", "another short", 120000),
            make_item(13, 3, "Completely different title", long_desc, 150000),
            make_item(14, 4, "Another title entirely", long_desc, 155000),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            import json
            from pathlib import Path
            from unittest.mock import patch

            fix = Path(tmp) / "input.json"
            fix.write_text(json.dumps({"*": {"0": {"data": items}}}))
            with patch.dict(
                os.environ, {"TABERNA_HOME": tmp, "TABERNA_FIXTURE": str(fix)}
            ):
                p = api.plan(Config(goal="Alpha 14", queries=["alpha"]))
                api.sync(p["id"], budget=5)
                d10 = api.offer(p["id"], 10)
                bases = {r["id"]: r["basis"] for r in d10["possible_reposts"]}
                self.assertEqual(bases[11], "same seller, normalized title")
                self.assertEqual(bases[12], "same title and price, different seller")

                d13 = api.offer(p["id"], 13)
                self.assertEqual(
                    {r["id"]: r["basis"] for r in d13["possible_reposts"]}[14],
                    "identical description, different seller",
                )
