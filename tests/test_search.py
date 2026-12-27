import asyncio
import json
import subprocess
import sys

from mcp import Client

from scripts.client import response_text, server_parameters
from taberna import api
from taberna.db import connect

from .sample import RAM_RULES, Case, lot, sample


class Search(Case):
    def setUp(self):
        super().setUp()
        self.create()
        api.sync(1)

    def test_find(self):
        cards = api.results(1)["items"]
        self.assertEqual(cards[0]["id"], 1)
        self.assertEqual(
            {x["id"] for x in cards if x["group"] == "match"}, {1, 2, 3, 4}
        )
        self.assertEqual(api.plans()["plans"][0]["state"], "once")
        x = api.offer(1, 1)
        q = x["comparison"]
        self.assertEqual(
            (q["count"], q["median"], q["discount_pct"], q["profit"]),
            (3, 20000, 25, None),
        )
        self.assertEqual(len(x["sources"]), 1)
        self.assertIn("продав", x["offer"]["analysis"]["reason"])
        a = api.offer(1, 8)["offer"]["analysis"]
        self.assertTrue(a["conflict"] and a["question"])
        self.assertEqual(len(a["evidence"]["ddr"]), 2)
        self.assertEqual(api.results(1, text="материнка")["items"][0]["id"], 5)

    def test_cursor(self):
        first = api.results(1, limit=2)
        d = sample()
        d["458"]["0"]["data"].append(lot(11, 1000))
        self.feed(d)
        api.sync(1)
        second = api.results(1, cursor=first["cursor"])
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual(second["page_size"], 2)
        rest = api.results(1, cursor=second["cursor"], limit=10)
        self.assertEqual(
            sorted(i["id"] for i in first["items"] + second["items"] + rest["items"]),
            list(range(1, 10)),
        )
        with connect() as db:
            db.execute("update views set expires=0")
        with self.assertRaisesRegex(ValueError, "Refresh"):
            api.results(1, cursor=first["cursor"])

    def test_review(self):
        a = api.offer(1, 1)["offer"]["analysis"]
        api.review(1, 1, 1, 1, **a)
        self.assertEqual(api.offer(1, 1)["offer"]["review_state"], "current")
        d = sample()
        d["жедел жад"]["0"]["data"][0]["description"] += "!"
        self.feed(d)
        api.sync(1)
        self.assertEqual(api.offer(1, 1)["offer"]["review_state"], "stale")
        with self.assertRaisesRegex(ValueError, "conflict"):
            api.review(1, 1, 1, 1, **a)

    def test_stdio(self):
        args = {"plan_id": 1}
        cli = json.loads(
            subprocess.check_output(
                [sys.executable, "-m", "taberna.app", "results", json.dumps(args)]
            )
        )

        async def call():
            async with Client(server_parameters(), raise_exceptions=True) as client:
                await client.call_tool(
                    "mark",
                    dict(plan_id=1, offer_id=8, note="уточнить DDR", favorite=True),
                )
                output = await client.call_tool("results", args)
                return json.loads(response_text(output))

        result = asyncio.run(call())

        def core(obj):
            return [(x["id"], x["price"], x["url"]) for x in obj["items"]]

        self.assertEqual(core(cli), core(result))
        self.assertEqual(api.results(1, "favorite")["items"][0]["id"], 8)
        self.assertEqual(api.offer(1, 8)["offer"]["note"], "уточнить DDR")


