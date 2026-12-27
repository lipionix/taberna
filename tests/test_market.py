import time
import unittest

from pydantic import ValidationError

from taberna import api
from taberna.market import assess, market_price, quote

from .sample import RAM_RULES


def offer(offer_id, price=15000, **values):
    return {
        "id": offer_id,
        "title": "Продам",
        "description": "Жедел жад, DDR4 DIMM non-ECC, 2×16 ГБ, обе рабочие, за комплект",
        "city": "Алматы",
        "currency": "KZT",
        "price": price,
        "price_type": "fixed",
        "url": f"https://example.test/{offer_id}",
        "last_seen": int(time.time()),
        **values,
    }


RAM = {
    "goal": "Оперативная память",
    "mode": "resale",
    "rules": RAM_RULES.model_dump(),
}


class UniversalAssessmentTests(unittest.TestCase):
    def test_comparison_rejection_reasons(self):
        analysis = dict(decision="match", unit="piece", facts={})
        target = offer(1, analysis=analysis)
        for changes, reason in [
            (dict(pending_detail=True), "pending_detail"),
            (dict(review_state="stale"), "stale review"),
            (dict(duplicate_of=12), "duplicate_of=12"),
            (dict(status="expired"), "недоступно"),
            (dict(last_seen=0), "90 дней"),
            (dict(analysis=analysis | dict(decision="check")), "decision=match"),
            (dict(analysis=analysis | dict(unit="unknown")), "единицу"),
            (dict(analysis=analysis | dict(conflict=True)), "противоречат"),
            ({}, "по умолчанию): model"),
        ]:
            with self.subTest(reason=reason):
                self.assertIn(reason, quote(target | changes, [], {})["reason"])
        analysis["facts"] = {"ddr": "DDR4"}
        self.assertTrue(quote(target, [], RAM)["reason"].endswith("modules, module_gb"))

    def test_universal_intent_and_condition(self):
        plan = {"goal": "Велосипед Trek Marlin 7"}
        for title, body, expected in [
            ("Куплю велосипед Trek Marlin 7", "Для себя", "exclude"),
            ("Велосипед Trek Marlin 7", "Аренда на сутки", "match"),
            ("Аренда велосипеда Trek Marlin 7", "Посуточно", "exclude"),
            ("Прокат велосипеда Trek Marlin 7", "Напрокат", "exclude"),
            ("Велосипед Trek Marlin 7", "Неисправен, сломана рама", "check"),
            ("Велосипед Trek Marlin 7, сломана рама", "", "exclude"),
            ("Велосипед Trek Marlin 7", "Рабочий, отличное состояние", "match"),
            ("Велосипед Trek Marlin 7", "Не проверял, вроде рабочий", "match"),
            ("Велосипед Trek Marlin 5", "Рабочий", "check"),
            ("Велосипед Trek Marlin 7", "Если нужна доставка, пишите", "match"),
            ("", "", "check"),
        ]:
            with self.subTest(title=title, body=body):
                r = assess(offer(1, title=title, description=body), plan)
                self.assertEqual(r["decision"], expected, r)

    def test_arbitrary_category_without_rules(self):
        plan = {"goal": "Найти кофемолку Bosch T14"}
        self.assertEqual(
            assess({"title": "Кофемолка Bosch T14"}, plan)["decision"], "match"
        )
        self.assertEqual(
            assess({"title": "Кофемолка Bosch T15"}, plan)["decision"], "exclude"
        )
        self.assertEqual(
            assess({"title": "Кофемолко Bosch T14"}, plan)["decision"], "match"
        )
        self.assertEqual(
            assess({"title": "Куплю кофемолку"}, plan)["decision"], "exclude"
        )

    def test_generic_generation_normalization_and_prefix_suppression(self):
        for goal, title, expected_model in [
            ("Камера Sony A7 IV", "Гибридная камера Sony A7 M4", "A7 IV"),
            ("Камера Sony A7 IV", "Камера Sony А7 Марк 4", "A7 IV"),
            ("Камера Canon R6 II", "Камера Canon R6 Mark 2", "R6 II"),
            ("Экшн-камера X5 III", "X5 Mark 3, также есть просто X5", "X5 III"),
        ]:
            with self.subTest(title=title):
                r = assess(offer(1, title=title, description=""), {"goal": goal})
                self.assertEqual(r["facts"].get("model"), expected_model, r)
                self.assertFalse(r["conflict"], r)

    def test_unit_tokens_not_treated_as_models(self):
        r = assess(
            offer(
                1,
                title="Устройство 32GB 500GB 3200MHz 650W 4K 60p f2",
                description="12V 5000mAh 60fps 50mm",
            ),
            {"goal": "Устройство"},
        )
        self.assertNotIn("model", r["facts"])

    def test_ambiguous_condition_stays_unknown(self):
        for fragment in [
            "для рабочих станций",
            "наработала 176 часов, вообще не работала",
            "рабочая частота 3200",
        ]:
            result = assess({"title": "Товар", "description": fragment}, RAM)
            self.assertEqual(result["facts"]["condition"], "unknown")
            self.assertEqual(result["decision"], "check")


