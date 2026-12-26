from unittest.mock import patch

from scripts.measure_queue import measure
from taberna import api, market
from taberna.db import connect
from taberna.market.queue import _feedback

from .sample import Case, lot


class ReviewQueue(Case):
    def prepare(self, items, **kwargs):
        p = api.plan(api.Config(goal="Товар", queries=["товар"], **kwargs))["id"]
        self.feed(
            {"*": {"0": {"data": items, "metadata": {"total_elements": len(items)}}}}
        )
        api.sync(p)
        return p

    def test_weak_evidence_and_alerts(self):
        p = self.prepare([], rules=api.Rules(unit_default="piece"))
        api.watch(p, "start")
        api.sync(p)
        examples = [
            "Есть гарантия на брак",
            "Заберём вашу старую или неисправную технику",
            "Скидка на вашу не рабочую технику",
            "В подарок другой товар, есть битые пиксели",
            "Проверим на битые пиксели",
            "В рабочем состоянии, можно и на запчасти",
            "Если не работает, вернём деньги",
        ]
        items = [dict(lot(i, desc=t), title="Товар") for i, t in enumerate(examples, 1)]
        items.append(dict(lot(20, desc="Требует ремонта"), title="Товар"))
        self.feed({"*": {"0": {"data": items}}})
        api.sync(p)
        cards = api.results(p, "pending")["items"]
        self.assertEqual(len(cards), len(items))
        self.assertEqual(cards[-1]["priority"], "audit")
        for card in cards[:-1]:
            self.assertEqual(card["group"], "check")
            self.assertEqual(card["signal"]["source"], "description")
            self.assertEqual(card["signal"]["certainty"], "weak")
            self.assertTrue(card["signal"]["quote"])
            self.assertNotIn("comparison", card)
            self.assertIsNone(api.offer(p, card["id"])["comparison"]["median"])
        self.assertEqual(
            {e["id"] for e in api.events(p)["events"] if e["kind"] == "new"},
            set(range(1, 8)),
        )

    def test_contradictory_intent_or_repair_needs_review(self):
        for title, desc, kind in [
            ("Обмен", "Если хотите купить, цена 150 000", "exchange"),
            ("Обмен", "Торг уместен", "exchange"),
            ("Товар", "Подробности по телефону", "exchange"),
            ("Товар в аренду", "Возможен выкуп", "price"),
            ("Ищу нового хозяина", "Товар", "price"),
            ("Товар не в аренду", "Хорошее состояние", "price"),
            ("Товар", "Работает, но деталь под замену", "price"),
            ("Товар", "Есть трещина", "price"),
        ]:
            with self.subTest(title=title, desc=desc):
                result = market.assess(
                    dict(title=title, description=desc, price_type=kind, price=0),
                    {"goal": "Товар"},
                )
                self.assertEqual(result["decision"], "check")
        for desc in (
            "Продаётся с учётом неисправности",
            "Не рабочем состоянии",
            "Не работает",
        ):
            self.assertEqual(
                market.assess(dict(title="Товар", description=desc), {"goal": "Товар"})[
                    "decision"
                ],
                "exclude",
            )
        self.assertEqual(
            market.assess(
                dict(title="Товар на запчасти", description="На запчасти"),
                {"goal": "Товар"},
            )["decision"],
            "exclude",
        )

    def test_whole_snapshot_diversity_and_review_refresh(self):
        items: list[dict] = [
            dict(lot(i, desc="Товар рабочий"), title=f"Товар номер {i}")
            for i in range(1, 41)
        ]
        for x in items[:10]:
            x["user"]["id"] = 100
        items[20]["description"] = "Гарантия на брак"
        items[21]["description"] = "Без проверки"
        items[22]["title"] = "Куплю товар"
        items[23]["status"] = "unavailable"
        p = self.prepare(
            items, rules=api.Rules(require_working=True, unit_default="piece")
        )
        api.mark(p, 25, hidden=True)
        with connect() as db:
            db.execute("update offers set first_seen=1 where id=39")
            db.execute("update offers set first_seen=first_seen+50 where id=40")
        with connect() as db:
            measurement = measure(db, p, [21, 22, 39, 40])
            self.assertEqual(measurement["hits"], {15: 4, 50: 4})
            self.assertEqual(measure(db, p, [])["total"], 38)
            with self.assertRaisesRegex(ValueError, "outside"):
                measure(db, p, [25])
        page = api.results(p, "pending")
        self.assertEqual(
            (page["page_size"], page["total"], page["pending_reviews"]), (15, 38, 38)
        )
        first = page["items"]
        ids = [c["id"] for c in first]
        self.assertTrue({21, 22, 39, 40} <= set(ids))
        self.assertLessEqual(sum(i <= 10 for i in ids), 1)
        self.assertEqual(
            [c["id"] for c in api.results(p, "pending", compact=False)["items"]], ids
        )
        while page["cursor"]:
            page = api.results(p, cursor=page["cursor"])
            ids.extend(c["id"] for c in page["items"])
        self.assertEqual(len(ids), 38)
        self.assertEqual(set(ids), set(range(1, 41)) - {24, 25})
        self.assertEqual(ids[-1], 23)
        api.review(
            p,
            21,
            1,
            1,
            decision="match",
            reason="Условия гарантии",
            facts={},
            unit="piece",
            evidence={"condition": "Гарантия на брак"},
        )
        self.assertNotIn(
            21, [c["id"] for c in api.results(p, "pending", limit=50)["items"]]
        )
        items[20]["description"] = "Гарантия на брак 12 месяцев"
        self.feed({"*": {"0": {"data": items}}})
        api.sync(p)
        updated = next(
            c for c in api.results(p, "pending", limit=50)["items"] if c["id"] == 21
        )
        self.assertEqual(updated["review_state"], "stale")

    def test_identical_titles_and_sellers_never_drop_ids(self):
        items = [
            dict(lot(i, desc="Рабочий"), title="Товар", user={"id": 1})
            for i in range(1, 46)
        ]
        p = self.prepare(items)
        cards = api.results(p, "pending", limit=50)["items"]
        self.assertEqual(sorted(x["id"] for x in cards), list(range(1, 46)))
        self.assertEqual(
            api.results(p, "pending", sort="price_asc", limit=2)["page_size"], 2
        )

    def test_discount_lane_and_review_feedback(self):
        self.create()
        items = [
            dict(lot(i, price), title=f"Продам набор {i}")
            for i, price in enumerate((15000, 18000, 20000, 22000), 1)
        ]
        self.feed({"458": {"0": {"data": items}}})
        api.sync(1)
        cards = api.results(1, "pending")["items"]
        self.assertEqual(next(c for c in cards if c["id"] == 1)["discount_pct"], 25)
        self.assertTrue(any(c["priority"] == "discount" for c in cards))
        row = dict(
            title="Товар особый",
            review_state="current",
            hidden=False,
            pending_detail=False,
            analysis={"decision": "match"},
        )
        self.assertEqual(_feedback([row]), set())
        self.assertEqual(
            _feedback(
                [row, row, dict(row, title="Товар", analysis={"decision": "exclude"})]
            ),
            {"особый"},
        )

    def test_short_fresh_polls_rotate_untried_queries(self):
        p = api.plan(api.Config(goal="Товар", queries=["one", "two", "three"]))["id"]
        self.feed({})
        api.sync(p)
        with patch("taberna.crawl.fetch", return_value={"data": []}) as fetch:
            for _ in range(4):
                api.sync(p, mode="fresh", budget=1)
        self.assertEqual(
            [call.args[1]["query"] for call in fetch.call_args_list],
            ["one", "two", "three", "one"],
        )

    def test_brief_preserves_conflict_reason(self):
        from taberna.market.queue import brief

        p = api.plan(api.Config(goal="Товар", queries=["товар"]))["id"]
        item = dict(
            lot(1, desc="Товар A7III работает, но требуется ремонт и FX30"),
            title="Товар A7III",
        )
        self.feed({"*": {"0": {"data": [item], "metadata": {"total_elements": 1}}}})
        api.sync(p)
        card = api.results(p, "pending", compact=False)["items"][0]
        short = brief(card)
        self.assertIn("Противоречие:", short["reason"])
        self.assertIn("condition", short["reason"])
        self.assertIn("working", short["reason"])
        self.assertIn("faulty", short["reason"])
        self.assertLessEqual(len(short["reason"]), 100)