class Delivery(Case):
    def test_remote_costs(self):
        cfg = api.Config(
            goal="ОЗУ DDR4 2х16",
            queries=["жедел жад"],
            categories=[458],
            other_cities=True,
            costs=1000,
            rules=RAM_RULES,
        )
        api.plan(cfg)
        api.sync(1)
        self.assertEqual(api.results(1, "remote")["items"][0]["id"], 9)
        self.assertEqual(
            api.offer(1, 9)["comparison"]["shipping_limit_after_costs"], 8000
        )
        cfg.shipping = 8500
        api.plan(cfg, 1)
        self.assertEqual(api.results(1, "remote")["total"], 0)
        self.assertIn(9, [x["id"] for x in api.results(1, "check")["items"]])

    def test_offers_batch_handles_in_scope_out_of_scope_and_missing(self):
        from taberna.db import connect

        cfg = api.Config(
            goal="ОЗУ DDR4 2х16",
            queries=["жедел жад"],
            categories=[458],
            rules=RAM_RULES,
        )
        p = api.plan(cfg)["id"]
        api.sync(p)
        in_scope_ids = [x["id"] for x in api.results(p, "all")["items"]]
        self.assertTrue(len(in_scope_ids) >= 2)
        in_id, out_id = in_scope_ids[0], in_scope_ids[1]
        with connect() as db:
            db.execute(
                "update items set scope=0 where plan=? and id=?",
                (p, out_id),
            )
        batch = api.offers(p, [in_id, out_id, 999999])
        self.assertEqual(batch["missing"], [999999])
        by_id = {o["id"]: o for o in batch["offers"]}
        self.assertEqual(set(by_id), {in_id, out_id})
        self.assertTrue(by_id[in_id]["in_scope"])
        self.assertFalse(by_id[out_id]["in_scope"])
        detail = api.offer(p, in_id)
        self.assertEqual(detail["same_seller_total"], len(detail["same_seller"]))
        self.assertLessEqual(
            len(detail["possible_reposts"]), detail["possible_reposts_total"]
        )

    def test_stale_review_does_not_override_hard_exclude(self):
        cfg = api.Config(goal="Товар", queries=["one"])
        p = api.plan(cfg)["id"]
        item = lot(10, 50000, "Описание")
        item["title"] = "Товар хороший"
        self.feed({"one": {"0": {"data": [item]}}})
        api.sync(p)
        api.review(
            p,
            10,
            version=1,
            revision=1,
            decision="match",
            reason="ok",
            facts={},
            evidence={"title": "Товар хороший"},
            unit="piece",
        )
        # Replace plan with a hard exclude rule; old review becomes stale,
        # but hard exclude must remain exclude (not downgraded to check).
        cfg.rules = api.Rules(exclude_title=[r"хороший"])
        api.plan(cfg, p)
        offer = api.offer(p, 10)["offer"]
        self.assertEqual(offer["review_state"], "stale")
        self.assertEqual(offer["analysis"]["decision"], "exclude")

    def test_price_filters_use_sortable_price_and_accurate_unpriced_excluded(self):
        cfg = api.Config(goal="Товар", queries=["one"], other_cities=True)
        p = api.plan(cfg)["id"]
        usd = lot(1, 500, "Товар USD")
        usd["params"] = [
            {
                "key": "price",
                "value": {"value": 500, "currency": "USD", "type": "price"},
            }
        ]
        placeholder = lot(2, 1, "Товар 1 тг")
        placeholder["params"] = [
            {
                "key": "price",
                "value": {
                    "value": 1,
                    "currency": "KZT",
                    "type": "arranged",
                    "arranged": True,
                },
            }
        ]
        exchange = lot(3, 0, "Обмен на авто")
        exchange["title"] = "Обмен на авто"
        exchange["params"] = [
            {
                "key": "price",
                "value": {"value": 0, "currency": "KZT", "type": "exchange"},
            }
        ]
        normal = lot(4, 25000, "Товар обычный")
        remote_no_price = lot(5, None, "Товар из Астаны", city=2)
        home_no_price = lot(6, None, "Товар Алматы без цены")
        self.feed(
            {
                "one": {
                    "0": {
                        "data": [
                            usd,
                            placeholder,
                            exchange,
                            normal,
                            remote_no_price,
                            home_no_price,
                        ]
                    }
                }
            }
        )
        api.sync(p)
        res_all = api.results(p, "all", max_price=100000)
        self.assertEqual([x["id"] for x in res_all["items"]], [4])
        # All 5 non-sortable items (USD, 1 KZT arranged, exchange 0, 2 unpriced) excluded
        self.assertEqual(res_all["unpriced_excluded"], 5)
        # In group="check", only items that would route to check count (not exclude/home match)
        res_check = api.results(p, "check", max_price=100000)
        self.assertEqual(res_check["unpriced_excluded"], 1)  # remote_no_price only
        # In group="match", non-sortable items can never have discount_pct -> 0
        self.assertEqual(
            api.results(p, "match", max_price=100000)["unpriced_excluded"], 0
        )
        # In group="unpriced", only home match items without sortable price count (usd, placeholder, home_no_price)
        self.assertEqual(
            api.results(p, "unpriced", max_price=100000)["unpriced_excluded"], 3
        )

    def test_plan_replace_same_scope_preserves_coverage_and_unfinished_full(self):
        cfg = api.Config(goal="Товар", queries=["one", "two"])
        p = api.plan(cfg)["id"]
        self.feed(
            {
                "one": {"0": {"data": [lot(1, 20000, "Товар 1")]}},
                "two": {"0": {"data": []}},
            }
        )
        api.sync(p, budget=1)
        before = api.status(p)
        self.assertIsNotNone(before["run"])
        assert before["run"] is not None
        self.assertIsNotNone(before["run"]["unfinished_full"])
        api.review(
            p,
            1,
            version=1,
            revision=1,
            decision="match",
            reason="ok",
            facts={},
            evidence={"title": "Товар 1"},
            unit="piece",
        )
        # Change only criteria/rules (SCOPE_FIELDS unchanged)
        cfg.criteria = "обновлённые критерии"
        replaced = api.plan(cfg, p)
        self.assertEqual(replaced["revision"], 2)
        after = api.status(p)
        self.assertEqual(after["plan"]["checked"], before["plan"]["checked"])
        self.assertEqual(after["plan"]["full"], before["plan"]["full"])
        self.assertEqual(after["plan"]["baseline"], before["plan"]["baseline"])
        self.assertIsNotNone(after["run"])
        assert after["run"] is not None
        self.assertEqual(after["run"]["revision"], 2)
        self.assertEqual(
            after["run"]["unfinished_full"], before["run"]["unfinished_full"]
        )
        self.assertEqual(api.offer(p, 1)["offer"]["review_state"], "stale")
        # Changing SCOPE_FIELDS resets run/baseline/checked
        cfg.queries = ["one", "two", "three"]
        api.plan(cfg, p)
        reset = api.status(p)
        self.assertIsNone(reset["run"])
        self.assertIsNone(reset["plan"]["checked"])
        self.assertEqual(reset["plan"]["baseline"], 1)

    def test_mark_missing_offer_reports_plan_id_and_other_plans(self):
        p1 = api.plan(api.Config(goal="A", queries=["one"]))["id"]
        p2 = api.plan(api.Config(goal="B", queries=["two"]))["id"]
        self.feed(
            {
                "one": {"0": {"data": [lot(101, 10000, "Лот 101")]}},
                "two": {"0": {"data": []}},
            }
        )
        api.sync(p1)
        api.sync(p2)
        with self.assertRaisesRegex(
            ValueError, rf"offer 101 in plan {p2}.*exists in plan\(s\): {p1}"
        ):
            api.mark(p2, 101, favorite=True)
        with self.assertRaisesRegex(ValueError, rf"offer 999999 in plan {p2}$"):
            api.mark(p2, 999999, favorite=True)

    def test_region_and_district_exposed_in_results_brief_and_offers(self):
        p = api.plan(api.Config(goal="Прибор", queries=["one"], other_cities=True))[
            "id"
        ]
        item = lot(201, 50000, "Прибор Аксай", city=2)
        item["location"] = {
            "city": {"id": 999, "name": "Аксай"},
            "region": {"id": 5, "name": "Западно-Казахстанская область"},
            "district": {"id": 12, "name": "Бурлинский район"},
        }
        malformed = lot(202, 40000, "Прибор без локации")
        malformed["location"] = {
            "city": {"id": 1, "name": "Алматы"},
            "region": "not-a-dict",
            "district": {"name": 123},
        }
        self.feed({"one": {"0": {"data": [item, malformed]}}})
        api.sync(p)
        # Compact pending brief
        pending = {c["id"]: c for c in api.results(p, "pending", compact=True)["items"]}
        self.assertEqual(pending[201]["region"], "Западно-Казахстанская область")
        self.assertEqual(pending[201]["district"], "Бурлинский район")
        self.assertNotIn("region", pending[202])
        self.assertNotIn("district", pending[202])
        # Full results card
        full = {c["id"]: c for c in api.results(p, "all", compact=False)["items"]}
        self.assertEqual(full[201]["region"], "Западно-Казахстанская область")
        # offers() batch
        batch = {o["id"]: o for o in api.offers(p, [201, 202])["offers"]}
        self.assertEqual(batch[201]["region"], "Западно-Казахстанская область")
        self.assertEqual(batch[201]["district"], "Бурлинский район")
        self.assertNotIn("region", batch[202])

    def test_concurrent_results_and_nested_read_transactions(self):
        from concurrent.futures import ThreadPoolExecutor

        from taberna import catalog
        from taberna.db import connect

        p = api.plan(api.Config(goal="Товар", queries=["one"]))["id"]
        items = [lot(300 + i, 10000 + i * 100, f"Товар {i}") for i in range(25)]
        self.feed({"one": {"0": {"data": items}}})
        api.sync(p)

        # Concurrent results() writing to views must not raise database is locked
        from typing import Literal

        Group = Literal["all", "pending", "check"]

        def run_results(g: Group) -> int:
            return api.results(p, g, limit=5)["total"]

        groups: list[Group] = ["all", "pending", "check", "all", "pending", "all"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(run_results, g) for g in groups]
            totals = [f.result() for f in futs]
        self.assertTrue(all(t >= 0 for t in totals))

        # offer_detail and offers_batch work cleanly when caller already opened a tx
        with connect() as db:
            db.execute("begin")
            self.assertEqual(catalog.offer_detail(db, p, 300)["offer"]["id"], 300)
            self.assertEqual(
                catalog.offers_batch(db, p, [300, 301])["offers"][0]["id"], 300
            )
            self.assertEqual(catalog.results_page(db, p, "all", limit=5)["total"], 25)