class DeclarativeRulesTests(unittest.TestCase):
    def test_rules_validation_rejects_bad_regex(self):
        with self.assertRaises(ValidationError):
            api.Rules(exclude_title=["[unclosed"])
        with self.assertRaises(ValidationError):
            api.Rules(extract=[api.ExtractRule(key="x", pattern="[unclosed")])

    def test_exclude_require_and_extract_rules(self):
        rules = api.Rules(
            exclude_title=[r"\bчехол\b"],
            exclude_text=[r"\bпод\s+заказ\b"],
            require_text=[r"\bоригинал\b"],
            require_working=True,
            require_unit="kit",
            extract=[
                api.ExtractRule(
                    key="size", pattern=r"\bразмер\s+([smlx]{1,3})\b", required=True
                ),
            ],
            compare_keys=["size"],
        ).model_dump()
        cfg = {"goal": "Товар", "rules": rules}
        self.assertEqual(
            assess({"title": "Чехол оригинал"}, cfg)["decision"], "exclude"
        )
        self.assertEqual(
            assess({"title": "Товар оригинал", "description": "под заказ"}, cfg)[
                "decision"
            ],
            "exclude",
        )
        self.assertEqual(
            assess({"title": "Товар размер L рабочий за комплект"}, cfg)["decision"],
            "check",
        )
        self.assertEqual(
            assess({"title": "Товар оригинал рабочий за комплект"}, cfg)["decision"],
            "check",
        )
        ok = assess({"title": "Товар оригинал размер L рабочий за комплект"}, cfg)
        self.assertEqual(ok["decision"], "match")
        self.assertEqual(ok["facts"]["size"], "L")
        self.assertEqual(ok["unit"], "kit")

    def test_conflicting_parameter_from_olx_params(self):
        result = assess(
            {
                "title": "Память",
                "description": "ддр4 16гб",
                "params": [
                    {"key": "ddr", "value": {"key": "ddr5", "label": "DDR5"}},
                ],
            },
            RAM,
        )
        self.assertEqual(result["decision"], "check")
        self.assertTrue(result["conflict"])
        self.assertIsNone(result["facts"]["ddr"])
        self.assertEqual(
            {e["value"] for e in result["evidence"]["ddr"]}, {"DDR4", "DDR5"}
        )
        self.assertTrue(result["question"])

    def test_resale_requires_almaty(self):
        self.assertEqual(assess(offer(1, city="Астана"), RAM)["decision"], "exclude")


