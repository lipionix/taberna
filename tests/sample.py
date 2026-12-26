import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from taberna import api

RAM = "Жедел жад, DDR4 DIMM non-ECC, 2×16 ГБ, обе рабочие"


def lot(i, price=15000, desc=RAM + " за комплект", city=1):
    return dict(
        id=i,
        title="Продам",
        description=desc,
        category={"id": 999},
        created_time="2020-02-01T00:00:00Z",
        status="active",
        user={"id": i},
        url=f"https://www.olx.kz/d/obyavlenie/test-{i}.html",
        location={"city": {"id": city, "name": "Алматы" if city == 1 else "Астана"}},
        params=[
            {
                "key": "price",
                "value": {"value": price, "currency": "KZT", "type": "price"},
            }
        ],
    )


def sample():
    conflict = lot(8)
    conflict["params"].append(dict(key="ddr", value=dict(label="DDR5", key="DDR5")))
    return {
        "жедел жад": {
            "0": {
                "data": [
                    lot(1, 15000, RAM + ", 15 000 ₸ за комплект"),
                    lot(9, 10000, city=2),
                ]
            }
        },
        "458": {
            "0": {
                "data": [
                    lot(2, 18000),
                    lot(3, 20000),
                    lot(4, 22000),
                    lot(
                        5,
                        5000,
                        "Материнка, поддерживает DDR4, память в комплект не входит",
                    ),
                    lot(6, 3000, "DDR4 2x16 не работает"),
                    lot(7, 9000, RAM + " цена за планку"),
                    conflict,
                ]
            }
        },
    }


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "page.json"
        self.env = patch.dict(
            os.environ, TABERNA_HOME=tmp.name, TABERNA_FIXTURE=str(self.path)
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.feed(sample())

    def feed(self, data):
        self.path.write_text(json.dumps(data))

    def create(self):
        return api.plan(
            api.Config(
                goal="Найди в Алматы оперативную память 2×16 ГБ дешевле рынка для перепродажи",
                mode="resale",
                queries=["жедел жад"],
                categories=[458],
            )
        )["id"]
