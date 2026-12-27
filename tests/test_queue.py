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
        items.append(dict(lot(20, desc="Товар"), title="Товар, требует ремонта"))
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
            res = market.assess(
                dict(title="Товар", description=desc), {"goal": "Товар"}
            )
            self.assertEqual(res["decision"], "check")
            self.assertEqual(res["facts"]["condition"], "faulty")
        self.assertEqual(
            market.assess(
                dict(title="Товар на запчасти", description="На запчасти"),
                {"goal": "Товар"},
            )["decision"],
            "exclude",
        )

    def test_description_fault_signal_and_queue_ordering(self):
        # 3 healthy candidates (so relevance/fallback slots are filled first)
        # + 1 description-faulty candidate + 1 weak possible_fault candidate
        healthy_1 = dict(
            lot(1, 10000, "Отличное состояние, полностью комплект"),
            title="Товар альфа",
            user={"id": 101},
        )
        healthy_2 = dict(
            lot(4, 10000, "Отличное состояние, рабочий"),
            title="Товар бета",
            user={"id": 104},
        )
        healthy_3 = dict(
            lot(5, 10000, "Отличное состояние, оригинал"),
            title="Товар гамма",
            user={"id": 105},
        )
        desc_faulty = dict(
            lot(2, 10000, "Продаю товар, но сотовая связь у меня не работает, пишите"),
            title="Товар дельта",
            user={"id": 102},
        )
        weak_fault = dict(
            lot(3, 10000, "Гарантия на брак, всё в порядке"),
            title="Товар эпсилон",
            user={"id": 103},
        )
        p = self.prepare(
            [healthy_1, healthy_2, healthy_3, desc_faulty, weak_fault],
            rules=api.Rules(unit_default="piece"),
        )
        cards = api.results(p, "pending")["items"]
        by_id = {c["id"]: c for c in cards}

        # description-faulty gets certainty="description" with windowed quote
        self.assertEqual(by_id[2]["group"], "check")
        self.assertEqual(by_id[2]["signal"]["source"], "description")
        self.assertEqual(by_id[2]["signal"]["certainty"], "description")
        self.assertIn("сотовая связь", by_id[2]["signal"]["quote"])

        # description-faulty must not take the ambiguous lane (only weak does)
        self.assertNotEqual(by_id[2]["priority"], "ambiguous")
        self.assertEqual(by_id[3]["priority"], "ambiguous")
        self.assertEqual(by_id[3]["signal"]["certainty"], "weak")

        # healthy ranks ahead of description-faulty in relevance
        from taberna.market.queue import _priority

        full_by_id = {
            c["id"]: c for c in api.results(p, "pending", compact=False)["items"]
        }
        goal_words = {"товар"}
        queries = [{"товар"}]
        healthy_score = _priority(
            full_by_id[1],
            api.offer(p, 1)["offer"],
            goal_words,
            queries,
            {},
            set(),
        )
        faulty_score = _priority(
            full_by_id[2],
            api.offer(p, 2)["offer"],
            goal_words,
            queries,
            {},
            set(),
        )
        self.assertGreater(healthy_score, faulty_score)

    def test_pending_signal_quote_is_clean_and_word_bounded(self):
        description = (
            "длинноесловобезпробелов" * 7
            + " <br />\nне работает "
            + "хвостовоесловобезпробелов" * 7
        )
        p = self.prepare(
            [dict(lot(1, desc=description), title="Товар")],
            rules=api.Rules(unit_default="piece"),
        )
        card = api.results(p, group="pending")["items"][0]
        self.assertEqual(card["group"], "check")
        self.assertEqual(card["signal"]["certainty"], "description")
        self.assertEqual(card["signal"]["quote"], "не работает")

    def test_visible_decisions_respect_price_filter_before_group(self):
        p = self.prepare(
            [
                dict(lot(1, 100, "Работает"), title="Товар"),
                dict(lot(2, 200, "Не работает"), title="Товар"),
                dict(lot(3, 300, "Работает"), title="Товар"),
            ],
            rules=api.Rules(unit_default="piece"),
        )
        page = api.results(p, group="match", max_price=250)
        self.assertEqual(page["visible_decisions"], {"match": 1, "check": 1})
        self.assertEqual(
            api.results(p, group="all", max_price=100)["visible_decisions"],
            {"match": 1},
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

    def test_sparse_lane_surfaces_photo_backed_private_listing(self):
        long_desc = (
            "Подробное описание магазина с гарантией, доставкой, проверкой и полным "
            "комплектом. Отличное состояние, оригинал, самовывоз. "
            "Звоните в указанное время, есть консультация специалистов и аксессуары."
        )
        items = [
            dict(
                lot(i, price=100000, desc=long_desc),
                title=f"Товар отличный оригинал модель {i}",
                user={"id": 100 + i},
                photos=[{"link": f"https://apollo.olxcdn.com/v1/files/{i}/image"}],
            )
            for i in range(1, 31)
        ]
        sparse = dict(
            lot(99, price=70000, desc="Состояние по фото"),
            title="Товар",
            user={"id": 999},
            photos=[
                {"link": f"https://apollo.olxcdn.com/v1/files/99{k}/image"}
                for k in range(4)
            ],
        )
        items.append(sparse)
        p = self.prepare(items, rules=api.Rules(require_working=True))
        page = api.results(p, "pending")
        self.assertEqual(len(page["items"]), 15)
        found = next((c for c in page["items"] if c["id"] == 99), None)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["priority"], "sparse")
        self.assertEqual(found["photos_total"], 4)
        self.assertEqual(found["description_len"], len("Состояние по фото"))
        self.assertNotIn("same_seller_count", found)

    def test_sparse_lane_negative_controls(self):
        items = [
            dict(lot(1, price=50000, desc="Коротко"), title="Товар", photos=[]),
            dict(
                lot(2, price=1, desc="Без цены"),
                title="Товар",
                photos=[{"link": "https://apollo.olxcdn.com/v1/files/2/image"}],
            ),
            dict(
                lot(3, price=50000, desc="Без слова"),
                title="Другое название",
                photos=[{"link": "https://apollo.olxcdn.com/v1/files/3/image"}],
            ),
            dict(
                lot(4, price=50000, desc="Описание"),
                title="Товар не работает",
                photos=[{"link": "https://apollo.olxcdn.com/v1/files/4/image"}],
            ),
        ]
        p = self.prepare(items, rules=api.Rules(require_working=True))
        cards = api.results(p, "pending", limit=15)["items"]
        priorities = {c["id"]: c["priority"] for c in cards}
        self.assertNotEqual(priorities[1], "sparse")
        self.assertNotEqual(priorities[2], "sparse")
        self.assertNotEqual(priorities[3], "sparse")
        self.assertEqual(priorities[4], "audit")

    def test_sparse_lane_resale_price_band(self):
        long_desc = (
            "Подробное описание магазина с гарантией, доставкой, проверкой и полным "
            "комплектом. Отличное состояние, оригинал, самовывоз. "
            "Звоните в указанное время, есть консультация специалистов и аксессуары."
        )
        items = [
            dict(
                lot(i, price=100000, desc=long_desc),
                title=f"Товар отличный оригинал модель {i}",
                user={"id": 100 + i},
                photos=[{"link": f"https://apollo.olxcdn.com/v1/files/{i}/image"}],
            )
            for i in range(10, 25)
        ]
        items.extend(
            [
                dict(
                    lot(101, price=1000, desc="Мелочь"),
                    title="Товар А",
                    photos=[{"link": "https://apollo.olxcdn.com/v1/files/1/image"}],
                    user={"id": 1},
                ),
                dict(
                    lot(102, price=60000, desc="Скудно"),
                    title="Товар Б",
                    photos=[{"link": "https://apollo.olxcdn.com/v1/files/2/image"}],
                    user={"id": 2},
                ),
                dict(
                    lot(103, price=95000, desc="Дорого"),
                    title="Товар В",
                    photos=[{"link": "https://apollo.olxcdn.com/v1/files/3/image"}],
                    user={"id": 3},
                ),
            ]
        )
        p = api.plan(
            api.Config(
                goal="Товар",
                queries=["товар"],
                mode="resale",
                resale_price=100000,
                resale_basis="Manual check",
                rules=api.Rules(require_working=True),
            )
        )["id"]
        self.feed(
            {"*": {"0": {"data": items, "metadata": {"total_elements": len(items)}}}}
        )
        api.sync(p)
        cards = api.results(p, "pending", limit=15)["items"]
        sparse = [c["id"] for c in cards if c["priority"] == "sparse"]
        self.assertEqual(sparse, [102])

    def test_brief_scarcity_fields_and_bounds(self):
        from taberna.market.queue import brief

        card = {
            "id": 1,
            "version": 1,
            "title": "Товар",
            "city": "Алматы",
            "price": 1,
            "currency": "KZT",
            "group": "check",
            "priority": "sparse",
            "reason": "Проверка",
            "photos_total": 3,
            "description_len": 42,
            "same_seller_count": 4,
            "price_type": "arranged",
            "price_mentions": [
                {"source": "description", "quote": "45 000 ₸"},
                {"source": "description", "quote": "45 000 ₸"},
                {"source": "description", "quote": "50 000 ₸"},
                {"source": "description", "quote": "1234567890" * 6},
                {"source": "description", "quote": "99 000 ₸"},
            ],
            "comparison": {"discount_pct": None, "warnings": []},
            "pending_detail": False,
            "review_state": "unreviewed",
        }
        short = brief(card)
        self.assertEqual(short["photos_total"], 3)
        self.assertEqual(short["description_len"], 42)
        self.assertEqual(short["same_seller_count"], 4)
        self.assertEqual(short["price_type"], "arranged")
        self.assertEqual(
            short["price_mentions"], ["45 000 ₸", "50 000 ₸", "1234567890" * 4]
        )

        solo_fixed = {**card, "same_seller_count": 1, "price_type": "price"}
        short_solo = brief(solo_fixed)
        self.assertNotIn("same_seller_count", short_solo)
        self.assertNotIn("price_type", short_solo)

    def test_sort_price_asc_and_desc_demote_unsortable(self):
        items: list[dict] = [
            dict(
                lot(1, price=0, desc="Бесплатно"), title="Товар 1", price_type="price"
            ),
            dict(
                lot(2, price=1, desc="Договорная"),
                title="Товар 2",
                price_type="arranged",
            ),
            dict(
                lot(3, price=50000, desc="Обмен"),
                title="Товар 3",
                price_type="exchange",
            ),
            dict(
                lot(4, price=None, desc="Нет цены"),
                title="Товар 4",
                price_type="arranged",
            ),
            dict(
                lot(5, price=80000, desc="Реальная"),
                title="Товар 5",
                price_type="price",
            ),
            dict(
                lot(6, price=30000, desc="Дешевле"),
                title="Товар 6",
                price_type="arranged",
            ),
        ]
        # Ensure params reflect each item's price_type cleanly.
        for x in items:
            pt = x.pop("price_type")
            param = x["params"][0]
            price = param["value"].get("value")
            if pt == "exchange":
                param["value"] = {
                    "type": "exchange",
                    "value": price,
                    "currency": "KZT",
                }
            elif pt == "arranged":
                param["value"] = {
                    "type": "arranged",
                    "value": price,
                    "currency": "KZT",
                    "arranged": True,
                }
            elif price is None:
                param["value"] = {
                    "type": "price",
                    "value": None,
                    "currency": "KZT",
                }
        p = self.prepare(items)
        asc_ids = [
            c["id"] for c in api.results(p, "all", sort="price_asc", limit=10)["items"]
        ]
        self.assertEqual(asc_ids[:2], [6, 5])
        self.assertEqual(set(asc_ids[2:]), {1, 2, 3, 4})
        desc_ids = [
            c["id"] for c in api.results(p, "all", sort="price_desc", limit=10)["items"]
        ]
        self.assertEqual(desc_ids[:2], [5, 6])
        self.assertEqual(set(desc_ids[2:]), {1, 2, 3, 4})

    def test_offers_examples_capped_compact_resale_omitted_and_cross_plan_hint(self):
        items = [
            dict(
                lot(i, price=10000 + i * 100, desc="Товар исправен"),
                title=f"Товар ABC100 номер {i}",
                user={"id": 1000 + i},
            )
            for i in range(1, 26)
        ]
        p1 = self.prepare(
            items,
            rules=api.Rules(
                unit_default="piece",
                compare_keys=["model"],
                extract=[api.ExtractRule(key="model", pattern=r"\bABC100\b")],
            ),
        )
        batch = api.offers(p1, [1, 2, 3], include_details=False)
        self.assertEqual(batch["offers"][0]["comparison"]["count"], 24)
        self.assertEqual(len(batch["offers"][0]["comparison"]["examples"]), 3)
        detail = api.offer(p1, 1)
        self.assertEqual(detail["comparison"]["count"], 24)
        self.assertEqual(len(detail["comparison"]["examples"]), 20)

        compact_page = api.results(p1, "all", limit=10, compact=True)
        full_page = api.results(p1, "all", limit=10, compact=False)
        resale_keys = (
            "shipping_limit",
            "shipping_limit_after_costs",
            "break_even_resale",
            "break_even_purchase",
            "max_purchase",
            "profit",
            "bargain_profit",
            "net_savings",
        )
        self.assertTrue(
            all(
                not any(k in card["comparison"] for k in resale_keys)
                for card in compact_page["items"]
            )
        )
        self.assertTrue(
            any(
                any(k in card["comparison"] for k in resale_keys)
                for card in full_page["items"]
            )
        )

        p2 = api.plan(
            api.Config(
                goal="Другой товар",
                mode="personal",
                queries=["товар"],
                ranked=[],
                categories=[1],
            )
        )["id"]
        with self.assertRaisesRegex(ValueError, rf"exists in plan\(s\): {p1}"):
            api.offer(p2, 1)

    def test_priority_penalizes_kk_and_en_service_titles(self):
        from taberna.market.queue import _priority

        base_row = {
            "id": 1,
            "description": "",
            "city_id": 1,
            "city": "Almaty",
            "price": 50000,
            "currency": "KZT",
            "price_type": "fixed",
            "pending_detail": 0,
        }

        def score(title: str) -> float:
            card = {
                "title": title,
                "facts": {},
                "comparison": {"discount_pct": None},
                "decision": "check",
                "review_state": "unreviewed",
            }
            return _priority(card, base_row, {"item"}, [{"item"}], {}, set())

        neutral = score("Item good condition")
        for prefix in ("Ремонт", "Жөндеу", "Repair", "Parts"):
            with self.subTest(prefix=prefix):
                self.assertEqual(score(f"{prefix} Item good condition"), neutral - 5)

    def test_fts_normalization_seller_type_plan_counts_and_cursor_diff(self):
        import time

        from taberna import db, ingest
        from taberna.market.queue import brief
        from taberna.providers import OLX_KZ

        now = int(time.time())

        plan = api.plan(
            api.Config(
                goal="Устройство",
                mode="personal",
                queries=["устройство"],
                ranked=[],
                categories=[1],
                rules={"unit_default": "piece", "compare_keys": []},
            )
        )
        pid = plan["id"]
        with db.connect() as conn:
            for idx, (title, price, seller, business, status) in enumerate(
                [
                    ("Устройство чёрный редкий", 40000, 777, True, "active"),
                    ("Устройство Bоsch белый", 80000, 777, True, "active"),
                    ("Устройство серый", 85000, 777, True, "active"),
                    ("Устройство архив", 90000, 777, True, "removed"),
                    ("Устройство частник", 95000, 888, False, "active"),
                    ("Устройство без типа", 100000, 999, None, "active"),
                    ("Устройство независимое", 105000, 1000, False, "active"),
                ],
                start=1,
            ):
                raw = {
                    "id": idx,
                    "title": title,
                    "description": "",
                    "status": status,
                    "url": f"https://olx.kz/{idx}",
                    "category": {"id": 1},
                    "location": {"city": {"id": 1, "name": "Алматы"}},
                    "user": {"id": seller},
                    "business": business,
                    "params": [
                        {
                            "key": "price",
                            "value": {
                                "value": price,
                                "currency": "KZT",
                                "label": f"{price} тг",
                            },
                        }
                    ],
                }
                ingest.save(
                    conn,
                    pid,
                    OLX_KZ.normalize_listing(raw),
                    1,
                    "q=устройство",
                    now + idx,
                )
            conn.execute(
                "insert or ignore into items(plan,id,scope,first_seen,last_seen,missing) "
                "select ?, id, ?, ?, ?, null from offers",
                (pid, plan["revision"], now, now),
            )
            conn.commit()

        # Broad compare_keys: [] populates group="match" even without model.
        matched = api.results(pid, group="match")
        self.assertGreaterEqual(matched["total"], 3)

        # FTS normalizes yo -> e and mixed Cyrillic/Latin lookalikes.
        by_yo = api.results(pid, text="чёрный", max_price=45000)
        self.assertEqual(by_yo["total"], 1)
        only = by_yo["items"][0]
        self.assertEqual(only["id"], 1)
        # Plan-level active seller count ignores removed listing #4.
        self.assertEqual(only["same_seller_count"], 3)
        self.assertNotIn("same_seller_as", only)
        self.assertEqual(only["seller_type"], "business")

        by_mixed = api.results(pid, text="Bosch")
        self.assertEqual([x["id"] for x in by_mixed["items"]], [2])

        # offers() includes seller_id, seller_type, and same_seller_count (>1).
        batch = api.offers(pid, [1, 5, 6])
        by_id = {x["id"]: x for x in batch["offers"]}
        self.assertEqual(by_id[1]["seller_id"], 777)
        self.assertEqual(by_id[1]["seller_type"], "business")
        self.assertEqual(by_id[1]["same_seller_count"], 3)
        self.assertEqual(by_id[5]["seller_type"], "private")
        self.assertNotIn("same_seller_count", by_id[5])
        self.assertIsNone(by_id[6]["seller_type"])

        # brief() includes seller_type only when non-empty.
        b_full = brief(
            {
                "id": 1,
                "version": 1,
                "title": "T",
                "city": "Almaty",
                "price": 100,
                "currency": "KZT",
                "group": "check",
                "priority": "relevance",
                "reason": "r",
                "seller_type": "private",
                "same_seller_count": 3,
                "comparison": {"discount_pct": None, "warnings": []},
                "pending_detail": False,
                "review_state": "unreviewed",
            }
        )
        self.assertEqual(b_full["seller_type"], "private")
        b_none = brief(
            {
                "id": 2,
                "version": 1,
                "title": "T",
                "city": "Almaty",
                "price": 100,
                "currency": "KZT",
                "group": "check",
                "priority": "relevance",
                "reason": "r",
                "seller_type": None,
                "comparison": {"discount_pct": None, "warnings": []},
                "pending_detail": False,
                "review_state": "unreviewed",
            }
        )
        self.assertNotIn("seller_type", b_none)

        # Cursor filter mismatch names the diverging field(s).
        page1 = api.results(
            pid, group="match", min_price=1000, sort="price_desc", limit=1
        )
        self.assertIsNotNone(page1["cursor"])
        with self.assertRaises(ValueError) as ctx:
            api.results(pid, group="match", min_price=1000, cursor=page1["cursor"])
        self.assertIn("Cursor filters", str(ctx.exception))
        self.assertIn("(sort)", str(ctx.exception))
