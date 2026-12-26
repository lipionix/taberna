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
