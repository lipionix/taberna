import os
import sqlite3
from contextlib import closing
from unittest.mock import patch

from taberna import api, ops, source
from taberna.db import connect

from .sample import Case, lot, sample


class Storage(Case):
    def setUp(self):
        super().setUp()
        self.backup = self.path.parent / "saved.sqlite"
        self.target = self.path.parent / "data.sqlite"

    def test_backup_is_private_and_never_publishes_an_invalid_copy(self):
        self.create()
        with (
            patch("taberna.ops.checked", side_effect=ValueError("failed")),
            self.assertRaisesRegex(ValueError, "failed"),
        ):
            ops.command("backup", self.backup)
        self.assertFalse(self.backup.exists())
        ops.command("backup", self.backup)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            ops.command("backup", self.backup)

    def test_restore_rejects_corrupt_json_and_missing_uniqueness(self):
        self.create()
        api.sync(1)
        for command in (
            "drop index offers_seller; update offers set body='{'",
            "update plans set config='null'",
            "update runs set todo='{}'",
            "drop index once_event; create index once_event on events(plan)",
        ):
            with self.subTest(command=command):
                ops.command("backup", self.backup)
                with closing(sqlite3.connect(self.backup)) as copy:
                    copy.executescript(command)
                with self.assertRaises(ValueError):
                    ops.command("restore", self.backup)
                self.assertEqual(api.results(1)["total"], 9)
                self.backup.unlink()

    def test_restore_keeps_stricter_access_and_expires_pages(self):
        self.create()
        api.sync(1)
        cursor = api.results(1, limit=1)["cursor"]
        with connect() as db:
            db.execute("insert into settings values('retry',4000000000)")
        ops.command("backup", self.backup)
        with connect() as db:
            db.execute("insert into settings values('blocked',1)")
            db.execute("update settings set value=3000000000 where key='retry'")
        ops.command("restore", self.backup)
        self.assertEqual(
            ops.command("doctor", None)["access"], dict(blocked=1, retry=4000000000)
        )
        with self.assertRaisesRegex(ValueError, "Refresh"):
            api.results(1, cursor=cursor)

    def test_unrelated_database_survives(self):
        self.create()
        ops.command("backup", self.backup)
        self.target.rename(self.path.parent / "old.sqlite")
        with closing(sqlite3.connect(self.target)) as alien:
            alien.execute("create table unrelated (id)")
        before = self.target.read_bytes()
        with self.assertRaisesRegex(ValueError, "Unrecognized"):
            api.plans()
        with self.assertRaisesRegex(ValueError, "Invalid backup"):
            ops.command("restore", self.backup)
        self.assertEqual(self.target.read_bytes(), before)


class Network(Case):
    def test_stuck_segment_does_not_block_monitor(self):
        self.create()
        data = sample()
        data["458"]["0"] = "offline"
        self.feed(data)
        api.watch(1, "start")
        run = None
        for _ in range(3):
            run = api.sync(1)["run"]
        assert run is not None
        self.assertFalse(run["todo"])
        self.assertEqual(run["gaps"], ["city_id=1&category_id=458"])
        self.assertEqual(run["segments"][run["gaps"][0]]["offset"], 0)
        summary = api.events(1)["events"][0]["payload"]
        self.assertEqual(summary["gaps"], run["gaps"])
        self.assertEqual(summary["unique"], 2)
        data["жедел жад"]["0"]["data"].append(lot(45))
        self.feed(data)
        api.sync(1, mode="fresh")
        self.assertEqual(api.events(1)["events"][-1]["id"], 45)

    def test_outage_or_block_never_completes_baseline(self):
        self.create()
        api.watch(1, "start")
        self.feed({"*": {"0": "offline"}})
        for _ in range(6):
            api.sync(1)
        self.assertTrue(api.status(1)["plan"]["baseline"])
        self.feed(sample())
        api.sync(1, budget=1)
        with patch("taberna.crawl.fetch", side_effect=source.Limited("429")):
            for _ in range(3):
                run_err = api.sync(1)["run"]
                assert run_err is not None
                self.assertEqual(run_err["error"], "429")
        self.assertFalse(api.events(1)["events"])
        run_ok = api.sync(1)["run"]
        assert run_ok is not None
        self.assertFalse(run_ok["gaps"])
        self.assertEqual([r["kind"] for r in api.events(1)["events"]], ["summary"])

    def test_fresh_never_fans_out(self):
        self.create()
        api.sync(1)
        self.feed(
            {"*": {"0": {"data": [lot(1)], "links": {"next": {"href": "?offset=0"}}}}}
        )
        run = api.sync(1, mode="fresh")["run"]
        assert run is not None
        self.assertEqual(run["requests"], 2)
        self.assertEqual(len(run["gaps"]), 2)
        self.assertFalse(run["todo"])

    def test_invalid_page_preserves_known_price(self):
        self.create()
        api.sync(1)
        for bad in (
            {"id": 1},
            dict(lot(1), params=lot(1)["params"] * 2),
            dict(lot(1), params=[dict(key="price", value={"currency": []})]),
        ):
            self.feed({"*": {"0": {"data": [lot(1, 1000), bad]}}})
            run_bad = api.sync(1, mode="full")["run"]
            assert run_bad is not None and run_bad["error"] is not None
            self.assertIn("Invalid OLX response", run_bad["error"])
            x = api.offer(1, 1)["offer"]
            self.assertEqual((x["version"], x["price"]), (1, 15000))

    def test_retry_after_http_date(self):
        del os.environ["TABERNA_FIXTURE"]
        with (
            connect() as db,
            patch("taberna.source.subprocess.run") as request,
            patch("taberna.source.time.time", return_value=1000),
        ):
            request.return_value.stdout = (
                b"\n429\ntext/plain\nThu, 01 Jan 1970 00:30:00 GMT"
            )
            with self.assertRaises(source.Limited):
                source.fetch(db, {})
            self.assertEqual(dict(db.execute("select * from settings"))["retry"], 1800)

    def test_empty_fixture_never_contacts_market(self):
        os.environ["TABERNA_FIXTURE"] = ""
        with connect() as db, patch("taberna.source.subprocess.run") as request:
            with self.assertRaisesRegex(ValueError, "Empty TABERNA_FIXTURE"):
                source.fetch(db, {})
            request.assert_not_called()
        os.environ["TABERNA_HOME"] = " "
        with self.assertRaisesRegex(ValueError, "Empty TABERNA_HOME"):
            api.plans()
