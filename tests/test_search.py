import asyncio
import json
import os
import subprocess
import sys

from mcp import Client, StdioServerParameters

from taberna import api
from taberna.db import connect

from .sample import Case, lot, sample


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
        rest = api.results(1, cursor=first["cursor"])
        self.assertEqual(
            sorted(i["id"] for i in first["items"] + rest["items"]), list(range(1, 10))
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
            server = StdioServerParameters(
                command=sys.executable,
                args=["-m", "taberna.app", "mcp"],
                env=dict(os.environ),
            )
            async with Client(server, raise_exceptions=True) as client:
                await client.call_tool(
                    "mark",
                    dict(plan_id=1, offer_id=8, note="уточнить DDR", favorite=True),
                )
                output = await client.call_tool("results", args)
                return json.loads(output.content[0].text)

        result = asyncio.run(call())

        def core(obj):
            return [(x["id"], x["price"], x["url"]) for x in obj["items"]]

        self.assertEqual(core(cli), core(result))
        self.assertEqual(api.results(1, "favorite")["items"][0]["id"], 8)
        self.assertEqual(api.offer(1, 8)["offer"]["note"], "уточнить DDR")


class Delivery(Case):
    def test_remote_costs(self):
        cfg = api.Config(
            goal="ОЗУ 2х16",
            queries=["жедел жад"],
            categories=[458],
            other_cities=True,
            costs=1000,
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
