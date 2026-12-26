from taberna import api, ops

from .sample import Case, lot, sample


class Monitor(Case):
    def setUp(self):
        super().setUp()
        self.create()
        api.watch(1, "start")
        ops.tick()

    def kinds(self):
        return [x["kind"] for x in api.events(1)["events"]]

    def test_lifecycle(self):
        self.assertEqual(self.kinds(), ["summary"])
        d = sample()
        d["458"]["0"]["data"].append(lot(100))
        self.feed(d)
        api.sync(1)
        d["458"]["0"]["data"][-1] = lot(100, 13000)
        self.feed(d)
        api.sync(1)
        api.sync(1)
        self.assertEqual(self.kinds(), ["summary", "new", "drop"])
        self.assertEqual(api.events(1, 2)["events"][0]["payload"]["old_price"], 15000)
        api.watch(1, "pause")
        d["458"]["0"]["data"][-1] = lot(100, 12000)
        self.feed(d)
        ops.tick()
        self.assertEqual(len(self.kinds()), 3)
        api.watch(1, "resume")
        ops.tick()
        self.assertEqual(self.kinds()[-2:], ["gap", "drop"])
        d["458"]["0"]["data"][-1]["title"] = "Продам срочно"
        self.feed(d)
        api.sync(1)
        self.assertEqual(self.kinds()[-1], "edit")
        api.watch(1, "delete")
        ops.tick()
        self.assertEqual(api.offer(1, 100)["history_count"], 4)
        self.assertEqual(len(api.offer(1, 100, include_history=True)["history"]), 4)
        self.assertEqual(len(self.kinds()), 6)

    def test_restart(self):
        self.feed({"*": {"0": "offline"}})
        with self.assertLogs("taberna.ops", level="WARNING") as logs:
            ops.tick(True)
        self.assertTrue(
            any("plan 1: incomplete; inspect status" in msg for msg in logs.output)
        )
        run1 = api.status(1)["run"]
        assert run1 is not None
        self.assertEqual(run1["error"], "offline")
        self.feed(sample())
        ops.tick(True)
        self.assertEqual(self.kinds(), ["summary", "gap"])
        run2 = api.status(1)["run"]
        assert run2 is not None
        self.assertFalse(run2["todo"])

    def test_extend(self):
        self.feed({"*": {"0": {"data": [lot(200)]}}})
        api.plan(api.Config(goal="память", queries=["озу"]), 1)
        ops.tick()
        self.assertEqual(self.kinds(), ["summary", "summary"])
