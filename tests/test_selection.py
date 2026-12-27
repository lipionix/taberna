import unittest

from pydantic import ValidationError

from taberna import api, market
from taberna.db import connect
from taberna.market.evidence import extract, listing_sources
from taberna.providers import OLX_KZ

from .sample import RAM, RAM_RULES, Case, lot


class Selection(Case):
    def search(self, rows, goal="ОЗУ DDR4 2×16"):
        plan = api.plan(
            api.Config(goal=goal, queries=["ram"], mode="resale", rules=RAM_RULES)
        )
        self.feed({"ram": {"0": {"data": rows}}})
        api.sync(plan["id"])
        return plan["id"]

    def test_city_name_and_manual_location_review(self):
        local, unknown, remote = lot(1), lot(2), lot(3, city=2)
        del local["location"]["city"]["id"]
        del unknown["location"]
        remote["location"]["city"]["name"] = "Алматы"
        self.search([local, unknown, remote])
        self.assertEqual(
            [c["id"] for c in api.results(1, group="unpriced")["items"]], [1]
        )
        for i, expected in [(2, "match"), (3, "exclude")]:
            analysis = api.offer(1, i)["offer"]["analysis"]
            self.assertEqual(analysis["decision"], "exclude")
            analysis.update(decision="match", reason="Ручная проверка")
            api.review(1, i, 1, 1, **analysis)
            self.assertEqual(api.offer(1, i)["offer"]["analysis"]["decision"], expected)
        reviewed = api.results(1, group="check")["items"][0]
        self.assertEqual(
            (reviewed["id"], reviewed["decision"], reviewed["reason"]),
            (2, "match", "Ручная проверка"),
        )
        a = {"decision": "match"}
        market.apply_location(
            a,
            {"city_id": None, "city": "Almaty"},
            {"mode": "personal", "other_cities": False},
        )
        self.assertEqual(a["decision"], "match")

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

    def test_fault_and_purchase_context(self):
        plan = {"goal": "Ноутбук", "rules": {"unit_default": "piece"}}
        for title, description, decision in [
            (
                "Ноутбук",
                "В воскресенье не работаем. В нерабочее время пишите.",
                "match",
            ),
            (
                "Ноутбук",
                "Не битая, не на запчасти, не под ремонт, не требует ремонта, брака нет, битые пиксели отсутствуют.",
                "match",
            ),
            ("Ноутбук", "Нет брака. Битые пиксели не обнаружены. Работает.", "match"),
            ("Ноутбук", "Брака нет, но не работает экран", "check"),
            ("Ноутбук не работает экран", "", "exclude"),
            ("Ноутбук", "В нерабочие часы пишите", "match"),
            ("Нерабочие часы", "", "exclude"),
            (
                "Ноутбук",
                "Отдаю срочно, покупаю новую модель, ищу нового хозяина",
                "check",
            ),
            ("", "Ищу ноутбук", "check"),
            ("Куплю ноутбук", "Срочно", "exclude"),
            ("Продам ноутбук", "Ищу нового хозяина", "match"),
        ]:
            with self.subTest(description=description):
                result = market.assess(dict(title=title, description=description), plan)
                self.assertEqual(result["decision"], decision, result)

    def test_description_fault_phrasing_and_negations(self):
        plan = {"goal": "Устройство", "rules": {"unit_default": "piece"}}
        for description, decision, value in [
            ("Продам ультрабук dell 5410 на запчасти", "check", "faulty"),
            ("Отдам устройство под восстановление", "check", "faulty"),
            ("Можно на запчасти", "check", "possible_fault"),
            ("Корпус поврежден (поломка на фото)", "check", "possible_fault"),
            ("Разбит экран", "check", "possible_fault"),
            ("Без повреждений, не разбит, поломок нет", "match", None),
            ("Работает, без царапин и повреждений", "match", "working"),
            ("Работает, не имеет повреждений", "match", "working"),
            ("Работает, повреждений и поломок нет", "match", "working"),
            ("Работает, нет коробки и поврежден экран", "check", "possible_fault"),
            ("Без зарядки и поврежден корпус", "check", "possible_fault"),
            ("Продам устройство не под восстановление, работает", "match", "working"),
            (
                "Без царапин и повреждений, но разбит экран",
                "check",
                "possible_fault",
            ),
        ]:
            with self.subTest(description=description):
                result = market.assess(
                    {"title": "Устройство", "description": description}, plan
                )
                self.assertEqual(result["decision"], decision, result)
                condition = result["evidence"].get("condition", [])
                self.assertEqual(condition[0]["value"] if condition else None, value)

        for title in ("Устройство повреждено", "Устройство разбито"):
            with self.subTest(title=title):
                result = market.assess({"title": title}, plan)
                self.assertEqual(result["decision"], "check")
                self.assertEqual(
                    result["evidence"]["condition"][0]["value"], "possible_fault"
                )

        param = market.assess(
            {
                "title": "Устройство",
                "params": {"state": "Продам устройство на запчасти"},
            },
            plan,
        )
        self.assertEqual(param["decision"], "check")
        self.assertEqual(param["evidence"]["condition"][0]["value"], "possible_fault")

        mixed = market.assess(
            {"title": "Устройство", "description": "Без повреждений, но не работает"},
            plan,
        )
        self.assertEqual(mixed["decision"], "check")
        self.assertEqual(
            mixed["evidence"]["condition"][0]["quote"],
            "без повреждений, но не работает",
        )

        working_plan = {
            "goal": "Устройство",
            "rules": {"unit_default": "piece", "require_working": True},
        }
        for description in ("Без дефектов и повреждений", "Без дефектов и поломок"):
            with self.subTest(description=description):
                result = market.assess(
                    {"title": "Устройство", "description": description}, working_plan
                )
                self.assertEqual(result["decision"], "match")
                self.assertEqual(result["facts"]["condition"], "working")

    def test_fault_quote_removes_html_and_partial_words(self):
        for description in (
            "длинноесловобезпробелов" * 7
            + " <br />\nне работает "
            + "хвостовоесловобезпробелов" * 7,
            "x" * 100 + "<br />" + " " * 68 + "не работает",
            "не работает" + " " * 36 + "<br />после",
        ):
            with self.subTest(description=description):
                result = market.assess(
                    {"title": "Устройство", "description": description},
                    {"goal": "Устройство"},
                )
                self.assertEqual(result["decision"], "check")
                self.assertEqual(
                    result["evidence"]["condition"][0]["quote"], "не работает"
                )

    def test_sale_units_and_amounts(self):
        plan = {"goal": "Ноутбук", "rules": {"unit_default": "piece"}}
        for description, expected in [
            (
                "Покупал за 450 000 тг, торг 10 тыс, доставка 2000 тг, пробег 40к кадров",
                "match",
            ),
            (
                "В магазине 600 тыс, чехол за 15 000 тг в подарок, пробег 15 тыс",
                "match",
            ),
            ("Есть Kaspi рассрочка 29 166 тг в месяц", "match"),
            ("Айына 29 000 тг бөліп төлеу", "match"),
            ("Цена 281 тыс", "match"),
            ("29 тыс тг. в месяц", "match"),
            ("Покупал за 450 000 тг, отдам за 230 тыс, торг", "check"),
            (
                "За всё время был в чехле. Покупал за 1 200 000 тг, заряжается за 1 час.",
                "match",
            ),
        ]:
            with self.subTest(description=description):
                item = dict(
                    title="Ноутбук",
                    description=description,
                    price=280000,
                    currency="KZT",
                )
                result = market.assess(item, plan)
                self.assertEqual(result["decision"], expected, result)
                self.assertEqual(result["facts"]["price_unit"], "piece")
        for phrase, unit in [
            ("За всё время, за 1 год, за 1.5 месяца, за 1 млн", "unknown"),
            ("За 1 штуку", "piece"),
            ("За всё", "kit"),
            ("За комплект и за 1 шт", None),
        ]:
            facts, _, conflict = extract(listing_sources({"description": phrase}))
            self.assertEqual((facts["price_unit"], conflict), (unit, unit is None))
        self.assertEqual(
            list(
                market.price_mentions(
                    {"description": "Покупал за 450 000 тг, пробег 15 тыс, 40к кадров"}
                )
            ),
            [dict(source="description", quote="450 000 тг")],
        )

    def test_arranged_price_order(self):
        for group in ("check", "unpriced"):
            card = dict(
                group=group,
                facts={},
                variants={},
                comparison={},
                unit="piece",
                currency="KZT",
                first_seen=1,
                id=1,
            )
            self.assertLess(
                market.result_order(dict(card, price=80000, price_type="arranged"), {}),
                market.result_order(dict(card, price=250000, price_type="price"), {}),
            )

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

    def test_stale_review_is_first_in_check_even_after_cosmetic_edit(self):
        item = lot(2)
        self.search([lot(1, 100, RAM), item])
        api.review(1, 2, 1, 1, **api.offer(1, 2)["offer"]["analysis"])
        item["description"] += " "
        self.feed({"ram": {"0": {"data": [lot(1, 100, RAM), item]}}})
        api.sync(1)
        cards = api.results(1, "check")["items"]
        self.assertEqual([card["id"] for card in cards], [2, 1])
        self.assertEqual(cards[0]["review_state"], "stale")
        self.assertIn("устарел", cards[0]["reason"])
        self.assertIsNone(cards[0]["comparison"]["median"])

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

    def test_uncertain_model_and_description_mismatch(self):
        for item in [
            dict(title="Sony A7 4 (ILCE-7M4)"),
            dict(title="Sony ILCE-7M4"),
            dict(title="Камера", description="X123"),
        ]:
            self.assertEqual(
                market.assess(item, {"goal": "Sony A7 IV"})["decision"], "check"
            )
        plan = {
            "goal": "X10",
            "rules": {
                "extract": [{"key": "code", "pattern": r"\bX\d+\b"}],
                "compare_keys": ["code"],
            },
        }
        for item in (
            dict(title="X20"),
            dict(title="Device", params={"code": "X20"}),
            dict(title="Device", description="X20"),
        ):
            self.assertEqual(market.assess(item, plan)["decision"], "check")
        req_plan = {
            "goal": "X10",
            "rules": {
                "extract": [{"key": "code", "pattern": r"\bX\d+\b", "required": True}],
                "compare_keys": ["code"],
            },
        }
        for item, expected in [
            (dict(title="X20"), "exclude"),
            (dict(title="Device", params={"code": "X20"}), "exclude"),
            (dict(title="Device", description="X20"), "check"),
        ]:
            self.assertEqual(market.assess(item, req_plan)["decision"], expected)

    def test_exchange_with_sale_clues(self):
        for text in ("Продам за 250 000 тг или обмен", "250 тыс", "Продам или обменяю"):
            item = dict(
                title="Товар",
                price_type="exchange",
                description=text,
                currency="KZT",
                price=250000,
            )
            self.assertEqual(
                market.assess(item, {"goal": "Товар"})["decision"], "check"
            )
            self.assertIsNone(market.market_price(item))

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
            "check",
        )
        title_faulty = {
            **caveat,
            "id": 5,
            "title": "Device X на запчасти",
            "description": "Состояние хорошее",
        }
        self.assertEqual(
            assess(title_faulty, {"goal": "Device X", "mode": "personal"})["decision"],
            "exclude",
        )

    def test_description_fault_triage_and_precedence(self):
        from taberna.market import assess

        whatsapp_desc = "звонить на WhatsApp так как сотовый связь у меня не работает"
        res = assess(
            {"title": "Ноутбук", "description": whatsapp_desc},
            {"goal": "Ноутбук", "rules": {"unit_default": "piece"}},
        )
        self.assertEqual(res["decision"], "check")
        self.assertEqual(res["facts"]["condition"], "faulty")
        cond_quotes = [
            e["quote"]
            for e in res["evidence"]["condition"]
            if e["value"] == "faulty" and e["source"] == "description"
        ]
        self.assertTrue(
            any("сотовый связь" in q and "не работает" in q for q in cond_quotes)
        )

        for title, desc in [
            ("Велосипед", "Велосипед как новый. Сломана спица но это не страшно"),
            (
                "Велосипед",
                "Не работает задний переключатель скоростей, но есть новый в комплекте",
            ),
            (
                "Велосипед",
                "Требуется ремонт или замена заднего переключателя (погнута лапка)",
            ),
        ]:
            with self.subTest(desc=desc):
                out = assess({"title": title, "description": desc}, {"goal": title})
                self.assertEqual(out["decision"], "check")
                self.assertEqual(out["facts"]["condition"], "faulty")

        # Title and params faulty stay excluded
        for offer_data in [
            {"title": "Монитор Samsung на запчасти", "description": "Без подставки"},
            {"title": "Монитор не работает", "description": "Продам срочно"},
            {
                "title": "Монитор Samsung",
                "description": "Состояние обычное",
                "params": [
                    {"key": "state", "name": "Состояние", "value": "Не работает"}
                ],
            },
        ]:
            with self.subTest(offer=offer_data):
                out = assess(offer_data, {"goal": "Монитор"})
                self.assertEqual(out["decision"], "exclude")
                self.assertEqual(out["reason"], "Продавец указывает неисправность")

        # Explicit rules.exclude_title / rules.exclude_text take precedence over description-faulty
        ruled_title = assess(
            {"title": "Велосипед аренда", "description": "Не работает тормоз"},
            {"goal": "Велосипед", "rules": {"exclude_title": [r"\bаренда\b"]}},
        )
        self.assertEqual(ruled_title["decision"], "exclude")
        self.assertNotEqual(ruled_title["reason"], "В описании упомянута неисправность")

        ruled_text = assess(
            {
                "title": "Велосипед",
                "description": "Не работает тормоз, только на разбор",
            },
            {"goal": "Велосипед", "rules": {"exclude_text": [r"только на разбор"]}},
        )
        self.assertEqual(ruled_text["decision"], "exclude")
        self.assertIn("разбор", ruled_text["reason"].lower())

        # In resale mode, description-faulty check lots support offer(scenario=...)
        import os
        import tempfile

        from taberna import api
        from taberna.schemas import Config, ResaleScenario

        old_home = os.environ.get("TABERNA_HOME")
        old_fix = os.environ.get("TABERNA_FIXTURE")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["TABERNA_HOME"] = tmp
            item = lot(
                77,
                50000,
                "Требуется ремонт или замена заднего переключателя (погнута лапка)",
            )
            item["title"] = "Велосипед Trek"
            import json
            from pathlib import Path

            fx = Path(tmp) / "fx.json"
            fx.write_text(json.dumps({"*": {"0": {"data": [item]}}}))
            os.environ["TABERNA_FIXTURE"] = str(fx)
            try:
                pid = api.plan(
                    Config(goal="Велосипед", mode="resale", queries=["велосипед"])
                )["id"]
                api.sync(pid)
                detail = api.offer(
                    pid,
                    77,
                    scenario=ResaleScenario(
                        resale_price=90000,
                        resale_basis="рыночная цена после ремонта",
                        costs=15000,
                    ),
                )
                self.assertEqual(detail["offer"]["analysis"]["decision"], "check")
                self.assertEqual(detail["comparison"]["profit"], 25000)
            finally:
                if old_home is None:
                    os.environ.pop("TABERNA_HOME", None)
                else:
                    os.environ["TABERNA_HOME"] = old_home
                if old_fix is None:
                    os.environ.pop("TABERNA_FIXTURE", None)
                else:
                    os.environ["TABERNA_FIXTURE"] = old_fix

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


