import os
from unittest.mock import patch
from urllib.error import HTTPError

from taberna import api, source
from taberna.db import connect

from .sample import Case, lot, sample


class Collection(Case):
    def setUp(self):
        super().setUp()
        self.create()

    def test_depth_and_resume(self):
        d = {
            "жедел жад": {
                "0": {
                    "data": [lot(42), lot(44), lot(44)],
                    "metadata": {
                        "new": [0],
                        "source": {"organic": [0], "promoted": [1, 2]},
                    },
                    "links": {
                        "next": {"href": "https://www.olx.kz/api/v1/offers/?offset=1"}
                    },
                },
                "1": {"data": [lot(20), lot(42)]},
                "3": "disconnected",
            },
            "458": {"0": {"data": [lot(42), lot(30, None)]}},
        }
        self.feed(d)
        first = api.sync(1, 1)["run"]
        self.assertEqual(first["error"], "request budget")
        api.mark(1, 42, note="note")
        broken = api.sync(1)["run"]
        self.assertEqual(broken["error"], "disconnected")
        self.assertEqual(broken["todo"][0]["offset"], 3)
        self.assertEqual(broken["unique"], 4)
        d["жедел жад"]["3"] = {"data": [lot(3)]}
        self.feed(d)
        end = api.sync(1)["run"]
        self.assertEqual(end["id"], first["id"])
        self.assertEqual(end["gaps"], [])
        self.assertEqual(
            {x["id"] for x in api.results(1)["items"]}, {3, 20, 30, 42, 44}
        )
        self.assertEqual(api.offer(1, 42)["offer"]["note"], "note")
        self.assertEqual(len(api.offer(1, 42)["sources"]), 2)
        self.assertIsNone(api.offer(1, 30)["offer"]["price"])

    def test_no_progress(self):
        self.feed(
            {"*": {"0": {"data": [lot(2)], "links": {"next": {"href": "?offset=0"}}}}}
        )
        r = api.sync(1, 100)["run"]
        self.assertTrue(r["gaps"])
        self.assertFalse(r["todo"])
        self.assertIn("unresolved", {x["state"] for x in r["segments"].values()})
        self.assertEqual(r["unique"], 1)

    def test_bounds(self):
        def page(db, params, detail):
            if "filter_float_price:from" not in params:
                return {
                    "data": [lot(44, None)],
                    "links": {"next": {"href": "?offset=1050"}},
                }
            return {
                "data": [
                    lot(i, i)
                    for i in (20000, 100000)
                    if params["filter_float_price:from"]
                    <= i
                    <= params["filter_float_price:to"]
                ]
                if not params["offset"]
                else []
            }

        with patch("taberna.crawl.fetch", side_effect=page):
            r = api.sync(1, 100)["run"]
        self.assertEqual(r["unique"], 3)
        self.assertTrue(r["gaps"])
        self.assertFalse(r["todo"])

    def test_history(self):
        api.sync(1)
        d = sample()
        x = d["жедел жад"]["0"]["data"][0]
        x["pushup_time"] = "2026-08-01"
        self.feed(d)
        api.sync(1)
        info = api.offer(1, 1)
        self.assertEqual(len(info["history"]), 1)
        self.assertEqual(len(info["updates"]), 2)
        x["params"][0]["value"]["value"] = 14000
        self.feed(d)
        api.sync(1)
        api.sync(1)
        self.assertEqual(len(api.offer(1, 1)["history"]), 2)
        d["жедел жад"]["0"]["data"].pop(0)
        d["details"] = {"1": {"data": x}}
        self.feed(d)
        api.sync(1)
        info = api.offer(1, 1)
        self.assertIsNotNone(info["offer"]["missing"])
        self.assertEqual(info["offer"]["status"], "active")
        d["details"] = {}
        self.feed(d)
        api.sync(1)
        info = api.offer(1, 1)
        self.assertEqual(info["offer"]["status"], "unavailable")
        self.assertIsNotNone(info["unavailable_after_seconds"])

    def test_http_limits(self):
        del os.environ["TABERNA_FIXTURE"]
        with patch("taberna.source.build_opener") as opener, connect() as db:
            request = opener.return_value.open
            request.side_effect = HTTPError("u", 429, "", {"Retry-After": "900"}, None)
            with self.assertRaisesRegex(source.Limited, "429"):
                source.fetch(db, {})
            with self.assertRaisesRegex(source.Limited, "Retry after"):
                source.fetch(db, {})
            self.assertEqual(request.call_count, 1)
            db.execute("delete from settings")
            request.side_effect = HTTPError("u", 403, "", {}, None)
            with self.assertRaisesRegex(source.Limited, "403"):
                source.fetch(db, {})
            with self.assertRaisesRegex(source.Limited, "denied"):
                source.fetch(db, {})
            self.assertEqual(request.call_count, 2)
