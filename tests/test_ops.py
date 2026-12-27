import sqlite3
import time
from unittest.mock import patch

from taberna import api, ops
from taberna.db import connect, lock

from .sample import Case


class Admin(Case):
    def test_roundtrip(self):
        self.create()
        api.sync(1)
        self.assertEqual(ops.command("doctor", None)["journal"], "wal")
        self.assertEqual(len(ops.command("export", None)["offers"]), 9)
        backup = self.path.parent / "backup.sqlite"
        ops.command("backup", backup)
        with self.assertRaises(FileExistsError):
            ops.command("backup", backup)
        api.mark(1, 1, note="after")
        with lock("daemon.lock"), self.assertRaises(ValueError):
            ops.command("restore", backup)
        with self.assertRaisesRegex(ValueError, "Same database"):
            ops.command("restore", self.path.parent / "data.sqlite")
        ops.command("restore", backup)
        self.assertEqual(api.offer(1, 1)["offer"]["note"], "")
        self.assertTrue(list(backup.parent.glob("before-restore-*")))
        with self.assertRaises(sqlite3.DatabaseError):
            ops.command("restore", self.path)
        self.assertEqual(len(api.results(1)["items"]), 9)
        target = self.path.parent / "data.sqlite"
        saved = target.read_bytes()
        target.write_bytes(b"corrupt")
        try:
            with self.assertRaisesRegex(ValueError, "corrupted"):
                ops.command("restore", backup)
        finally:
            target.write_bytes(saved)

    def test_command_validation(self):
        with self.assertRaisesRegex(ValueError, "worker"):
            ops.command("worker", "invalid")
        with self.assertRaisesRegex(ValueError, "backup path"):
            ops.command("backup", None)
        with self.assertRaisesRegex(ValueError, "backup path"):
            ops.command("restore", None)

    def test_worker_once_command(self):
        self.create()
        api.watch(1, "start")
        self.assertEqual(ops.command("worker", "once"), {"ok": True})

    def test_tick_respects_access_limits_and_busy(self):
        self.create()
        api.watch(1, "start")
        with connect() as db:
            db.execute("insert or replace into settings values('blocked',1)")
        with patch("taberna.ops.sync") as mock_sync:
            ops.tick(True)
            mock_sync.assert_not_called()
        with connect() as db:
            db.execute("delete from settings where key='blocked'")
            db.execute(
                "insert or replace into settings values('retry',?)",
                (time.time() + 3600,),
            )
        with patch("taberna.ops.sync") as mock_sync:
            ops.tick(True)
            mock_sync.assert_not_called()
        with connect() as db:
            db.execute("delete from settings where key='retry'")
        with patch("taberna.ops.sync", side_effect=ValueError("Busy: collector.lock")):
            ops.tick(True)

    def test_decide_tick_pure_scheduler(self):
        base_row = {
            "state": "active",
            "baseline": 0,
            "checked": 1000.0,
            "full": 1000.0,
            "revision": 1,
            "config": {"interval": 300, "full_interval": 86400},
        }
        details = {
            "revision": 1,
            "mode": "full",
            "unfinished_full": 1,
            "ended": 1000.0,
            "todo": [{"detail": 42}],
        }
        self.assertEqual(
            ops._decide_tick(
                base_row, details, {}, 1350.0, restart=False, latest_run_started=1000.0
            ),
            ("resume", False, "sleep"),
        )
        self.assertEqual(
            ops._decide_tick(
                {**base_row, "state": "paused"}, {}, {}, 1500.0, restart=False
            ),
            (None, False, ""),
        )
        self.assertEqual(
            ops._decide_tick(base_row, {}, {"blocked": 1}, 1500.0, restart=False),
            (None, False, ""),
        )
        self.assertEqual(
            ops._decide_tick(base_row, {}, {"retry": 2000.0}, 1500.0, restart=False),
            (None, False, ""),
        )
        self.assertEqual(
            ops._decide_tick(base_row, {}, {}, 1100.0, restart=False),
            (None, False, ""),
        )
        self.assertEqual(
            ops._decide_tick(base_row, {}, {}, 1300.0, restart=False),
            ("fresh", False, "sleep"),
        )
        self.assertEqual(
            ops._decide_tick(base_row, {}, {}, 1400.0, restart=False),
            ("full", True, "sleep"),
        )
        self.assertEqual(
            ops._decide_tick(
                base_row,
                {"revision": 1, "mode": "full", "unfinished_full": 1, "ended": 1000.0},
                {},
                1350.0,
                restart=False,
                latest_run_started=1000.0,
            ),
            ("fresh", False, "sleep"),
        )
        self.assertEqual(
            ops._decide_tick(
                base_row,
                {"revision": 1, "mode": "full", "unfinished_full": 1, "ended": 1000.0},
                {},
                1100.0,
                restart=False,
                latest_run_started=1000.0,
            ),
            ("resume", False, "sleep"),
        )

    def test_api_validation_guards(self):
        with self.assertRaisesRegex(ValueError, "Resale only in Almaty"):
            api.plan(
                api.Config(
                    goal="ОЗУ",
                    queries=["ddr4"],
                    mode="resale",
                    other_cities=True,
                )
            )
        p = self.create()
        api.sync(p)
        personal = api.plan(api.Config(goal="ОЗУ", queries=["ddr4"], mode="personal"))[
            "id"
        ]
        with self.assertRaisesRegex(ValueError, "Scenario requires a resale plan"):
            api.offer(
                personal,
                1,
                api.ResaleScenario(resale_price=20000, resale_basis="test", costs=0),
            )
        with self.assertRaisesRegex(ValueError, "Not found"):
            api.offer(p, 999999)
        with self.assertRaisesRegex(ValueError, "Refresh"):
            api.results(p, cursor="bad:notanumber")
        with self.assertRaisesRegex(ValueError, "Refresh"):
            api.results(p, cursor="000000000000000000000000:0")
        with self.assertRaisesRegex(ValueError, "non-empty quote"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="match",
                reason="ok",
                facts={},
                evidence={},
                unit="kit",
                conflict=True,
            )
        with self.assertRaisesRegex(ValueError, "at least 1 character"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="match",
                reason="   ",
                facts={},
                evidence={"title": "test"},
                unit="kit",
            )
        with self.assertRaisesRegex(ValueError, "decision='check'"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="match",
                reason="ok",
                facts={},
                evidence={"title": "test"},
                unit="kit",
                conflict=True,
            )
        with self.assertRaisesRegex(ValueError, "Missing seller question"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="check",
                reason="check",
                facts={},
                evidence={"title": "test"},
                unit="kit",
            )
        with self.assertRaisesRegex(ValueError, "No photos"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="match",
                reason="ok",
                facts={},
                evidence={"title": "test"},
                unit="kit",
                photo_checked=True,
            )
        with self.assertRaisesRegex(ValueError, "Self duplicate"):
            api.review(
                p,
                1,
                version=1,
                revision=1,
                decision="exclude",
                reason="dup",
                facts={},
                evidence={"title": "test"},
                unit="kit",
                duplicate_of=1,
            )
        api.watch(p, "delete")
        with self.assertRaisesRegex(ValueError, "Unknown plan"):
            api.plan(api.Config(goal="ОЗУ", queries=["ddr4"]), replace=p)
        with self.assertRaisesRegex(ValueError, "Invalid transition"):
            api.watch(p, "start")

    def test_new_validation_guards_and_fts_normalization(self):
        with self.assertRaisesRegex(ValueError, "full_interval"):
            api.Config(
                goal="Test",
                queries=["test"],
                interval=600,
                full_interval=300,
            )
        cfg = api.Config(goal="Test", queries=["test"], alerts=["new", "new", "drop"])
        self.assertEqual(cfg.alerts, ["new", "drop"])
        with self.assertRaisesRegex(ValueError, "Unsafe regex"):
            api.Rules(exclude_title=[r"(a+)+b"])
        p = self.create()
        api.sync(p)
        # FTS5 should not match JSON keys from params ("currency", "price")
        self.assertEqual(api.results(p, text="currency")["total"], 0)
        # Cursor rejects mismatched filters, allows repeating the exact same filters
        page = api.results(p, limit=1)
        with self.assertRaisesRegex(ValueError, "cursor"):
            api.results(p, cursor=page["cursor"], group="match")
        filtered = api.results(p, group="all", limit=1, sort="price_asc")
        self.assertEqual(
            api.results(p, cursor=filtered["cursor"], sort="price_asc")["offset"],
            1,
        )
        with self.assertRaisesRegex(ValueError, "Cursor filters"):
            api.results(p, cursor=filtered["cursor"], sort="price_desc")
        # Offer caps heavy lists while reporting *_total counts
        from taberna.db import connect, dump

        with connect() as db:
            base = api.offer(p, 1)["offer"]
            for extra_id in range(5000, 5025):
                body = {
                    "id": extra_id,
                    "title": f"Extra {extra_id}",
                    "description": "",
                    "url": f"https://olx.kz/{extra_id}",
                    "status": "active",
                    "category": base["category"],
                    "created_time": "2026-01-01T00:00:00Z",
                    "offer_type": "private",
                    "city": base["city"],
                    "city_id": base["city_id"],
                    "location": base["location"],
                    "seller_id": base["seller_id"],
                    "photos": [],
                    "params": base["params"],
                    "price": 10000,
                    "currency": "KZT",
                    "price_type": "price",
                }
                db.execute(
                    "insert into offers values(?,?,?,?,?)",
                    (extra_id, 1, 1.0, float(extra_id), dump(body)),
                )
            for idx in range(25):
                db.execute(
                    "insert into updates values(?,?,?,?)",
                    (1, float(idx), f"r{idx}", f"p{idx}"),
                )
            photos = [
                {"id": i, "link": f"https://img/{i}", "width": 10, "height": 10}
                for i in range(25)
            ]
            updated_body = {**base, "photos": photos}
            db.execute(
                "update offers set body=? where id=1",
                (dump(updated_body),),
            )
        capped = api.offer(p, 1)
        self.assertGreaterEqual(capped["same_seller_total"], 25)
        self.assertEqual(len(capped["same_seller"]), 20)
        self.assertGreaterEqual(capped["updates_total"], 25)
        self.assertEqual(len(capped["updates"]), 20)
        self.assertEqual(capped["photos_total"], 25)
        self.assertEqual(len(capped["offer"]["photos"]), 20)
        self.assertIn("reviews_total", capped)
        # Older repost beyond top-20 same_seller is still found by separate SQL query
        with connect() as db:
            old_repost = {
                **base,
                "id": 4999,
                "url": "https://olx.kz/4999",
                "photos": [],
            }
            db.execute(
                "insert into offers values(?,?,?,?,?)",
                (4999, 1, 0.5, 0.5, dump(old_repost)),
            )
        with_repost = api.offer(p, 1)
        self.assertGreaterEqual(with_repost["possible_reposts_total"], 1)
        self.assertIn(4999, [r["id"] for r in with_repost["possible_reposts"]])
        # Batch offers and review_batch
        batch_view = api.offers(p, [1, 999999], include_details=False)
        self.assertEqual(batch_view["missing"], [999999])
        self.assertEqual(len(batch_view["offers"]), 1)
        self.assertNotIn("description", batch_view["offers"][0])
        batch_review = api.review_batch(
            p,
            [
                api.ReviewBatchItem(
                    offer_id=1,
                    version=batch_view["offers"][0]["version"],
                    revision=batch_view["revision"],
                    decision="match",
                    reason="Verified in batch",
                    facts={"model": "X"},
                    evidence={"title": "test"},
                    unit="kit",
                ),
                api.ReviewBatchItem(
                    offer_id=1,
                    version=99,
                    revision=batch_view["revision"],
                    decision="match",
                    reason="Stale version",
                    facts={},
                    evidence={"title": "test"},
                    unit="kit",
                ),
            ],
        )
        self.assertEqual(batch_review["saved_count"], 1)
        self.assertEqual(batch_review["error_count"], 1)
        self.assertIn("Version conflict", batch_review["errors"][0]["error"])
        # retry mode with no unresolved segments returns previous run cleanly
        retried = api.sync(p, mode="retry")
        self.assertIn("run", retried)
        # retry mode re-queues unresolved segment only
        import json

        with connect() as db:
            run_row = db.execute(
                "select id,segments from runs where plan=? order by id desc limit 1",
                (p,),
            ).fetchone()
            segs = json.loads(run_row["segments"])
            segs["city_id=1&query=ddr4"] = {
                "state": "unresolved",
                "offset": 0,
                "requests": 3,
                "unique": 0,
            }
            db.execute(
                "update runs set segments=?, todo='[]' where id=?",
                (dump(segs), run_row["id"]),
            )
        requeued = api.sync(p, budget=1, mode="retry")["run"]
        assert requeued is not None
        self.assertEqual(requeued["mode"], "retry")
        self.assertGreaterEqual(requeued["requests"], 1)
        # Pause preserves checked timestamp
        api.watch(p, "start")
        api.sync(p, budget=1)
        checked_before = api.status(p)["plan"]["checked"]
        api.watch(p, "pause")
        self.assertEqual(api.status(p)["plan"]["checked"], checked_before)
        # Backup rejects missing parent directory
        with self.assertRaisesRegex(ValueError, "does not exist"):
            ops.command("backup", self.path.parent / "missing-dir" / "copy.sqlite")
        # Drop alert survives alert_checks=False for previously reviewed listing
        p2 = api.plan(
            api.Config(
                goal="ОЗУ",
                queries=["жедел жад"],
                categories=[458],
                alert_checks=False,
            )
        )["id"]
        api.watch(p2, "start")
        from .sample import lot

        initial = lot(500, 20000, "Товар 500")
        self.feed({"жедел жад": {"0": {"data": [initial]}}, "458": {"0": {"data": []}}})
        api.sync(p2)
        api.review(
            p2,
            500,
            version=1,
            revision=1,
            decision="match",
            reason="ok",
            facts={},
            evidence={"title": "Товар 500"},
            unit="kit",
        )
        updated = lot(500, 15000, "Товар 500")
        self.feed({"жедел жад": {"0": {"data": [updated]}}, "458": {"0": {"data": []}}})
        api.sync(p2, mode="fresh")
        kinds = [e["kind"] for e in api.events(p2)["events"]]
        self.assertIn("drop", kinds)

    def test_doctor_reports_curl_version_and_compatibility(self):
        doc = ops.command("doctor", None)
        self.assertIn("curl_version", doc)
        self.assertIn("curl_ok", doc)
        if doc["curl"]:
            self.assertIsInstance(doc["curl_version"], str)
            self.assertIsInstance(doc["curl_ok"], bool)

        # Old curl (<7.83) should report curl_ok=False
        fake_old = type("P", (), {"stdout": "curl 7.81.0 (x86_64-pc-linux-gnu)\n"})()
        with patch("taberna.ops.subprocess.run", return_value=fake_old):
            ver, ok = ops._curl_info("/usr/bin/curl")
            self.assertEqual(ver, "7.81.0")
            self.assertFalse(ok)
        self.assertEqual(ops._curl_info(None), (None, False))
