from scripts.measure import measure
from taberna import api, ops

from .sample import Case, lot

LABELS = [
    ("match", "Срочно! комплект ОЗУ 2*16 Гб ддр4, рабочие, за комплект"),
    ("match", "2х16гб DDR4, жедел жад, жұмыс істейді, бағасы екеуіне"),
    ("match", "Оперативная память 2 x 16 ГБ DDR4, обе рабочие за комплект"),
    ("check", "Оперативка DDR4 2х16 Гб без тестов"),
    ("check", "Жедел жад 32 гб DDR4, жұмыс істейді"),
    ("check", "Озу DDR4 или DDR5 2x16, проверяйте сами"),
    ("exclude", "ОЗУ DDR4 2х16 не работает, отдам под ремонт"),
    ("exclude", "Жедел жад DDR4 2х16, жұмыс істемейді, арзан"),
    ("exclude", "Оперативная память DDR4 1x32, рабочая"),
]


class Pilot(Case):
    def test_empty_and_signed(self):
        self.assertIsNone(measure([])["control_fraction"])

        def page(k, t, *ids):
            return dict(
                branch=k,
                seen=t,
                params={},
                rows=[dict(id=i, created_time="2020-01-01T00:00:00Z") for i in ids],
            )

        r = measure(
            [page("A", 4e9, 1), page("B", 4e9 + 3, 1, 2, 3), page("A", 4e9 + 8, 2)]
        )
        self.assertEqual(r["control_fraction"], 2 / 3)
        self.assertEqual(r["missed_old"], [3])
        self.assertEqual(r["first_A_minus_B_seconds"], dict(n=2, median=1, p95=5))

    def test_holdout(self):
        self.create()
        self.feed({})
        api.watch(1, "start")
        ops.tick()
        self.feed(
            {
                "*": {
                    "0": {
                        "data": [
                            lot(i + 1, 15000, t) for i, (_, t) in enumerate(LABELS)
                        ]
                    }
                }
            }
        )
        ops.tick(True)
        decisions = [
            api.offer(1, i + 1)["offer"]["analysis"]["decision"]
            for i in range(len(LABELS))
        ]
        notifications = [e["id"] for e in api.events(1)["events"] if e["kind"] == "new"]
        self.assertEqual(decisions, [a for a, _ in LABELS])
        self.assertEqual(notifications, [1, 2, 3, 4, 5, 6])
        self.assertEqual(api.results(1, "pending")["total"], 9)
