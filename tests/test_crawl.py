import os
from itertools import pairwise
from unittest.mock import patch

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
        assert first is not None
        self.assertEqual(first["error"], "request budget")
        api.mark(1, 42, note="note")
        broken = api.sync(1)["run"]
        assert broken is not None
        self.assertEqual(broken["error"], "disconnected")
        self.assertEqual(broken["todo"][0]["offset"], 3)
        self.assertEqual(broken["unique"], 4)
        d["жедел жад"]["3"] = {"data": [lot(3)]}
        self.feed(d)
        end = api.sync(1)["run"]
        assert end is not None
        self.assertEqual(end["id"], first["id"])
        self.assertEqual(end["gaps"], [])
        self.assertEqual(
            {x["id"] for x in api.results(1)["items"]}, {3, 20, 30, 42, 44}
        )
        self.assertEqual(api.offer(1, 42)["offer"]["note"], "note")
        self.assertEqual(len(api.offer(1, 42)["sources"]), 2)
        self.assertIsNone(api.offer(1, 30)["offer"]["price"])

    def test_bad_listing_keeps_neighbors_and_tail(self):
        rows = [lot(i) for i in range(1, 11)]
        rows[4]["params"] = [{"value": "missing key"}]
        pages = {
            "жедел жад": {
                "0": {"data": rows, "links": {"next": {"href": "?offset=10"}}},
                "10": {"data": [lot(11)], "metadata": {"total_elements": 11}},
            }
        }
        self.feed(pages)
        first = api.sync(1, 1)["run"]
        assert first is not None
        self.assertEqual(first["unique"], 9)
        key = next(iter(first["segments"]))
        self.assertEqual(first["segments"][key]["skipped_malformed"], 1)
        run = api.sync(1)["run"]
        assert run is not None
        self.assertEqual(run["unique"], 10)
        self.assertEqual(run["gaps"], [key])
        self.assertEqual(run["segments"][key]["state"], "unresolved")
        self.assertEqual(
            {c["id"] for c in api.results(1)["items"]}, set(range(1, 12)) - {5}
        )
        rows[4] = lot(5)
        self.feed(pages)
        retry = api.sync(1, mode="retry")["run"]
        assert retry is not None
        self.assertEqual(retry["unique"], 11)
        self.assertEqual(retry["gaps"], [])

    def test_bad_page_stays_atomic(self):
        bad = dict(lot(1), params=[{"key": "price"}])
        for page in (
            {"data": [bad]},
            {"data": [lot(2), bad], "metadata": {"total_elements": "invalid"}},
        ):
            self.feed({"*": {"0": page}})
            run = api.sync(1, mode="full")["run"]
            assert run is not None
            self.assertEqual(run["unique"], 0)
            self.assertTrue(run["error"])
            self.assertNotIn("skipped_malformed", next(iter(run["segments"].values())))

    def test_no_progress(self):
        self.feed(
            {"*": {"0": {"data": [lot(2)], "links": {"next": {"href": "?offset=0"}}}}}
        )
        r = api.sync(1, 100)["run"]
        assert r is not None
        self.assertTrue(r["gaps"])
        self.assertFalse(r["todo"])
        self.assertIn("unresolved", {x["state"] for x in r["segments"].values()})
        self.assertEqual(r["unique"], 1)

    def test_bounds(self):
        def page(_db, params, _detail, **_kwargs):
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
        assert r is not None
        self.assertEqual(r["unique"], 3)
        self.assertTrue(r["gaps"])
        self.assertFalse(r["todo"])

        with patch("taberna.crawl.fetch") as fetch:
            retried = api.sync(1, mode="retry")["run"]
            fetch.assert_not_called()
        self.assertEqual(retried, r)

    def test_history(self):
        api.sync(1)
        d = sample()
        x = d["жедел жад"]["0"]["data"][0]
        x["pushup_time"] = "2026-08-01"
        self.feed(d)
        api.sync(1)
        info = api.offer(1, 1, include_history=True)
        self.assertEqual(len(info["history"]), 1)
        self.assertEqual(len(info["updates"]), 2)
        x["params"][0]["value"]["value"] = 14000
        self.feed(d)
        api.sync(1)
        api.sync(1)
        self.assertEqual(len(api.offer(1, 1, include_history=True)["history"]), 2)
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
        with patch("taberna.source.subprocess.run") as request, connect() as db:
            request.return_value.returncode = 0
            request.return_value.stdout = b"error\n429\ntext/plain\n900"
            with self.assertRaisesRegex(source.Limited, "429"):
                source.fetch(db, {})
            with self.assertRaisesRegex(source.Limited, "Retry after"):
                source.fetch(db, {})
            self.assertEqual(request.call_count, 1)
            db.execute("delete from settings")
            request.return_value.stdout = b"blocked\n403\ntext/html\n"
            with self.assertRaisesRegex(source.Limited, "403"):
                source.fetch(db, {})
            with self.assertRaisesRegex(source.Limited, "denied"):
                source.fetch(db, {})
            self.assertEqual(request.call_count, 2)

    def test_transport(self):
        del os.environ["TABERNA_FIXTURE"]
        with patch("taberna.source.subprocess.run") as request, connect() as db:
            response = request.return_value
            response.returncode = 0
            response.stdout = b'{\n"data": []}\n200\napplication/json; charset=utf-8\n'
            self.assertEqual(source.fetch(db, {"query": "a & b"}), {"data": []})
            args = request.call_args.args[0]
            self.assertEqual(args[:2], ["curl", "-q"])
            self.assertEqual(
                args[-1], "https://www.olx.kz/api/v1/offers/?query=a+%26+b"
            )
            db.execute("delete from settings")
            response.stdout = b"\n404\ntext/html\n"
            self.assertEqual(source.fetch(db, {}, 9), {"data": None})
            db.execute("delete from settings")
            response.returncode = 28
            response.stdout = b"\n000\n\n"
            with self.assertRaisesRegex(OSError, "curl exit 28"):
                source.fetch(db, {})

    def test_ranked_only(self):
        with self.assertRaisesRegex(ValueError, "Specify queries"):
            api.Config(goal="DDR4")
        p = api.plan(api.Config(goal="DDR4", ranked=[{"query": "озу"}]))["id"]
        with patch("taberna.crawl.fetch", return_value={"data": []}) as request:
            run = api.sync(p, budget=1)["run"]
        assert run is not None
        self.assertFalse(run["todo"])
        self.assertEqual(request.call_args.args[1]["sort_by"], "relevance:desc")

    def test_ranked(self):
        p = api.plan(
            api.Config(
                goal="DDR4",
                queries=["ddr4"],
                ranked=[{"query": "DDR4", "category_id": 37}, {"query": "озу"}],
            )
        )["id"]
        with patch("taberna.crawl.fetch", return_value={"data": []}) as request:
            r = api.sync(p)["run"]
            params = [c.args[1] for c in request.call_args_list]
        assert r is not None
        self.assertEqual(len(r["segments"]), 3)
        self.assertEqual(
            [q["sort_by"] for q in params],
            ["created_at:desc", "relevance:desc", "relevance:desc"],
        )
        self.assertEqual(params[1]["category_id"], 37)
        self.assertNotIn("category_id", params[2])

    def test_split_bisects_price_ranges_and_handles_full_last_page(self):
        from taberna.providers import OLX_KZ

        initial, _ = OLX_KZ.split_segment(
            {"query": "x", "owner_type": "private", "photos": 1}
        )
        boundaries = [
            0,
            50000,
            150000,
            400000,
            1000000,
            3000000,
            10000000,
            2_147_483_647,
        ]
        self.assertEqual(
            [
                (f["filter_float_price:from"], f["filter_float_price:to"])
                for f in initial
            ],
            list(pairwise(boundaries)),
        )
        self.assertEqual(
            [
                (f["filter_float_price:from"], f["filter_float_price:to"])
                for f in OLX_KZ.split_segment(initial[4])[0]
            ],
            [(1000000, 2000000), (2000000, 3000000)],
        )
        self.assertFalse(OLX_KZ.split_segment(initial[5], allow_bisect=False)[0])
        self.assertFalse(OLX_KZ.split_segment(initial[-1])[0])
        narrowed = OLX_KZ.split_segment(initial[1])[0]
        self.assertEqual(
            [
                (n["filter_float_price:from"], n["filter_float_price:to"])
                for n in narrowed
            ],
            [(50000, 100000), (100000, 150000)],
        )
        rows = [lot(i) for i in range(1, 51)]
        with patch(
            "taberna.crawl.fetch",
            return_value={"data": rows, "metadata": {"total_elements": 50}},
        ):
            r = api.sync(1, budget=1)["run"]
        assert r is not None
        first_seg = next(iter(r["segments"].values()))
        self.assertEqual(first_seg["state"], "observed")

    def test_source_timeout_and_malformed_output(self):
        import subprocess

        del os.environ["TABERNA_FIXTURE"]
        with (
            patch(
                "taberna.source.subprocess.run",
                side_effect=subprocess.TimeoutExpired("curl", 20),
            ),
            connect() as db,
            self.assertRaisesRegex(OSError, "timed out"),
        ):
            source.fetch(db, {})
        with patch("taberna.source.subprocess.run") as req, connect() as db:
            req.return_value.returncode = 2
            req.return_value.stdout = b"garbage"
            req.return_value.stderr = b"fatal error"
            with self.assertRaisesRegex(OSError, "fatal error"):
                source.fetch(db, {})

    def test_sync_reports_progress_and_does_not_mask_internal_bugs(self):
        from taberna import crawl

        events = []
        with connect() as db:
            crawl.sync(
                db,
                1,
                budget=2,
                progress=lambda done, total, msg: events.append((done, total, msg)),
            )
        self.assertTrue(events)
        self.assertEqual(events[0][0], 1)
        self.assertEqual(events[0][1], 2)
        with (
            connect() as db,
            patch("taberna.crawl.advance", side_effect=KeyError("internal_bug")),
            self.assertRaises(KeyError),
        ):
            crawl.sync(db, 1, budget=1, mode="full")

    def test_empty_tail_closes_overreported_search(self):
        p = api.plan(api.Config(goal="test", queries=["one"]))["id"]
        self.feed(
            {
                "one": {
                    "0": {
                        "data": [lot(i) for i in range(1, 31)],
                        "metadata": {"visible_total_count": 40},
                        "links": {"next": {"href": "?offset=30"}},
                    },
                    "30": {"data": [], "links": {}},
                }
            }
        )
        run = api.sync(p)["run"]
        assert run is not None
        self.assertEqual((run["requests"], run["unique"], run["gaps"]), (2, 30, []))
        self.assertEqual(run["coverage"]["segment_states"], {"observed": 1})

    def test_fallback_offset_overlaps_shifted_page(self):
        p = api.plan(api.Config(goal="test", queries=["one"]))["id"]

        def shifted(_db, params, _detail, **_kwargs):
            offset = params["offset"]
            start = offset + (2 if offset else 0)
            return {"data": [lot(i) for i in range(start + 1, min(start + 50, 60) + 1)]}

        with patch("taberna.crawl.fetch", side_effect=shifted) as request:
            run = api.sync(p)["run"]
        assert run is not None
        self.assertEqual(request.call_args_list[1].args[1]["offset"], 45)
        self.assertEqual((run["unique"], run["gaps"]), (60, []))

    def test_retry_after_fresh_does_not_revive_repaired_gap(self):
        p = api.plan(api.Config(goal="test", queries=["one"]))["id"]
        self.feed(
            {
                "one": {
                    "0": {
                        "data": [lot(1), dict(lot(2), params=[{}])],
                        "metadata": {"total_elements": 2},
                    }
                }
            }
        )
        full = api.sync(p)["run"]
        assert full is not None and full["gaps"]
        self.feed(
            {
                "one": {
                    "0": {"data": [lot(1), lot(2)], "metadata": {"total_elements": 2}}
                }
            }
        )
        api.sync(p, mode="fresh")
        retry = api.sync(p, mode="retry")["run"]
        assert retry is not None
        self.assertEqual(
            (retry["mode"], retry["unique"], retry["gaps"]), ("retry", 2, [])
        )
        api.sync(p, mode="fresh")
        with patch("taberna.crawl.fetch") as request:
            api.sync(p, mode="retry")
            request.assert_not_called()

    def test_detail_failures_remain_visible_and_recoverable(self):
        p = api.plan(
            api.Config(
                goal="test", queries=["one"], rules=api.Rules(unit_default="kit")
            )
        )["id"]
        self.feed({"one": {"0": {"data": [lot(1)]}}})
        api.sync(p)
        self.feed({})
        queued = api.sync(p, budget=1)["run"]
        assert queued is not None
        self.assertEqual(queued["todo"], [{"detail": 1}])
        with patch("taberna.crawl.fetch", side_effect=OSError("offline")):
            for mode in ("resume", "retry"):
                for _ in range(3):
                    run = api.sync(p, mode=mode)["run"]
                assert run is not None
                self.assertEqual(run["todo"], [])
                self.assertEqual(run["segments"]["detail/1"]["state"], "unresolved")
                card = api.results(p, "check")["items"][0]
                self.assertTrue(card["pending_detail"])
                self.assertIn("detail/1", card["reason"])
        self.feed({"details": {"1": {"data": lot(1)}}})
        api.sync(p, mode="retry")
        self.assertFalse(api.offer(p, 1)["offer"]["pending_detail"])

    def test_fresh_stops_at_known_page_or_cap(self):
        p = api.plan(api.Config(goal="test", queries=["one"]))["id"]
        self.feed({"one": {"0": {"data": [lot(4)]}}})
        api.sync(p)
        for start, expected in [(1, 4), (10, 5)]:
            pages = {
                str(i): {
                    "data": [lot(start + i)],
                    "links": {"next": {"href": f"?offset={i + 1}"}},
                }
                for i in range(6)
            }
            self.feed({"one": pages})
            run = api.sync(p, mode="fresh")["run"]
            assert run is not None
            self.assertEqual(
                (run["requests"], run["unique"], run["todo"]), (expected, expected, [])
            )
            self.assertEqual(run["coverage"]["segment_states"], {"fresh only": 1})

    def test_queue_missing_details_skips_all_unavailable_statuses(self):
        p = api.plan(api.Config(goal="test", queries=["one"]))["id"]
        removed = lot(10, 10000, "Удалённый")
        removed["status"] = "removed"
        inactive = lot(11, 10000, "Неактивный")
        inactive["status"] = "inactive"
        expired = lot(12, 10000, "Истёкший")
        expired["status"] = "expired"
        active = lot(13, 10000, "Активный")
        self.feed({"one": {"0": {"data": [removed, inactive, expired, active]}}})
        api.sync(p)
        # On next full crawl none of 10..13 appear; only active (13) should be queued for detail
        self.feed({"one": {"0": {"data": []}}, "detail": {"13": {"data": None}}})
        run = api.sync(p, mode="full")["run"]
        assert run is not None
        self.assertIn("detail/13", run["segments"])
        for oid in (10, 11, 12):
            self.assertNotIn(f"detail/{oid}", run["segments"])

    def test_notify_checks_revision_and_does_not_override_exclude(self):
        cfg = api.Config(
            goal="Товар",
            queries=["one"],
            rules=api.Rules(exclude_title=[r"мусор"]),
        )
        p = api.plan(cfg)["id"]
        api.watch(p, "start")
        self.feed({"one": {"0": {"data": [lot(20, 15000, "Товар 20")]}}})
        api.sync(p)
        api.review(
            p,
            20,
            version=1,
            revision=1,
            decision="match",
            reason="ok",
            facts={},
            evidence={"title": "Товар 20"},
            unit="piece",
        )
        # Item title changes to match hard exclude; must stay excluded (no check/match event)
        changed = lot(20, 15000, "Описание")
        changed["title"] = "Товар 20 мусор"
        self.feed({"one": {"0": {"data": [changed]}}})
        api.sync(p, mode="fresh")
        offer_events = [e for e in api.events(p)["events"] if e["id"] == 20]
        self.assertEqual(offer_events, [])
