"""Offline acceptance through the public MCP protocol and standalone worker."""

import asyncio
import json
import os
import subprocess
import sys

from mcp import Client

from scripts.client import response_text, server_parameters

from .sample import RAM_RULES, Case


class Acceptance(Case):
    def test_user_flow(self):
        os.environ["TABERNA_FIXTURE"] = str(self.path.parent / "input.json")
        asyncio.run(self.flow())

    def stage(self, name):
        subprocess.run(
            [sys.executable, "-m", "scripts.scenario", name, str(self.path.parent)],
            check=True,
            timeout=10,
        )

    def monitor(self, *names):
        for name in names:
            self.stage(name)
            subprocess.run(
                [sys.executable, "-m", "taberna.app", "worker", "once"],
                check=True,
                timeout=15,
                capture_output=True,
            )

    async def flow(self):
        async def call(name, **args):
            if name != "plan":
                args.setdefault("plan_id", 1)
            result = await client.call_tool(name, args)
            return json.loads(response_text(result))

        self.stage("base")
        async with Client(server_parameters(), raise_exceptions=True) as client:
            plan = await call(
                "plan",
                config=dict(
                    goal="ОЗУ DDR4 2×16 ГБ",
                    mode="resale",
                    queries=["жедел жад"],
                    categories=[458],
                    rules=RAM_RULES.model_dump(),
                ),
            )
            self.assertEqual(plan["state"], "once")
            self.assertFalse((await call("sync"))["run"]["todo"])
            queue = await call("results", group="pending")
            self.assertEqual(queue["page_size"], 15)
            self.assertTrue(queue["items"])
            self.assertIn("priority", queue["items"][0])
            self.assertNotIn("comparison", queue["items"][0])
            page = await call("results", group="match", compact=False)
            self.assertGreater(page["coverage"]["search_ids"], page["total"])
            self.assertEqual(page["visible_decisions"]["match"], 4)
            self.assertGreater(page["pending_reviews"], 4)
            cards = page["items"]
            self.assertEqual({c["id"] for c in cards}, {814, 815, 816, 817})
            item = await call("offer", offer_id=814)
            self.assertTrue(item["offer"]["url"])
            self.assertEqual(item["offer"]["price"], 15000)
            q = item["comparison"]
            self.assertEqual(
                (q["count"], q["median"], q["discount_pct"], q["profit"]),
                (3, 20000, 25, None),
            )
            scenario = dict(
                resale_price=18000,
                resale_basis="Тестовый сценарий",
                costs=1000,
                shipping=500,
                minimum_profit=2500,
            )
            piece = await call("offer", offer_id=820, scenario=scenario)
            self.assertEqual(piece["offer"]["analysis"]["decision"], "check")
            self.assertEqual(piece["comparison"]["count"], 0)
            self.assertEqual(piece["comparison"]["profit"], 7500.0)
            self.assertTrue(
                any(
                    "неподтверждённого лота" in w
                    for w in piece["comparison"]["warnings"]
                )
            )
            self.assertIsNone(
                (await call("offer", offer_id=820))["comparison"]["profit"]
            )
            case = (await call("offer", offer_id=814, scenario=scenario))["comparison"]
            self.assertEqual((case["profit"], case["max_purchase"]), (1500, 14000))
            self.assertIsNone(
                (await call("offer", offer_id=814))["comparison"]["profit"]
            )
            self.assertIsNone(
                (await call("offer", offer_id=821, scenario=scenario))["comparison"][
                    "profit"
                ]
            )
            a = (await call("offer", offer_id=821))["offer"]["analysis"]
            self.assertEqual(
                {e["value"] for e in a["evidence"]["ddr"]}, {"DDR4", "DDR5"}
            )
            self.assertTrue(a["question"])
            photo_res = await client.call_tool(
                "offer_photos", {"plan_id": 1, "offer_id": 821}
            )
            self.assertEqual(photo_res.content[0].type, "text")
            img_block = photo_res.content[1]
            self.assertEqual(img_block.type, "image")
            assert img_block.type == "image"
            self.assertEqual(img_block.mime_type, "image/png")
            photo_meta = json.loads(response_text(photo_res))
            self.assertEqual(photo_meta["loaded_count"], 1)
            a["photo_checked"] = True
            await call("review", offer_id=821, version=1, revision=1, **a)
            await call("mark", offer_id=821, note="тест", favorite=True)
            await call("watch", action="start")

        self.monitor("base", "new", "drop", "drop")
        async with Client(server_parameters(), raise_exceptions=True) as client:
            events = (await call("events"))["events"]
            self.assertEqual(
                [e["kind"] for e in events if e["kind"] != "gap"],
                ["summary", "new", "drop"],
            )
            self.assertIn("gap", [e["kind"] for e in events])
            drop = next(e for e in events if e["kind"] == "drop")
            self.assertEqual(
                (drop["id"], drop["payload"]["old_price"], drop["payload"]["price"]),
                (961, 16000, 12000),
            )
            await call("watch", action="pause")

        self.monitor("stop")
        async with Client(server_parameters(), raise_exceptions=True) as client:
            self.assertEqual((await call("events"))["events"], events)
            self.stage("broken")
            run = (await call("sync", mode="full"))["run"]
            local = await call("results", compact=False)
            self.assertTrue(local["checked"] and local["total"] and local["gaps"])
            self.assertEqual(local["error"], "disconnected")
            self.stage("restored")
            done = (await call("sync"))["run"]
            self.assertEqual(done["id"], run["id"])
            self.assertFalse(done["todo"])
            self.assertEqual((await call("offer", offer_id=972))["offer"]["id"], 972)
            saved = (await call("offer", offer_id=821))["offer"]
            self.assertEqual(
                (saved["note"], saved["favorite"], saved["review_state"]),
                ("тест", 1, "current"),
            )
            history = (await call("offer", offer_id=961, include_history=True))[
                "history"
            ]
            self.assertEqual([h["body"]["price"] for h in history[:2]], [16000, 12000])

            self.stage("general")
            for goal, oid, key, expected, rules in [
                (
                    "Рубашка Levis",
                    200,
                    "brand",
                    "Levi's",
                    dict(
                        extract=[
                            dict(
                                key="brand",
                                pattern=r"\b(?:levis|ливайс\w*)\b",
                                value="Levi's",
                            )
                        ],
                        unit_default="piece",
                    ),
                ),
                (
                    "Камера Sony A7 IV",
                    206,
                    "lens",
                    True,
                    dict(
                        extract=[
                            dict(
                                key="model",
                                pattern=r"\b(a\d\s*(?:iv|iii|ii|v|\d))\b",
                                value="A7 IV",
                            ),
                            dict(
                                key="lens", pattern=r"\bс\s+объектив\w*\b", value=True
                            ),
                            dict(key="lens_range", pattern=r"\b(\d{2}[-–]\d{2})\b"),
                        ],
                        compare_keys=["model", "lens"],
                        unit_default="kit",
                    ),
                ),
                (
                    "Колонки",
                    203,
                    "speaker_count",
                    2,
                    dict(
                        extract=[
                            dict(key="speaker_count", pattern=r"\bпара\b", value=2)
                        ],
                        unit_default="pair",
                    ),
                ),
                ("Кофемолка Bosch T14", 205, "price_unit", "unknown", None),
            ]:
                cfg: dict[str, object] = dict(
                    goal=goal, queries=[goal], other_cities=oid == 206
                )
                if rules is not None:
                    cfg["rules"] = rules
                plan = await call("plan", replace=1, config=cfg)
                self.assertEqual(plan["config"]["mode"], "personal")
                self.assertEqual((await call("results"))["total"], 0)
                await call("sync")
                item = await call("offer", offer_id=oid)
                a = item["offer"]["analysis"]
                self.assertEqual(a["facts"].get(key), expected)
                if oid == 206:
                    self.assertEqual(
                        (await call("results", group="remote"))["items"][0]["id"], 206
                    )
                    self.assertEqual(item["comparison"]["shipping_limit"], 61000)
                    self.assertTrue(item["comparison"]["warnings"])
                if oid == 205:
                    self.assertEqual(a["decision"], "match")
