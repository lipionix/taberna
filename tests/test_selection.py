from taberna import api, market
from taberna.db import connect

from .sample import RAM, Case, lot


class Selection(Case):
    def search(self, rows, goal="ОЗУ DDR4 2×16"):
        plan = api.plan(api.Config(goal=goal, queries=["ram"], mode="resale"))
        self.feed({"ram": {"0": {"data": rows}}})
        api.sync(plan["id"])
        return plan["id"]

    def test_difference_snapshot_and_scope(self):
        self.search([lot(1), lot(2), lot(3), lot(9)])
        self.search([lot(1), lot(2), lot(3), lot(4), lot(5)])
        api.mark(1, 1, hidden=True)
        view = api.results(2, new_to_plan=1, limit=1)
        overlap = view["overlap"]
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
                lot(2, 2000, "DDR4 RDIMM ECC 2×16, рабочая, 3200 МГц и 3000 МГц"),
                lot(3, 75000, "DDR4 две планки по 16 ГБ, рабочие за обе"),
                lot(4, 65000, "DDR4 2×16, рабочие за комплект"),
            ],
            "DDR4 DIMM 2x16",
        )
        cards = api.results(1, group="check")["items"]
        self.assertEqual([x["id"] for x in cards], [4, 3, 1, 2])
        self.assertIn("форм-фактор", cards[0]["question"])
        self.assertEqual(cards[2]["variants"]["module_gb"], [8, 16])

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
        cfg = {"goal": "DDR4 2x16", "mode": "resale"}
        for quantity in ("две планки по 16 ГБ", "два модуля по 16gb"):
            a = market.assess(
                {"title": f"DDR4 {quantity}, рабочие, TM5 anta777, перешёл на DDR5"},
                cfg,
            )
            self.assertEqual(a["decision"], "match")
            self.assertEqual(a["facts"]["total_gb"], 32)
            self.assertEqual(a["facts"]["upgrade_to"], "DDR5")
            self.assertNotIn("model", a["facts"])
        a = market.assess({"title": "DDR4 или DDR5 две планки по 16 ГБ рабочие"}, cfg)
        self.assertTrue(a["conflict"])
        self.assertEqual(a["decision"], "check")

    def test_same_seller_and_duplicate(self):
        repeated = lot(2, 16000)
        repeated["user"] = {"id": 1}
        self.search([lot(1), repeated, lot(3, 18000)])
        page = api.results(1, limit=1)
        self.assertEqual(
            api.results(1, cursor=page["cursor"])["items"][0]["same_seller_as"], 1
        )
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