class QuoteTests(unittest.TestCase):
    def test_pilot_and_invalid_comparables(self):
        target = offer(1)
        pool = [
            offer(2, 18000),
            offer(3, 20000),
            offer(4, 22000),
            offer(1, 999),
            offer(5, 1, duplicate_of=2),
            offer(
                6,
                10,
                description="Жедел жад DDR5 2x16, рабочая, за комплект",
                params=[{"key": "ddr", "value": "DDR4"}],
            ),
            offer(7, 5, currency=None),
            offer(8, 10, price_type="exchange"),
            offer(9, 10, description="DDR4 DIMM non-ECC 2x16 рабочая за планку"),
            offer(10, 10, city="Астана"),
            offer(11, 10, last_seen=1),
        ]
        result = quote(target, pool, RAM)
        self.assertEqual(result["count"], 3, result)
        self.assertEqual(result["median"], 20000)
        self.assertEqual(result["range"], [18000, 22000])
        self.assertEqual(result["discount_pct"], 25)
        self.assertIsNone(result["profit"])
        self.assertEqual([x["id"] for x in result["examples"]], [2, 3, 4])

    def test_small_sample_unknown_currency_and_units(self):
        result = quote(offer(1), [offer(2, 18000), offer(3, 20000)], RAM)
        self.assertEqual(result["count"], 2)
        self.assertIsNone(result["discount_pct"])
        self.assertIsNone(quote(offer(1, currency=None), [offer(2)], RAM)["median"])
        self.assertIsNone(
            quote(offer(1, description="DDR4 2x16 рабочая"), [offer(2)], RAM)["median"]
        )
        self.assertIsNone(quote(offer(1, price=0), [offer(2)], RAM)["discount_pct"])

    def test_two_prices_in_one_listing(self):
        pair = offer(1, description="DDR4 2x16 рабочие, за комплект")
        self.assertEqual(quote(pair, [], RAM)["break_even_resale"], 15000)
        pair["description"] = (
            "DDR4 2х16 рабочие. Цена 1 планки 32000 тенге. За комплект 60000 тенге."
        )
        self.assertEqual(assess(pair, RAM)["decision"], "check")
        self.assertIsNone(quote(pair, [], RAM)["break_even_resale"])

    def test_monthly_payment_and_full_price(self):
        for price, description, expected in [
            (350000, "Есть Kaspi рассрочка 29 166 тг в месяц", 350000),
            (350000, "Айына 29 000 тг бөліп төлеу", 350000),
            (120000, "Пользовался 2 раза в месяц", 120000),
            (29166, "Аренда 29 166 тг в месяц", None),
            (29000, "Рассрочка 29 тыс тг/мес", None),
            (29000, "Айына 29 000 тг", None),
            (29000, "29000 per month", None),
            (29000, "29 000 тг. в месяц", None),
            (29000, "Цена в месяц", None),
            (29000, "29 000 тг/месяц", None),
            (350000, "Аренда 29 166 тг в месяц", None),
            (350000, "175 000 тг в месяц", None),
        ]:
            with self.subTest(description=description):
                self.assertEqual(
                    market_price(offer(1, price, description=description)), expected
                )
        self.assertIsNone(market_price(offer(1, price_type="installment")))

    def test_partial_prices_and_stale_reviews(self):
        peers = [offer(2), offer(3), offer(4)]
        for title in ("Цена 5000 в месяц", "Айына 5000", "Только обмен"):
            self.assertIsNone(quote(offer(1, title=title), peers, RAM)["median"])
        self.assertIsNone(quote(offer(1, duplicate_of=2), peers, RAM)["median"])
        peers[0]["review_state"] = "stale"
        self.assertEqual(quote(offer(1), peers, RAM)["count"], 2)

    def test_remote_personal_and_resale_scenarios(self):
        pool = [offer(2, 18000), offer(3, 20000), offer(4, 22000)]
        personal = {**RAM, "mode": "personal", "shipping": 2000, "costs": 500}
        result = quote(offer(1, city="Астана"), pool, personal)
        self.assertEqual(result["shipping_limit"], 5000)
        self.assertEqual(result["net_savings"], 2500)
        unknown = quote(offer(1, city="Астана"), pool, {**personal, "shipping": None})
        self.assertIsNone(unknown["net_savings"])
        self.assertTrue(unknown["warnings"])
        self.assertEqual(quote(offer(1, city="Астана"), pool, RAM)["count"], 0)
        resale = {
            **RAM,
            "resale_price": 24000,
            "resale_basis": "Оценка пользователя",
            "costs": 1000,
            "shipping": 500,
            "bargain": 5,
        }
        result = quote(offer(1), pool, resale)
        self.assertEqual(result["break_even_resale"], 16500)
        self.assertEqual(result["break_even_purchase"], 22500)
        partial = quote(offer(1), [], RAM)
        self.assertIsNone(partial["profit"])
        self.assertIsNone(partial["break_even_purchase"])
        self.assertEqual(partial["break_even_resale"], 15000)
        self.assertTrue(partial["warnings"])
        self.assertEqual(result["profit"], 7500)
        self.assertEqual(result["bargain_profit"], 8250)
        self.assertIsNone(
            quote(offer(1), pool, {**resale, "resale_basis": ""})["profit"]
        )

    def test_repeated_ids_and_unreviewed_analysis(self):
        pending = offer(3, 100, analysis={"decision": "pending", "facts": {}})
        result = quote(offer(1), [offer(2, 18000), offer(2, 18000), pending], RAM)
        self.assertEqual(result["count"], 1)

    def test_model_extraction_field_regressions(self):
        plan = {"goal": "Часы Casio"}
        for title, desc, expected, conflict in [
            ("Часы Casio GLX -5600(TM79)", "", "GLX-5600", False),
            ("CASIO G-Shock GA-400GB (A4)", "", "GA-400GB", False),
            ("Casio G-SHOCK Gw5000u Made in Japan", "5000U", "GW5000U", False),
            ("Casio", "MTP-1374D-1A", "MTP-1374D-1A", False),
            ("Часы", "MTP-1239D-2ADF и DB360-1ADF", None, True),
            ("Converse (Japan, 90s)", "#365drop 2000s", None, False),
            ("Новые джинсы Levis", "W30 L32", None, False),
            ("Одежда Levis", "32L W38", None, False),
            ("Камера Sony W30", "", "W30", False),
        ]:
            with self.subTest(title=title, desc=desc):
                r = assess(offer(1, title=title, description=desc), plan)
                self.assertEqual(r["facts"].get("model"), expected, r)
                self.assertEqual(r["conflict"], conflict, r)

    def test_generic_model_prefers_title_only_for_description_noise(self):
        plan = {"goal": "Sony A7 IV"}
        for title, description in [
            ("Sony A7 IV", "В комплекте батарея NP-FZ100, 5G WiFi, перешёл с M1"),
            ("Sony A7 IV 5G 1000VA 5600MT 3000RPM 3D 24H 1000LM 40Wh 5nm 4mW 2kW", ""),
        ]:
            result = assess(dict(title=title, description=description), plan)
            self.assertEqual(result["facts"]["model"], "A7 IV")
            self.assertFalse(result["conflict"])
        for item in [
            dict(title="A7 IV или B8"),
            dict(title="A7 IV", params={"code": "B8"}),
        ]:
            self.assertTrue(assess(item, plan)["conflict"])
        custom = {
            "extract": [{"key": "model", "pattern": r"\b([AB]\d)\b"}],
            "compare_keys": ["model"],
        }
        self.assertTrue(
            assess(dict(title="A7", description="B8"), dict(plan, rules=custom))[
                "conflict"
            ]
        )

    def test_rules_ignore_unrelated_model_conflicts_and_unit_tokens(self):
        rules = {
            "extract": [{"key": "tag", "pattern": r"\bddr4\b", "value": "DDR4"}],
            "compare_keys": ["tag"],
            "unit_default": "piece",
        }
        r = assess(
            offer(1, title="Ноутбук Lenovo ThinkPad T14 Gen3 5G M2 DDR4"),
            {"goal": "DDR4", "rules": rules},
        )
        self.assertEqual(r["decision"], "match")
        self.assertFalse(r["conflict"])
        self.assertNotIn("model", r["facts"])
        phone = assess(
            offer(2, title="iPhone 15 Pro 5G IP68 256GB"),
            {"goal": "iPhone 15 Pro"},
        )
        self.assertNotEqual(phone["facts"].get("model"), "IP68")

    def test_price_mention_ignores_non_price_thousands(self):
        r = assess(
            offer(1, title="Камера Sony A7 IV пробег 15 тыс кадров", price=500000),
            {"goal": "Sony A7 IV", "rules": {"unit_default": "body"}},
        )
        self.assertEqual(r["decision"], "match")
        real_mention = assess(
            offer(2, title="Камера Sony A7 IV чехол 15 тыс тг", price=500000),
            {"goal": "Sony A7 IV", "rules": {"unit_default": "body"}},
        )
        self.assertEqual(real_mention["decision"], "check")

    def test_home_city_offer_and_arranged_sort_order(self):
        from taberna.market import MarketProfile, is_home_city_offer, result_order

        self.assertTrue(is_home_city_offer({"city_id": 1, "city": ""}))
        self.assertFalse(is_home_city_offer({"city_id": 2, "city": "Алматы"}))
        self.assertTrue(is_home_city_offer({"city_id": None, "city": "Алматы"}))
        arranged = {
            "id": 1,
            "group": "unpriced",
            "facts": {},
            "variants": {},
            "comparison": {},
            "unit": "piece",
            "price": 1,
            "currency": "KZT",
            "price_type": "arranged",
            "first_seen": 1,
        }
        fixed = {**arranged, "id": 2, "price": 10000, "price_type": "fixed"}
        self.assertLess(result_order(fixed, {}), result_order(arranged, {}))

        alt = MarketProfile(
            home_city_ids=frozenset({77}),
            home_city_names=frozenset({"astana"}),
            currency_codes=frozenset({"USD", "$"}),
            fixed_price_types=frozenset({"buy_now"}),
            negotiable_price_types=frozenset({"best_offer"}),
            exchange_price_types=frozenset({"swap"}),
            stop_words=frozenset({"astana"}),
            home_city_label="Astana",
            all_regions_label="Astana + KZ",
        )
        self.assertTrue(is_home_city_offer({"city_id": 77, "city": ""}, alt))
        self.assertFalse(is_home_city_offer({"city_id": 1, "city": "Almaty"}, alt))
        self.assertTrue(is_home_city_offer({"city_id": None, "city": "Astana"}, alt))
        self.assertEqual(
            market_price(
                {"price": 100, "currency": "USD", "price_type": "buy_now"},
                profile=alt,
            ),
            100,
        )
        self.assertIsNone(
            market_price(
                {"price": 100, "currency": "KZT", "price_type": "fixed"},
                profile=alt,
            )
        )
        self.assertIsNone(
            market_price(
                {"price": 100, "currency": "USD", "price_type": "swap"},
                profile=alt,
            )
        )
        alt_negotiable = {
            **arranged,
            "currency": "USD",
            "price_type": "best_offer",
            "price": 1,
        }
        alt_fixed = {
            **arranged,
            "id": 2,
            "currency": "USD",
            "price_type": "buy_now",
            "price": 250,
        }
        self.assertLess(
            result_order(alt_fixed, {}, profile=alt),
            result_order(alt_negotiable, {}, profile=alt),
        )
        self.assertFalse(alt.is_currency(None))
        self.assertFalse(alt.is_negotiable(None))
        self.assertTrue(alt.is_negotiable("best_offer"))
        self.assertFalse(alt.is_exchange(None))
        self.assertTrue(alt.is_exchange("swap"))
        resale_decision = assess(
            {"title": "widget x1", "city_id": 1, "city": "Almaty"},
            {"goal": "widget x1", "mode": "resale", "other_cities": False},
            profile=alt,
        )
        self.assertEqual(resale_decision["decision"], "exclude")
        self.assertIn("Astana", resale_decision["reason"])