class UxSimulationRegressionTest(Case):
    def test_params_name_only_for_positive_boolean_values(self):
        item = {
            "title": "Widget X100",
            "description": "Bare unit",
            "params": [
                {
                    "key": "sub",
                    "name": "Типы комплектующих",
                    "value": {"key": "parts", "label": "Процессоры"},
                },
                {
                    "key": "inst",
                    "name": "В рассрочку",
                    "value": {"key": ["da"], "label": "Да"},
                },
                {
                    "key": "flag_no",
                    "name": "Гарантия",
                    "value": {"key": "no", "label": "Нет"},
                },
            ],
        }
        sources = dict(listing_sources(item))
        self.assertNotIn("комплектующих", sources["params.sub"])
        self.assertIn("процессоры", sources["params.sub"])
        self.assertIn("в рассрочку", sources["params.inst"])
        self.assertNotIn("гарантия", sources["params.flag_no"])

    def test_extract_rule_scope_modes(self):
        sources = [
            ("title", "widget m100"),
            ("description", "analog of m200, trade for m300"),
            ("params.type", "alpha"),
        ]
        # title_first skips description when title matches
        facts, _, conflict = extract(
            sources,
            {
                "extract": [
                    {
                        "key": "model",
                        "pattern": r"\b(m\d{3})\b",
                        "scope": "title_first",
                    },
                    {"key": "ptype", "pattern": r"\b(alpha)\b", "scope": "params"},
                    {
                        "key": "tp",
                        "pattern": r"\b(m100|alpha)\b",
                        "value": True,
                        "scope": "title_params",
                    },
                ],
                "compare_keys": ["model"],
            },
        )
        self.assertFalse(conflict)
        self.assertEqual(facts["model"], "M100")
        self.assertEqual(facts["ptype"], "ALPHA")

        # title_first falls back to description when title has no match
        facts_fb, _, conflict_fb = extract(
            [("title", "generic item"), ("description", "model m200")],
            {
                "extract": [
                    {
                        "key": "model",
                        "pattern": r"\b(m\d{3})\b",
                        "scope": "title_first",
                    }
                ],
                "compare_keys": ["model"],
            },
        )
        self.assertFalse(conflict_fb)
        self.assertEqual(facts_fb["model"], "M200")

        # scope="title" ignores description completely
        facts_t, _, _ = extract(
            [("title", "generic item"), ("description", "model m200")],
            {
                "extract": [
                    {"key": "model", "pattern": r"\b(m\d{3})\b", "scope": "title"}
                ],
                "compare_keys": ["model"],
            },
        )
        self.assertNotIn("model", facts_t)

    def test_scopes_interleaves_almaty_and_kz_when_other_cities(self):
        cfg = api.Config(
            goal="Widget",
            queries=["q1", "q2"],
            ranked=[{"query": "r1"}],
            categories=[458],
            other_cities=True,
        ).model_dump()
        got = list(OLX_KZ.scopes(cfg))
        cities = [s.get("city_id") for s in got]
        self.assertEqual(cities, [1, None, 1, None, 1, None, 1, None])

    def test_pricing_isolates_category_and_merges_condition_when_not_required(self):
        plan = {
            "mode": "personal",
            "rules": {
                "compare_keys": ["code"],
                "extract": [
                    {"key": "code", "pattern": r"\b(w100)\b", "scope": "title"}
                ],
                "unit_default": "piece",
                "require_working": False,
                "compare_same_category": True,
            },
        }
        target = {
            "id": 1,
            "title": "W100 item",
            "description": "works well",
            "price": 100000,
            "currency": "KZT",
            "city_id": 1,
            "city": "Almaty",
            "seller_id": 10,
            "category": {"id": 458},
            "status": "active",
        }
        same_cat_unknown = {
            **target,
            "id": 2,
            "description": "clean box",
            "price": 120000,
            "seller_id": 11,
        }
        other_cat_huge = {
            **target,
            "id": 3,
            "price": 1_000_000,
            "seller_id": 12,
            "category": {"id": 78},
        }
        same_cat_high = {
            **target,
            "id": 4,
            "description": "clean box",
            "price": 300000,
            "seller_id": 13,
        }
        res = market.quote(
            target, [same_cat_unknown, other_cat_huge, same_cat_high], plan
        )
        self.assertEqual([e["id"] for e in res["examples"]], [2, 4])
        self.assertIn("category_id", res["criteria"])
        self.assertIn("Большой разброс цен аналогов", res["warnings"])
        self.assertIn(
            "Состояние не подтверждено, сопоставимость ограничена", res["warnings"]
        )

    def test_rules_categories_params_and_flag_text(self):
        with self.assertRaises(ValidationError):
            api.Rules(require_params={"sub": ["(a+)+"]})

        rules = {
            "unit_default": "piece",
            "exclude_categories": [999],
            "require_categories": [458],
            "exclude_params": {"kind": [r"\bspare\b"]},
            "require_params": {"sub": [r"\bcore\b"]},
            "flag_text": [r"\bserviced\b"],
        }
        plan = {"goal": "Widget", "mode": "personal", "rules": rules}

        def _base(**kw):
            d = {
                "title": "Widget",
                "description": "Great item",
                "category": {"id": 458},
                "params": [{"key": "sub", "value": "core"}],
                "city_id": 1,
                "city": "Almaty",
            }
            d.update(kw)
            return d

        self.assertEqual(
            market.assess(_base(category={"id": 999}), plan)["decision"], "exclude"
        )
        self.assertEqual(
            market.assess(_base(category={"id": 78}), plan)["decision"], "check"
        )
        self.assertEqual(
            market.assess(
                _base(
                    params=[
                        {"key": "sub", "value": "core"},
                        {"key": "kind", "value": "spare"},
                    ]
                ),
                plan,
            )["decision"],
            "exclude",
        )
        self.assertEqual(
            market.assess(_base(params=[{"key": "sub", "value": "other"}]), plan)[
                "decision"
            ],
            "check",
        )
        flagged = market.assess(_base(description="recently serviced"), plan)
        self.assertEqual(flagged["decision"], "check")
        self.assertIn("Отмечено правилом проверки", flagged["reason"])
        self.assertEqual(market.assess(_base(), plan)["decision"], "match")

    def test_unverified_scenario_and_output_symmetry(self):
        plan = api.plan(
            api.Config(
                goal="Widget",
                queries=["w"],
                mode="resale",
                rules={
                    "unit_default": "piece",
                    "flag_text": [r"\bbulk\b"],
                },
            )
        )
        raw_lot = lot(50, price=100000, desc="Available in bulk")
        raw_lot.update(title="Widget X", category={"id": 458})
        self.feed({"w": {"0": {"data": [raw_lot]}}})
        api.sync(plan["id"])
        res = api.results(plan["id"])
        self.assertEqual(res["items"][0]["decision"], "check")

        default_detail = api.offer(plan["id"], 50)
        self.assertEqual(default_detail["offer"]["category_id"], 458)
        self.assertIsNone(default_detail["comparison"]["break_even_resale"])

        scen_detail = api.offer(
            plan["id"],
            50,
            scenario=api.ResaleScenario(
                resale_price=140000,
                resale_basis="Manual estimate",
                costs=5000,
                shipping=0,
            ),
        )
        self.assertEqual(scen_detail["comparison"]["break_even_resale"], 105000)
        self.assertEqual(scen_detail["comparison"]["profit"], 35000)
        self.assertTrue(
            any(
                "неподтверждённого лота" in w
                for w in scen_detail["comparison"]["warnings"]
            )
        )

    def test_requires_repair_reflexive_and_negation(self):
        plan = {"goal": "Кофеварка", "rules": {"unit_default": "piece"}}
        faulty = market.assess(
            {"title": "Кофеварка Kitfort KT-781 требуется ремонт", "description": ""},
            plan,
        )
        self.assertEqual(faulty["decision"], "exclude")
        self.assertEqual(faulty["facts"].get("condition"), "faulty")

        ok = market.assess(
            {
                "title": "Кофеварка Kitfort KT-781",
                "description": "Отличное состояние, не требуется ремонт",
            },
            plan,
        )
        self.assertNotEqual(ok["decision"], "exclude")
        self.assertNotEqual(ok["facts"].get("condition"), "faulty")

        mixed = market.assess(
            {
                "title": "Двигатель",
                "description": "Двигатель работает, требуется ремонт",
            },
            plan,
        )
        self.assertEqual(mixed["decision"], "check")
        self.assertTrue(mixed["conflict"])
        self.assertIn("condition", mixed["reason"])
        self.assertIn("working", mixed["reason"])
        self.assertIn("faulty", mixed["reason"])

    def test_conflict_reason_and_relevant_keys(self):
        plan = {
            "goal": "Камера",
            "rules": {
                "unit_default": "piece",
                "compare_keys": ["size"],
                "extract": [
                    {
                        "key": "size",
                        "pattern": r"\b(28mm|50mm)\b",
                        "group": 1,
                    }
                ],
            },
        }
        # Two models conflict (irrelevant under rules) + two sizes conflict (relevant).
        res = market.assess(
            {
                "title": "Камера A7III или FX30",
                "description": "Объектив 28mm и 50mm",
            },
            plan,
        )
        self.assertEqual(res["decision"], "check")
        self.assertTrue(res["conflict"])
        self.assertIn("size", res["reason"])
        self.assertIn("28MM", res["reason"])
        self.assertIn("50MM", res["reason"])
        self.assertNotIn("model", res["reason"])
        self.assertNotIn("model", res["question"])
        self.assertIn("size", res["question"])

        # Irrelevant-only conflict should not trigger conflict at all under rules.
        only_irrelevant = market.assess(
            {
                "title": "Камера A7III или FX30",
                "description": "Объектив 28mm",
            },
            plan,
        )
        self.assertFalse(only_irrelevant["conflict"])
        self.assertNotEqual(only_irrelevant["decision"], "check")

    def test_context_price_mentions_and_negative_guards(self):
        from taberna.market.evidence import _amount, price_mentions

        cases = [
            ("отдам за 45000", ["45000"], [45000]),
            ("цена 120 000", ["120 000"], [120000]),
            ("продам за 35000", ["35000"], [35000]),
            ("бағасы 50 000", ["50 000"], [50000]),
            ("цена 60 000 ₸", ["60 000 ₸"], [60000]),
        ]
        for text, expected_quotes, expected_amounts in cases:
            with self.subTest(text=text):
                got = [m["quote"] for m in price_mentions({"description": text})]
                self.assertEqual(got, expected_quotes)
                self.assertEqual([_amount(q) for q in got], expected_amounts)

        for noise in (
            "цена 500$",
            "цена 1500$",
            "отдам за 300 usd",
            "цена 15000 руб",
            "цена 100 000 р.",
            "цена 100 000 р",
            "цена 100 000 у.е.",
            "цена 10/10",
            "цена 5",
            "стоимость доставки 2000",
            "отдам за 1 шт 45000",
        ):
            with self.subTest(noise=noise):
                self.assertEqual(list(price_mentions({"description": noise})), [])

        for bg in ("новый стоит цена 90000", "цена 45000 в месяц"):
            with self.subTest(bg=bg):
                self.assertEqual(
                    list(price_mentions({"description": bg}, sale_only=True)), []
                )

    def test_multi_value_goals_extract_rules_and_queue_ranking(self):
        from taberna.market import assess, quote, requested_facts, result_order
        from taberna.market.queue import order_pending

        # 1. Multi-value goal with two constant ExtractRules (scope="title_first").
        plan_const = {
            "goal": "Model Alpha or Beta",
            "mode": "personal",
            "other_cities": True,
            "rules": {
                "compare_keys": ["model"],
                "extract": [
                    {
                        "key": "model",
                        "pattern": r"\balpha\b",
                        "value": "alpha",
                        "scope": "title_first",
                    },
                    {
                        "key": "model",
                        "pattern": r"\bbeta\b",
                        "value": "beta",
                        "scope": "title_first",
                    },
                    {
                        "key": "model",
                        "pattern": r"\bgamma\b",
                        "value": "gamma",
                        "scope": "title_first",
                    },
                ],
            },
        }
        target_const = requested_facts(plan_const)
        self.assertEqual(target_const["model"], ("alpha", "beta"))
        self.assertEqual(
            assess({"title": "Model Alpha", "description": "good"}, plan_const)[
                "decision"
            ],
            "match",
        )
        self.assertEqual(
            assess({"title": "Model Beta", "description": "good"}, plan_const)[
                "decision"
            ],
            "match",
        )
        self.assertEqual(
            assess({"title": "Model Gamma", "description": "good"}, plan_const)[
                "decision"
            ],
            "check",
        )
        plan_const_req = {
            **plan_const,
            "rules": {
                **plan_const["rules"],
                "extract": [
                    {**r, "required": True} for r in plan_const["rules"]["extract"]
                ],
            },
        }
        self.assertEqual(
            assess({"title": "Model Gamma", "description": "good"}, plan_const_req)[
                "decision"
            ],
            "exclude",
        )

        # 2. Elliptical goal with phrase patterns and queries + scope="title".
        plan_elliptic = {
            "goal": "Brand Alpha or Beta",
            "queries": ["brand alpha", "brand beta"],
            "mode": "personal",
            "other_cities": True,
            "rules": {
                "compare_keys": ["model"],
                "extract": [
                    {
                        "key": "model",
                        "pattern": r"\bbrand\s+alpha\b",
                        "value": "alpha",
                        "scope": "title",
                    },
                    {
                        "key": "model",
                        "pattern": r"\bbrand\s+beta\b",
                        "value": "beta",
                        "scope": "title",
                    },
                    {
                        "key": "model",
                        "pattern": r"\bbrand\s+gamma\b",
                        "value": "gamma",
                        "scope": "title",
                    },
                ],
            },
        }
        self.assertEqual(requested_facts(plan_elliptic)["model"], ("alpha", "beta"))
        self.assertEqual(
            assess({"title": "Brand Alpha", "description": ""}, plan_elliptic)[
                "decision"
            ],
            "match",
        )
        self.assertEqual(
            assess({"title": "Brand Beta", "description": ""}, plan_elliptic)[
                "decision"
            ],
            "match",
        )
        self.assertEqual(
            assess({"title": "Brand Gamma", "description": ""}, plan_elliptic)[
                "decision"
            ],
            "check",
        )

        # 3. Multi-value capture group and compare_keys isolation.
        plan_cap = {
            "goal": "Device Gen1 / Gen2",
            "mode": "personal",
            "other_cities": True,
            "rules": {
                "compare_keys": ["model"],
                "unit_default": "piece",
                "extract": [
                    {
                        "key": "model",
                        "pattern": r"\b(gen1|gen2|gen3)\b",
                        "scope": "title_first",
                    }
                ],
            },
        }
        self.assertEqual(requested_facts(plan_cap)["model"], ("GEN1", "GEN2"))
        alpha_items = [
            {
                "id": i,
                "seller_id": i,
                "city": "Алматы",
                "city_id": 1,
                "price": 10000 + i * 1000,
                "currency": "KZT",
                "title": "Device Gen1",
                "description": "",
                "analysis": assess({"title": "Device Gen1"}, plan_cap),
                "review_state": "unreviewed",
                "pending_detail": False,
            }
            for i in (1, 2, 3)
        ]
        beta_item = {
            "id": 4,
            "seller_id": 4,
            "city": "Алматы",
            "city_id": 1,
            "price": 50000,
            "currency": "KZT",
            "title": "Device Gen2",
            "description": "",
            "analysis": assess({"title": "Device Gen2"}, plan_cap),
            "review_state": "unreviewed",
            "pending_detail": False,
        }
        self.assertEqual(beta_item["analysis"]["decision"], "match")
        self.assertEqual(
            assess({"title": "Device Gen3"}, plan_cap)["decision"], "check"
        )
        # Beta must NOT be compared against Gen1 peers.
        cmp_beta = quote(beta_item, alpha_items, plan_cap)
        self.assertEqual(cmp_beta["count"], 0)
        # Alpha matches against its own peers (excluding itself: 2 peers -> count 0 with min 3, or add 4th).
        fourth = {**alpha_items[0], "id": 5, "seller_id": 5, "price": 14000}
        cmp_alpha = quote(alpha_items[0], [*alpha_items, fourth, beta_item], plan_cap)
        self.assertEqual(cmp_alpha["count"], 3)

        # 4. result_order and order_pending rank multi-value target matches ahead.
        target = {"model": ("GEN1", "GEN2")}
        card_hit = {
            "id": 10,
            "title": "Device Gen2",
            "city": "Алматы",
            "price": 20000,
            "currency": "KZT",
            "price_type": "price",
            "unit": "piece",
            "group": "check",
            "decision": "check",
            "facts": {"model": "GEN2"},
            "variants": {},
            "comparison": {"discount_pct": None, "warnings": []},
            "review_state": "unreviewed",
            "pending_detail": False,
            "first_seen": 100.0,
        }
        card_miss = {
            **card_hit,
            "id": 11,
            "title": "Device Other",
            "facts": {"model": "GEN9"},
        }
        self.assertLess(result_order(card_hit, target), result_order(card_miss, target))
        rows = [
            {
                "id": 10,
                "seller_id": 10,
                "title": "Device Gen2",
                "description": "",
                "city": "Алматы",
                "city_id": 1,
                "price": 20000,
                "currency": "KZT",
                "review_state": "unreviewed",
                "hidden": False,
                "pending_detail": False,
                "analysis": {"decision": "check"},
            },
            {
                "id": 11,
                "seller_id": 11,
                "title": "Device Other",
                "description": "",
                "city": "Алматы",
                "city_id": 1,
                "price": 20000,
                "currency": "KZT",
                "review_state": "unreviewed",
                "hidden": False,
                "pending_detail": False,
                "analysis": {"decision": "check"},
            },
        ]
        ordered = order_pending([card_miss, card_hit], rows, plan_cap, target)
        self.assertEqual(ordered[0]["id"], 10)

    def test_defect_phrases_route_match_to_check_when_working_not_required(self):
        from taberna.market import assess

        plan = {
            "goal": "Widget X1",
            "mode": "personal",
            "other_cities": True,
            "rules": {"require_working": False},
        }
        for bad in ("есть дефект экрана", "из минусов потертости", "есть нюанс"):
            with self.subTest(bad=bad):
                res = assess({"title": "Widget X1", "description": bad}, plan)
                self.assertEqual(res["decision"], "check")
        clean = assess({"title": "Widget X1", "description": "без дефектов"}, plan)
        self.assertEqual(clean["decision"], "match")

    def test_other_price_checked_without_unit_default(self):
        from taberna.market import assess

        plan = {"goal": "Widget X1", "mode": "personal", "other_cities": True}
        res = assess(
            {
                "title": "Widget X1",
                "price": 33000,
                "currency": "KZT",
                "description": "Цена 40 тыс., торга нет",
            },
            plan,
        )
        self.assertEqual(res["decision"], "check")
        self.assertEqual(res["unit"], "unknown")
        self.assertIn("другая сумма", res["reason"])
