from scripts.measure import measure, measure_windows
from scripts.replay import replay, score
from taberna import api, ops
from taberna.providers import OLX_KZ

from .sample import Case, lot

LABELS = [
    ("match", "Продам", "Срочно! комплект ОЗУ 2*16 Гб ддр4, рабочие, за комплект"),
    ("match", "Продам", "2х16гб DDR4, жедел жад, жұмыс істейді, бағасы екеуіне"),
    ("match", "Продам", "Оперативная память 2 x 16 ГБ DDR4, обе рабочие за комплект"),
    ("check", "Продам", "Оперативка DDR4 2х16 Гб без тестов"),
    ("check", "Продам", "Жедел жад 32 гб DDR4, жұмыс істейді"),
    ("check", "Продам", "Озу DDR4 или DDR5 2x16, проверяйте сами"),
    ("exclude", "ОЗУ DDR4 2х16 не работает, под ремонт", "Отдам под ремонт"),
    ("exclude", "Жедел жад DDR4 2х16, жұмыс істемейді", "Жұмыс істемейді, арзан"),
    ("exclude", "Продам", "Оперативная память DDR4 1x32, рабочая"),
]


def _pilot_lot(offer_id: int, title: str, desc: str) -> dict:
    return dict(lot(offer_id, 15000, desc), title=title)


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

    def test_repeated_windows(self):
        def window(t, a, b):
            return [
                dict(branch=k, seen=t + j, params={}, rows=[dict(id=i) for i in ids])
                for j, (k, ids) in enumerate([("A", a), ("B", b)] * 4)
            ]

        first = window(10, [1], [2])
        second = window(100, [2, 3, 4], [1, 3])
        r = measure_windows([first, second])
        self.assertEqual(r["new_A"], [3, 4])
        self.assertEqual(r["new_B"], [3])
        self.assertEqual(r["new_A_minus_B_seconds"], dict(n=1, median=-1, p95=-1))
        with self.assertRaises(ValueError):
            measure_windows([first, second[:-1]])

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
                            _pilot_lot(i + 1, title, t)
                            for i, (_, title, t) in enumerate(LABELS)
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
        self.assertEqual(decisions, [a for a, _, _ in LABELS])
        self.assertEqual(notifications, [1, 2, 3, 4, 5, 6])
        self.assertEqual(api.results(1, "pending")["total"], 9)

    def test_offline_replay(self):
        pages = []
        for k, key in enumerate(
            [
                "ddr4",
                "озу",
                "оперативная память",
                "ддр4",
                "жедел жад",
                "оперативка",
                458,
                "DDR4",
            ]
        ):
            params = {"offset": 0, "category_id" if key == 458 else "query": key}
            pages.append(
                dict(
                    branch="AB"[k % 2],
                    seen=12345,
                    params=params,
                    rows=[
                        OLX_KZ.normalize_listing(
                            _pilot_lot(1, LABELS[0][1], LABELS[0][2])
                        ).offer,
                        OLX_KZ.normalize_listing(
                            _pilot_lot(2, LABELS[6][1], LABELS[6][2])
                        ).offer,
                    ],
                )
            )
        result = replay(pages)
        self.assertEqual(result["unique"], 2)
        self.assertEqual(result["new_ids"], [1])
        self.assertEqual(result["queue_seconds"]["n"], 1)
        labels = dict(match=[1], check=[], exclude=[2])
        r = score(pages, labels, result)
        self.assertEqual(r["notified"], dict(match=1, check=0, exclude=0))
        self.assertEqual(r["matrix"]["exclude"], dict(exclude=1))
        with self.assertRaises(ValueError):
            score(pages, dict(labels, check=[1]), result)
