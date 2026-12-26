import time
import unittest

from taberna.market import assess, quote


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
    "goal": "Найди в Алматы оперативную память 2×16 ГБ дешевле рынка",
    "mode": "resale",
}


class AssessmentTests(unittest.TestCase):
    def test_bilingual_scenarios(self):
        # Expected labels are independent of the extraction implementation.
        cases = [
            (
                "ram",
                "Рабочая оперативка DDR4 2x16, цена за комплект",
                "match",
                {"ddr": "DDR4", "modules": 2, "module_gb": 16, "price_unit": "kit"},
            ),
            (
                "ram",
                "Жедел жад DDR4 2х16 гб, жұмыс істейді, бағасы екеуіне",
                "match",
                {"ddr": "DDR4", "modules": 2, "module_gb": 16, "price_unit": "kit"},
            ),
            (
                "ram",
                "Оперативка DDR4 2x16, одна неисправна",
                "exclude",
                {"condition": "faulty"},
            ),
            (
                "ram",
                "Жедел жад DDR4 2x16, жұмыс істемейді",
                "exclude",
                {"condition": "faulty"},
            ),
            ("ram", "Оперативка DDR4 2x16", "check", {"condition": "unknown"}),
            ("ram", "Жедел жад DDR4 2х16", "check", {"condition": "unknown"}),
            (
                "shirt",
                "Рубашка Levis, размер L",
                "match",
                {"brand": "Levi's", "size": "L"},
            ),
            (
                "shirt",
                "Levis жейде, өлшемі L",
                "match",
                {"brand": "Levi's", "size": "L"},
            ),
            ("shirt", "Рубашка Levi's", "check", {"brand": "Levi's"}),
            ("shirt", "Жейде Levis", "check", {"brand": "Levi's"}),
            ("shirt", "Пуговицы для рубашки", "exclude", {}),
            ("shirt", "Жейдеге арналған түйме", "exclude", {}),
            (
                "camera",
                "Камера Sony A7 IV с объективом",
                "match",
                {"brand": "Sony", "model": "A7 IV", "lens": True},
            ),
            (
                "camera",
                "Камера Sony A7 IV объективпен",
                "match",
                {"brand": "Sony", "model": "A7 IV", "lens": True},
            ),
            (
                "camera",
                "Фотоаппарат Canon R10",
                "check",
                {"brand": "Canon", "model": "R10"},
            ),
            ("camera", "Камера Canon R10", "check", {"brand": "Canon", "model": "R10"}),
            ("camera", "Чехол для камеры", "exclude", {}),
            ("camera", "Камераға арналған қап", "exclude", {}),
            (
                "speakers",
                "Пара пассивных колонок Edifier R1280T",
                "match",
                {"speaker_type": "passive", "speaker_count": 2},
            ),
            (
                "speakers",
                "Жұп белсенді зорайтқыш Edifier R1280T",
                "match",
                {"speaker_type": "active", "speaker_count": 2},
            ),
            ("speakers", "Колонки Edifier R1280T", "check", {}),
            ("speakers", "Зорайтқыш Edifier R1280T", "check", {}),
            ("speakers", "Усилитель для колонок", "exclude", {}),
            ("speakers", "Күшейткіш зорайтқыш үшін", "exclude", {}),
        ]
        plans = {
            "ram": RAM,
            "shirt": {"goal": "Рубашка Levi's размер L"},
            "camera": {"goal": "Камера для себя"},
            "speakers": {"goal": "Колонки для себя"},
        }
        for kind, title, decision, expected in cases:
            with self.subTest(kind=kind, title=title):
                result = assess({"title": title}, plans[kind])
                self.assertEqual(result["decision"], decision, result)
                for key, value in expected.items():
                    self.assertEqual(result["facts"].get(key), value, result)

    def test_old_wrong_category_and_evidence(self):
        result = assess(offer(1, category={"id": 12}), RAM)
        self.assertEqual(result["decision"], "match")
        self.assertFalse(result["facts"]["ecc"])
        self.assertEqual(result["facts"]["form_factor"], "DIMM")
        self.assertIn("продавцом", result["reason"])
        self.assertEqual(result["evidence"]["ddr"][0]["source"], "description")
        self.assertEqual(result["unit"], "kit")

    def test_conflicting_parameter(self):
        result = assess(
            {
                "title": "Память",
                "description": "ддр4 16гб",
                "params": [
                    {"key": "ddr", "value": {"key": "ddr5", "label": "DDR5"}},
                ],
            },
            {"goal": "Оперативная память"},
        )
        self.assertEqual(result["decision"], "check")
        self.assertTrue(result["conflict"])
        self.assertIsNone(result["facts"]["ddr"])
        self.assertEqual(
            {e["value"] for e in result["evidence"]["ddr"]}, {"DDR4", "DDR5"}
        )
        self.assertTrue(result["question"])

    def test_unknown_amount_and_explicit_unit(self):
        result = assess(
            {"title": "Оперативка сатылады, ддр4 2х16 гб, бағасы екеуіне"},
            {"goal": "Оперативная память"},
        )
        self.assertEqual(result["facts"]["ddr"], "DDR4")
        self.assertEqual(result["facts"]["module_gb"], 16)
        self.assertEqual(result["unit"], "kit")
        piece = assess(
            {"title": "Оперативка DDR4 2x16, цена за планку"},
            {"goal": "Оперативная память"},
        )
        self.assertEqual(piece["unit"], "piece")

    def test_exclusions_and_conservative_fuzzy_matching(self):
        self.assertEqual(
            assess(
                {"title": "Материнка, поддерживает DDR4, память в комплект не входит"},
                RAM,
            )["decision"],
            "exclude",
        )
        self.assertEqual(
            assess({"title": "Куплю оперативку DDR4"}, RAM)["decision"], "exclude"
        )
        self.assertEqual(
            assess({"title": "Опертивка DDR4 2x16, рабочая"}, RAM)["decision"], "match"
        )
        result = assess(
            {"title": "Камера Sony A7 III с объективом"}, {"goal": "Камера Sony A7 IV"}
        )
        self.assertEqual(result["decision"], "exclude", result)
        self.assertEqual(assess(offer(1, city="Астана"), RAM)["decision"], "exclude")

    def test_arbitrary_category(self):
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
        self.assertEqual(result["profit"], 7500)
        self.assertEqual(result["bargain_profit"], 8250)
        self.assertIsNone(
            quote(offer(1), pool, {**resale, "resale_basis": ""})["profit"]
        )

    def test_repeated_ids_and_unreviewed_analysis(self):
        pending = offer(
            3, 100, analysis={"decision": "pending", "facts": {"kind": "ram"}}
        )
        result = quote(offer(1), [offer(2, 18000), offer(2, 18000), pending], RAM)
        self.assertEqual(result["count"], 1)


if __name__ == "__main__":
    unittest.main()


class FieldLanguageTests(unittest.TestCase):
    def test_ambiguous_condition(self):
        for fragment in [
            "для рабочих станций",
            "наработала 176 часов, вообще не работала",
            "рабочая частота 3200",
        ]:
            result = assess({"title": "ОЗУ DDR4 2x16", "description": fragment}, RAM)
            self.assertEqual(result["decision"], "check")
