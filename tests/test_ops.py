import sqlite3

from taberna import api, ops
from taberna.db import lock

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
        ops.command("restore", backup)
        self.assertEqual(api.offer(1, 1)["offer"]["note"], "")
        self.assertTrue(list(backup.parent.glob("before-restore-*")))
        with self.assertRaises(sqlite3.DatabaseError):
            ops.command("restore", self.path)
        self.assertEqual(len(api.results(1)["items"]), 9)
