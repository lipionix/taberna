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
            with self.assertRaisesRegex(ValueError, "повреждена"):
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
        with self.assertRaisesRegex(ValueError, "Provide evidence"):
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
