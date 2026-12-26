import base64
import json
import sys
from pathlib import Path

from tests.sample import lot, sample

SAMPLE_PNG_B64 = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde"
).decode("ascii")

p = Path(sys.argv[2])
p.mkdir(exist_ok=True, parents=True)
stage = sys.argv[1]
if stage not in ("base", "new", "drop", "stop", "broken", "restored", "general"):
    raise ValueError("Unknown stage")


def make(i, s, price=15000, city=1):
    x = lot(i, price, "", city)
    x["title"] = s
    return x


d = sample()
a = d["458"]["0"]["data"] + d["жедел жад"]["0"]["data"]
for x in a:
    x["id"] += 813
    x["url"] = f"https://www.olx.kz/d/obyavlenie/test-{x['id']}.html"
    x["category"]["id"] = 458 if x["id"] != 814 else 777
    if x["id"] == 821:
        x["photos"] = [
            {
                "id": 9001,
                "link": "https://ireland.apollo.olxcdn.com/v1/files/s821/image;s={width}x{height}",
                "width": 1200,
                "height": 900,
            }
        ]
if stage in ["new", "drop", "stop"]:
    a.append(lot(961, 16000 if stage == "new" else 12000))
if stage == "stop":
    a.append(lot(966))
if stage in ("broken", "restored"):
    d = {
        "*": {
            "0": {"data": a, "links": {"next": {"href": "?offset=9"}}},
            "9": "disconnected" if stage == "broken" else {"data": [lot(972)]},
        }
    }
elif stage == "general":
    a = [
        make(200, "Рубашка ливайсс"),
        make(201, "Камера Canon R10 только корпус"),
        make(202, "Чехол для камеры Sony"),
        make(203, "Пара пассивных колонок Edifier R1280T"),
        make(204, "Одна активная колонка"),
        make(205, "Кофемолка Bosch T14"),
        make(206, "Камера Sony A7 IV с объективом", 99000, 2),
    ]
    a[0]["description"] = "Levis, өлшемі L"
    a += [
        make(i, "Камера Sony A7 IV с объективом", v)
        for i, v in enumerate([140000, 160000, 180000], 207)
    ]
    d = {"*": {"0": {"data": a}}}
else:
    d = {
        "*": {"0": {"data": a}},
        "458": {"0": {"data": [x for x in a if x["id"] != 814]}},
        "photos": {
            "https://ireland.apollo.olxcdn.com/v1/files/s821/image;s=1024x768": {
                "data": SAMPLE_PNG_B64,
                "mime_type": "image/png",
            }
        },
    }
(p / "tmp.json").write_text(json.dumps(d))
(p / "tmp.json").replace(p / "input.json")