if __name__ == "__main__":
    unittest.main()


class BacklogRegressions(unittest.TestCase):
    def test_mixed_scripts_and_condition_context(self):
        from taberna.market import normalize

        self.assertEqual(normalize("рабочaя рaбoчая АB12"), "рабочая рабочая ab12")
        plan = {"goal": "Товар", "rules": {"require_working": True}}
        for text in (
            "рабочaя, дату покупки не знаю",
            "рабочая, без проверки не отдам",
            "работает только от сети",
        ):
            self.assertEqual(assess({"title": text}, plan)["decision"], "match", text)
        for text in (
            "не знаю, работает ли",
            "рабочая без проверки",
            "работает только иногда",
        ):
            self.assertEqual(assess({"title": text}, plan)["decision"], "check", text)

    def test_exclude_text_does_not_read_params(self):
        rules = {"exclude_title": ["аренда"], "exclude_text": ["used"]}
        item = {
            "title": " ",
            "description": "аренда невозможна",
            "params": {"state": {"key": "used", "label": "б/у"}},
        }
        plan = {"goal": "товар", "rules": rules}
        self.assertEqual(assess(item, plan)["decision"], "match")
        self.assertEqual(
            assess(dict(item, description="used"), plan)["decision"], "exclude"
        )
        rules["exclude_params"] = {"state": ["used"]}
        self.assertEqual(assess(item, plan)["decision"], "exclude")

    def test_numbers_with_units_without_rules(self):
        for title in ("16ГБ", "16GB", "16 gb"):
            self.assertEqual(
                assess({"title": title}, {"goal": "16 ГБ"})["decision"], "match"
            )
        for title in ("память 116ГБ", "память 160GB", "память 16MB", "другое 16GB"):
            self.assertEqual(
                assess({"title": title}, {"goal": "память 16 ГБ"})["decision"], "check"
            )

    def test_national_fallback_preserves_local_priority_and_sellers(self):
        plan = {**RAM, "mode": "personal", "other_cities": True}
        peers = [
            offer(2, 18000),
            offer(3, 20000),
            offer(4, 25000, city="Астана", seller_id=4),
            offer(5, 22000, city="Астана", seller_id=4),
            offer(6, 100, city=""),
        ]
        result = quote(offer(1), iter(peers), plan)
        self.assertEqual(
            (result["count"], result["median"], result["discount_pct"]), (3, 20000, 25)
        )
        self.assertTrue(any("нехватки аналогов" in w for w in result["warnings"]))
        for local in (RAM, dict(plan, other_cities=False)):
            self.assertIsNone(quote(offer(1), peers, local)["discount_pct"])
        result = quote(offer(1), peers + [offer(7, 17000)], plan)
        self.assertEqual(result["median"], 18000)
        self.assertFalse(any("нехватки аналогов" in w for w in result["warnings"]))

    def test_quote_reason_states_minimum_peer_threshold(self):
        empty = quote(offer(1), [], RAM)
        self.assertIn("≥3", empty["reason"])
        few = quote(offer(1), [offer(2, 18000), offer(3, 19000)], RAM)
        self.assertIn("3", few["reason"])

    def test_arranged_placeholder_price_consistent_with_sortable_price(self):
        from taberna.market import market_price, sortable_price

        placeholder = offer(1, 1, price_type="arranged")
        real_ask = offer(2, 50000, price_type="arranged")
        self.assertIsNone(market_price(placeholder))
        self.assertIsNone(sortable_price(placeholder))
        self.assertEqual(market_price(real_ask), 50000)
        self.assertEqual(sortable_price(real_ask), 50000)

    def test_is_unknown_city_boundaries(self):
        from taberna.market import is_unknown_city

        self.assertTrue(is_unknown_city({"city_id": None, "city": ""}))
        self.assertTrue(is_unknown_city({"city_id": None, "city": "   "}))
        self.assertTrue(is_unknown_city({}))
        self.assertFalse(is_unknown_city({"city_id": 1, "city": ""}))
        self.assertFalse(is_unknown_city({"city_id": None, "city": "Almaty"}))

    def test_alternate_market_profile_has_no_hardcoded_kz_labels(self):
        from taberna.market import MarketProfile, classify_offer

        alt = MarketProfile(
            home_city_ids=frozenset({99}),
            home_city_names=frozenset({"berlin"}),
            currency_codes=frozenset({"EUR"}),
            fixed_price_types=frozenset({"fixed"}),
            negotiable_price_types=frozenset({"obo"}),
            exchange_price_types=frozenset({"swap"}),
            stop_words=frozenset({"berlin"}),
            home_city_label="Berlin",
            all_regions_label="DE",
        )
        import time

        now = int(time.time())
        item = {
            "id": 1,
            "title": "Sample X100 working",
            "description": "working item",
            "price": 100,
            "currency": "EUR",
            "price_type": "swap",
            "city_id": 99,
            "city": "Berlin",
            "status": "active",
            "last_seen": now,
        }
        plan = dict(
            RAM,
            mode="personal",
            goal="Sample X100",
            other_cities=True,
            rules={
                "unit_default": "piece",
                "extract": [{"key": "model", "pattern": r"(X100)"}],
            },
        )
        analysis = assess(item, plan, profile=alt)
        self.assertEqual(analysis["decision"], "check")
        self.assertNotIn("Алматы", analysis["reason"])
        item_sale: dict[str, object] = {**item, "price_type": "fixed"}
        item_sale["analysis"] = assess(item_sale, plan, profile=alt)
        peers = [
            dict(
                item_sale,
                id=10 + i,
                city_id=50 + i,
                city="Munich",
                seller_id=200 + i,
                price=120 + i * 10,
                analysis=assess(
                    dict(item_sale, id=10 + i, city_id=50 + i, city="Munich"),
                    plan,
                    profile=alt,
                ),
            )
            for i in range(3)
        ]
        result = quote(item_sale, peers, plan, profile=alt)
        self.assertTrue(any("Berlin" in w and "DE" in w for w in result["warnings"]))
        self.assertFalse(any("Алматы" in w or "РК" in w for w in result["warnings"]))
        group, _ = classify_offer(item_sale, result, plan, profile=alt)
        self.assertEqual(group, "match")

    def test_compare_keys_empty_inside_rules_vs_rules_none_vs_model(self):
        now = int(time.time())
        base = {
            "id": 1,
            "title": "Устройство без модели",
            "description": "",
            "currency": "KZT",
            "price_type": "price",
            "city_id": 1,
            "city": "Алматы",
            "status": "active",
            "last_seen": now,
            "seller_id": 100,
            "price": 50000,
        }
        plan_empty = {
            "goal": "Устройство",
            "mode": "personal",
            "rules": {"unit_default": "piece", "compare_keys": []},
        }
        target = {**base, "analysis": assess(base, plan_empty)}
        peers = [
            {
                **base,
                "id": 10 + i,
                "seller_id": 200 + i,
                "price": 80000 + i * 10000,
                "analysis": assess({**base, "id": 10 + i}, plan_empty),
            }
            for i in range(3)
        ]
        res_empty = quote(target, peers, plan_empty)
        self.assertEqual(res_empty["criteria"], "price_unit")
        self.assertEqual(res_empty["median"], 90000)
        self.assertIsNotNone(res_empty["discount_pct"])
        self.assertTrue(
            any("compare_keys" in w for w in res_empty["warnings"]),
            res_empty["warnings"],
        )

        plan_none = {"goal": "Устройство", "mode": "personal", "rules": None}
        base_unit = {**base, "description": "Цена за штуку"}
        target_none = {**base_unit, "analysis": assess(base_unit, plan_none)}
        res_none = quote(target_none, peers, plan_none)
        self.assertIsNone(res_none["median"])
        self.assertIn("(по умолчанию): model", res_none["reason"])

        plan_model = {
            "goal": "Устройство",
            "mode": "personal",
            "rules": {"compare_keys": ["model"], "unit_default": "piece"},
        }
        target_model = {**base, "analysis": assess(base, plan_model)}
        res_model = quote(target_model, peers, plan_model)
        self.assertIsNone(res_model["median"])
        self.assertIn("compare_keys: model", res_model["reason"])
        self.assertNotIn("(по умолчанию)", res_model["reason"])

    def test_normalize_typographic_quotes_and_extract(self):
        from taberna.market import evidence

        self.assertEqual(
            evidence.normalize('27″ 27\u201d 27\u201c 27"'),
            '27" 27" 27" 27"',
        )
        plan = {
            "goal": "Товар",
            "mode": "personal",
            "rules": {
                "unit_default": "piece",
                "extract": [{"key": "size", "pattern": r'\b(27)"'}],
            },
        }
        for title in ("Товар 27″", "Товар 27\u201d", "Товар 27\u201c"):
            with self.subTest(title=title):
                res = assess({"title": title, "description": ""}, plan)
                self.assertEqual(res["facts"].get("size"), "27")
