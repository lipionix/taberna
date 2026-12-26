"""Local, provisional offer analysis and comparable-price calculations.

All evidence comes from the offer. Seller claims are never independently verified.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher
from functools import lru_cache
from statistics import median

# Only fold confusable Cyrillic inside mixed-script tokens, preserving ordinary words.
_LOOKALIKES = str.maketrans("авекмнорстух", "abekmhopctyx")
_WORD = re.compile(r"[\w]+", re.UNICODE)
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-я])\w+")


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("ё", "е")

    return _MIXED.sub(lambda m: m.group().translate(_LOOKALIKES), text)


def _near(a: str, b: str) -> bool:
    if a == b:
        return True
    # Never fuzzy-match numbers or short words, especially model identifiers.
    return (
        a.isalpha()
        and b.isalpha()
        and min(len(a), len(b)) >= 5
        and abs(len(a) - len(b)) <= 1
        and SequenceMatcher(None, a, b).ratio() >= 0.84
    )


def _contains(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def _sources(offer: dict) -> list[tuple[str, str]]:
    result = [
        (key, normalize(offer[key]))
        for key in ("title", "description")
        if isinstance(offer.get(key), str) and offer[key].strip()
    ]
    params = offer.get("params") or []
    if isinstance(params, dict):
        params = [{"key": k, "value": v} for k, v in params.items()]
    if isinstance(params, list):
        for index, param in enumerate(params):
            if not isinstance(param, dict) or param.get("key") == "price":
                continue
            key = str(param.get("key") or index)
            value = param.get("value")
            if isinstance(value, dict):
                value = " ".join(
                    str(value[k])
                    for k in ("label", "key", "value")
                    if isinstance(value.get(k), (str, int, float))
                )
            if isinstance(value, (str, int, float)):
                result.append((f"params.{key}", normalize(str(value))))
    return result


_KINDS = {
    "ram": r"\b(?:оператив(?:н\w*|к\w*|а)?|озу|жедел\s+жад\w*|оперативка|ram|memory|(?:ddr|ддр)[\s-]*(?:[12345]|3l))\b",
    "shirt": r"\b(?:рубаш\w*|жейде\w*|көйлек\w*|shirt\w*|рубашка)\b",
    "camera": r"\b(?:камер\w*|фотоаппарат\w*|фотик\w*|фотоаппарат\w*|камера\w*|camera\w*|фотокамера\w*)\b",
    "speakers": r"\b(?:колонк\w*|акустик\w*|динамик\w*|дыбыс\s+зорайтқыш\w*|зорайтқыш\w*|speakers?|loudspeakers?)\b",
}
_ACCESSORY = {
    "ram": r"\b(?:материнк\w*|материнск\w*\s+плат\w*|motherboard\w*|плат[аы]\s+системн\w*|аналық\s+плата\w*)\b",
    "shirt": r"\b(?:пуговиц\w*|вешалк\w*|ткань|fabric|shirt\s+buttons?|түйме\w*|мата)\b",
    "camera": r"\b(?:чехол\w*|сумк\w*|объектив\w*|крышк\w*|зарядк\w*|lens|case|battery)\s+(?:для|к|for|на)\b|\b(?:объектив|чехол|сумка|lens|camera case|қап|объективтер)\b",
    "speakers": r"\b(?:стойк\w*|кронштейн\w*|кабел\w*|провод\w*|усилител\w*|speaker stands?|amplifier|cables?|күшейткіш\w*|сым\w*)\b",
}
_NEGATIVE = r"\b(?:куплю|покупаю|ищу|сатып\s+аламын|сатып\s+аламыз|want\s+to\s+buy|wanted|wtb)\b"
_SALE = r"\b(?:прода\w*|продам|сатамын|сатам|сатылады|сату|sell\w*|sale|selling)\b"
_FAULT = r"\b(?:не\s+(?:работа\w*|рабоч\w*)|нерабоч\w*|неисправ\w*|сломан\w*|битая|битые|брак\w*|под\s+ремонт|жұмыс\s+істемей\w*|жарамсыз|сынған|broken|faulty|defective|not\s+working)\b"
_WORK = r"\b(?:рабоч(?:ий|ая|ее|ие)(?!\s+(?:станци|компьютер|сборк|процесс|частот|мест))|работа(?:ет|ют|ющие)|исправн\w*|рабочем\s+состоянии|полностью\s+готов\w*\s+к\s+работе|(?:протестирован(?:а|ы|о)?|проверен(?:а|ы|о)?\s+в\s+(?:стресс[- ]?)?тестах)\s*,?\s*без\s+ошибок|без\s+дефект\w*|жұмыс\s+істей\w*|жұмыс\s+істейді|жарамды|working|works|tested without errors|functional)\b"
_NO_RAM = r"\b(?:памят\w*\s+(?:в\s+комплект\w*\s+)?не\s+(?:входит|включена|прилагается)|без\s+(?:оператив\w*\s+)?памят\w*|no\s+ram|ram\s+not\s+included)\b"
_PRICE_KIT = r"\b(?:обе\s+(?:планки|плашки)\s+(?:отдам\s+)?за|за\s+(?:весь\s+)?(?:комплект\w*|обе\w*|все\w*|пару|(?:две|2)\s+планк\w*)|бағасы\s+екеуіне|екеуіне|жиынтыққа|for\s+(?:the\s+)?(?:kit|pair|both)|per\s+kit)\b"
_PRICE_PIECE = r"\b(?:за\s+(?:одну\s+)?(?:планк\w*|штук\w*|1\s*шт|единиц\w*|колонк\w*)|за\s+1|цена\s+(?:1\s*)?одной\s+планки|біреуіне|бір\s+дана|данасы|per\s+(?:stick|piece|unit|speaker)|each)\b"


def _kind(text: str) -> str | None:
    for kind, pattern in _KINDS.items():
        if _contains(text, pattern):
            return kind
    # Fuzzy only for meaningful words, excluding model identifiers.
    aliases = {
        "оперативка": "ram",
        "оперативная": "ram",
        "рубашка": "shirt",
        "фотоаппарат": "camera",
        "камера": "camera",
        "колонка": "speakers",
    }
    for token in _WORD.findall(text):
        for alias, kind in aliases.items():
            if _near(token, alias):
                return kind
    return None


def _fields(text: str, kind: str | None) -> list[tuple[str, object, str]]:
    out: list[tuple[str, object, str]] = []

    def add(key, value, quote):
        out.append((key, value, quote))

    for m in re.finditer(r"\b(?:ddr|ддр)-(?:200|266|333|400)\b", text):
        add("ddr", "DDR1", m.group())
    for m in re.finditer(r"\b(?:ddr|ддр)[\s-]*(3l|[12345])\b", text):
        prefix = text[max(0, m.start() - 50) : m.start()]
        upgrade = re.search(
            r"\b(?:переш(?:ел|ла|ли)|обновил(?:ся|ась|ись))\s+на\s+$", prefix
        )
        add("upgrade_to" if upgrade else "ddr", "DDR" + m[1].upper(), m.group())
    for m in re.finditer(
        r"\b(?:so[\s-]*dimm|so[\s-]*димм|содимм|димм|rdimm|udimm|lrdimm|dimm)\b", text
    ):
        value = (
            "SODIMM"
            if m.group().startswith(("so", "со"))
            else m.group().upper()
            if m.group().endswith("dimm")
            else "DIMM"
        )
        add("form_factor", value, m.group())
    for m in re.finditer(r"\b(\d{3,5})\s*(?:mhz|мгц|mt\s*/?\s*s)\b", text):
        add("speed", int(m[1]), m.group())
    for m in re.finditer(
        r"\b(?:non[\s-]+ecc|non[\s-]+еcc|без\s+ecc|не\s*ecc|ecc|еcc)\b", text
    ):
        add("ecc", m.group() in ("ecc", "еcc"), m.group())
    dimensions = list(
        re.finditer(r"\b([1-9]\d?)\s*[xх×*]\s*(\d{1,4})\s*(?:гб|gb|гбайт)?\b", text)
    )
    dimensions.extend(
        re.finditer(
            r"\b(2|4|8|две|два|четыре|восемь)\s+(?:планк\w*|плашк\w*|модул\w*)\s+по\s+(\d{1,3})\s*(?:гб|gb)\b",
            text,
        )
    )
    reverse = list(
        re.finditer(r"\b(\d{1,4})\s*(?:гб|gb)\s*[xх×*]\s*([1-9]\d?)\b", text)
    )
    words = {"две": 2, "два": 2, "четыре": 4, "восемь": 8}
    for m in dimensions + reverse:
        n, size = words.get(m[1]) or int(m[1]), int(m[2])
        if m in reverse:
            n, size = size, n
        # Bare "16x2" may mean either orientation. Keep the total only.
        if (
            n >= 8
            and size < n
            and m.group().rstrip()[-1].isdigit()
            and m not in reverse
        ):
            add("total_gb", n * size, m.group())
            add("layout", "ambiguous", m.group())
            continue
        add("modules", n, m.group())
        add("module_gb", size, m.group())
        add("total_gb", n * size, m.group())
    for m in re.finditer(
        r"\b(?:две|два|екі|two|2)\s+(?:планк\w*|модул\w*|модуль\w*|sticks?|modules?|дана)\b",
        text,
    ):
        add("modules", 2, m.group())
    for m in re.finditer(r"\b(?:одна\s+планка|одной\s+планкой|1\s*планка)\b", text):
        add("modules", 1, m.group())
    if not dimensions and not reverse:
        for m in re.finditer(r"\b(\d{1,4})\s*(?:гб|gb|гбайт)\b", text):
            field = (
                "module_gb"
                if re.match(r"\s*(?:за\s+)?(?:планк[ау]|модуль)\b", text[m.end() :])
                else "total_gb"
            )
            add(field, int(m[1]), m.group())
    for m in re.finditer(
        r"\b(?:прода(?:ется|ются)\s+(?:только\s+)?(?:парой|комплектом)|продается\s+(?:оригинальный\s+)?(?:парный\s+)?комплект\s+оперативной\s+памяти)\b",
        text,
    ):
        add("price_unit", "kit", m.group())
    for m in re.finditer(_PRICE_KIT, text):
        add("price_unit", "kit", m.group())
    for m in re.finditer(_PRICE_PIECE, text):
        add("price_unit", "piece", m.group())
    # Remove negative phrases before looking for positive condition terms.
    text = re.sub(r"\bне\s+(?:неисправ\w*|сломан\w*)\b", " ", text)
    # Past non-use ("почти не работала") does not establish a current fault.
    text = re.sub(r"\bне\s+работал[аои]?\b", " ", text)
    text = re.sub(
        r"\b(?:неисправност\w*|дефект\w*|поломок)\s+нет\b|\bбез\s+(?:неисправност\w*|брака)\b",
        " ",
        text,
    )
    if kind == "ram":
        for m in re.finditer(
            r"\b(?:(?:показал\w*|выда[ею]т|есть|иногда|с)\s+ошибк[уиа]|не\s+прош\w*\s+(?:memtest|тест\w*)|failed\s+memtest)\b",
            text,
        ):
            add("condition", "faulty", m.group())
    faults = list(re.finditer(_FAULT, text))
    for m in faults:
        add("condition", "faulty", m.group())
    clean = re.sub(_FAULT, " ", text)
    for m in re.finditer(_WORK, clean):
        add("condition", "working", m.group())
    for brand, pattern in {
        "Levi's": r"\b(?:levis|levi[’'\s]+s|ливайс\w*|левис\w*)\b",
        "Canon": r"\b(?:canon|кэнон|кенон)\b",
        "Nikon": r"\b(?:nikon|никон)\b",
        "Sony": r"\b(?:sony|сони)\b",
        "Fujifilm": r"\b(?:fujifilm|fuji|фуджи)\b",
        "Edifier": r"\b(?:edifier|эдифиер|эдифаер)\b",
        "JBL": r"\b(?:jbl|джейбиэль)\b",
        "Yamaha": r"\b(?:yamaha|ямаха)\b",
        "Logitech": r"\b(?:logitech|лоджитек)\b",
        "KingBank": r"\bkingbank\b",
        "GeIL": r"\bgeil\b",
        "G.Skill": r"\bg[. -]?skill\b",
        "ADATA": r"\badata\b",
        "Kingston": r"\b(?:kingston|кингстон)\b",
        "Crucial": r"\b(?:crucial|крушиал)\b",
        "Samsung": r"\b(?:samsung|самсунг)\b",
        "Corsair": r"\b(?:corsair|корсар)\b",
        "Hynix": r"\b(?:hynix|хайникс)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("brand", brand, m.group())
    # Alphanumeric model identifiers are compared exactly.
    for m in re.finditer(
        r"\b(?:[a-z]{1,5}\d{1,5}[a-z]{0,4}|\d{2,5}[a-z]{1,4})(?:\s+(?:ii|iii|iv|vi|vii|viii|ix|v))?\b",
        text,
    ):
        if kind == "ram" and m.group() in ("tm5", "anta777"):
            continue
        if not re.fullmatch(
            r"(?:ddr|ддр|usb|pc|sodimm|prime|memtest|cl)\d+|\d+(?:gb|tb|mhz|hz|mm|kg|cm|v)",
            m.group(),
        ):
            add("model", m.group().upper(), m.group())
    if kind not in ("shirt", "camera", "speakers"):
        return out
    for m in re.finditer(
        r"\b(?:размер\w*|өлшем\w*|size)\s*[: ]*\s*(xxl|xl|xs|s|m|l|\d{2})\b", text
    ):
        add("size", m[1].upper(), m.group())
    for value, pattern in {
        "mirrorless": r"\b(?:беззеркал\w*|mirrorless|айнасыз)\b",
        "dslr": r"\b(?:зеркал\w*|dslr|айналы)\b",
        "compact": r"\b(?:компакт\w*|compact|мыльниц\w*)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("camera_type", value, m.group())
    for value, pattern in {
        True: r"\b(?:с\s+объектив\w*|объектив\s+в\s+комплект\w*|with\s+(?:a\s+)?lens|kit\s+lens|объективпен)\b",
        False: r"\b(?:без\s+объектив\w*|только\s+корпус|body\s+only|without\s+(?:a\s+)?lens|объективсіз)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("lens", value, m.group())
    for m in re.finditer(
        r"(?<![\w.–—-])(\d{1,3})(?:\s*[-–—]\s*(\d{1,3}))?(?:\s*(mm|мм))?\b", text
    ):
        if m[3] or (
            m[2] and re.search(r"(?:объектив\w*|lens|kit)\s*$", text[: m.start()])
        ):
            add("lens_range", f"{m[1]}-{m[2]}" if m[2] else m[1], m.group())
    for value, pattern in {
        "active": r"\b(?:активн\w*|active|powered|белсенді)\b",
        "passive": r"\b(?:пассивн\w*|passive|енжар)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("speaker_type", value, m.group())
    for count, pattern in {
        1: r"\b(?:одна\s+(?:\w+\s+)?колонк\w*|1\s+колонк\w*|бір\s+(?:\w+\s+)?(?:колонк\w*|зорайтқыш\w*)|single\s+speaker|one\s+speaker)\b",
        2: r"\b(?:пара\s+(?:\w+\s+)?колонок|две\s+(?:\w+\s+)?колонк\w*|2\s+колонк\w*|жұп\s+(?:\w+\s+)?(?:колонк\w*|зорайтқыш\w*)|pair\s+of\s+speakers|stereo\s+pair)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("speaker_count", count, m.group())
    return out


# Structured OLX attributes and short titles recur between pages and plans.
_short_fields = lru_cache(maxsize=2048)(_fields)


def _extract(
    sources: list[tuple[str, str]], kind: str | None
) -> tuple[dict, dict, bool]:
    evidence: dict[str, list] = {}
    for source, text in sources:
        fields = _short_fields if len(text) <= 160 else _fields
        for key, value, quote in fields(text, kind):
            # Restrict specialized fields to relevant item types.
            if (
                key
                in (
                    "ddr",
                    "upgrade_to",
                    "speed",
                    "form_factor",
                    "ecc",
                    "modules",
                    "module_gb",
                    "layout",
                    "total_gb",
                    "price_unit",
                )
                and kind != "ram"
            ):
                continue
            if key in ("camera_type", "lens", "lens_range") and kind != "camera":
                continue
            if key in ("speaker_type", "speaker_count") and kind != "speakers":
                continue
            if key == "size" and kind != "shirt":
                continue
            item = {"source": source, "value": value, "quote": quote}
            if item not in evidence.setdefault(key, []):
                evidence[key].append(item)
    facts = {"kind": kind or "generic"}
    conflict = False
    for key, entries in evidence.items():
        values = list(dict.fromkeys(e["value"] for e in entries))
        facts[key] = values[0] if len(values) == 1 else None
        if len(values) > 1:
            conflict = True
    if kind == "ram":
        if facts.get("modules") == 1:
            facts.setdefault("price_unit", "piece")
        facts.setdefault("price_unit", "unknown")
        facts.setdefault("condition", "unknown")
    elif kind == "camera":
        facts["price_unit"] = {True: "kit", False: "body"}.get(
            facts.get("lens"), "unknown"
        )
    elif kind == "speakers":
        facts["price_unit"] = {1: "piece", 2: "pair"}.get(
            facts.get("speaker_count"), "unknown"
        )
    elif kind == "shirt":
        facts["price_unit"] = "piece"
    return facts, evidence, conflict


def _accessory(title: str, wanted: str) -> bool:
    if _contains(
        title,
        r"\b(?:камера\w*|фотоаппарат\w*|жейде\w*)\s+арналған\s+(?:қап\w*|түйме\w*)\b",
    ):
        return True
    accessory = re.search(_ACCESSORY[wanted], title, re.I)
    item = re.search(_KINDS[wanted], title, re.I)
    return bool(accessory and (not item or accessory.start() < item.start()))


# A memory specification in an advertisement for a computer is not a sale
# of modules. Never use a category alone: standalone lots may be misfiled.
_DEVICE = (
    r"\b(?:ноутбук\w*|ультрабук\w*|моноблок\w*|неттоп\w*|сервер|системн\w*\s+блок|"
    r"пк|компь?ютер\w*|сборка|мфу|принтер\w*|автосканер\w*|телефон\w*|смартфон\w*|планшет\w*|телевизор\w*|"
    r"macbook\w*|imac|mac\s+mini|iphone|redmi|poco|поко|realme|ideapad|thinkpad|"
    r"laptop|desktop|gaming\s+pc|жүйелік\s+блок)\b"
)
_COMPONENT = (
    r"\b(?:видеокарт\w*|процессор\w*|блок\w*\s+питания|адаптер\w*|кабел\w*|"
    r"кулер\w*|корпус\w*|вентилятор\w*|клавиатур\w*|зарядк\w*|радиатор\w*|"
    r"sas|ssd|hdd|бесперебойн\w*|ups|охлаждение|rtx\s*\d+\w*|жестк\w*\s+диск\w*|geforce|ryzen|core\s+i[3579]|i[3579]-\d+\w*)\b"
)
_MODULE = r"\b(?:планк\w*|модул\w*\s+памят\w*|(?:so[\s-]*|lr|r|u)?dimm|pc[345]-\d+)\b"


def _other_product(title: str, text: str) -> str | None:
    """Conservative negative evidence for searches for standalone RAM."""
    if _contains(
        text,
        r"\b(?:по\s+частям|по\s+отдельности|по\s+комплектующим|разборк\w*|бөлек|parting\s+out)\b",
    ):
        return None
    memory = re.search(_KINDS["ram"] + "|" + _MODULE, title)
    device = re.search(_DEVICE, title)
    prefix = title[: memory.start()] if memory else title
    system = _contains(
        prefix,
        r"\b(?:i[3579][ -]?\d{4,5}\w*|core\s+i\d|ryzen|xeon|rtx\s*\d*|gtx\s*\d*|экран|комп|intel|samsung\s+(?:tab|galaxy|a\s?\d+)|самсунг\s+а\s?\d+|honor|iqoo|zte)\b",
    )
    if (
        memory
        and not system
        and (not device or memory.start() < device.start())
        and not _contains(prefix, r"\b(?:ssd|hdd|ноут|amd)\b")
    ):
        return None
    if _contains(
        title,
        r"\b(?:для|под|на)\s+(?:пк|компь?ютер\w*|сборка|мфу|принтер\w*|автосканер\w*|ноутбук\w*|сервер\w*)\b",
    ) and _contains(text, _KINDS["ram"]):
        return None
    if _contains(
        text,
        r"\b(?:прода\w*|сатамын|отдельно|цена\s+за)\s+(?:(?:нов\w*|рабоч\w*|серверн\w*|комплект|\d+)\s+){0,2}(?:планк\w*|озу|оператив\w*|жедел\s+жад|ddr\d)\b",
    ) or _contains(text, r"\b(?:озу|память|планк\w*|ddr\d)\b.{0,36}\bотдельно\b"):
        return None
    specs = sum(
        bool(re.search(p, text))
        for p in (
            r"\b(?:процессор|cpu|intel|ryzen|xeon|core\s+i\d|i[3579](?:[ -]?\d{4,5}\w*)?)\b",
            r"\b(?:ssd\w*|hdd\w*|накопитель|nvme)\b",
            r"\b(?:gtx\s*\d+|rtx\s*\d+|видеокарта|geforce|видеокартасы|radeon)\b",
            r"\b(?:экран\w*|дисплей\w*|диагональ|аккумулятор\w*|камера|батарея|android|sim)\b",
        )
    )
    if (
        specs < 2
        and _contains(text, _PRICE_KIT + "|" + _PRICE_PIECE)
        and _contains(text, _MODULE)
    ):
        return None
    if memory and _contains(prefix, r"\b(?:ssd|hdd)\b") and not (system or device):
        return None
    if _contains(title, r"\b(?:процессор|видеокарт\w*)\b") and _contains(
        text,
        r"\b(?:поменяю|обменяю|обмен)\s+на\s+(?:планк\w*|озу|оператив\w*|память|ddr\d)\b",
    ):
        return "Память нужна продавцу в обмен"
    if (
        not memory
        and _contains(title, _COMPONENT)
        and not _contains(text, _KINDS["ram"] + "|" + _MODULE)
    ):
        return "Продаётся другая комплектующая"
    if (
        not memory
        and not _contains(text, _MODULE)
        and _contains(title, r"\b(?:установка\s+программ|компьютерн\w+\s+услуги)\b")
    ):
        return "Предлагается услуга"
    if (
        not memory
        and _contains(text, r"\b(?:серверы|серверов|ноутбук|компьютер|смартфон)\b")
        and specs >= 1
        and not _contains(text, _MODULE)
    ):
        return "Память упоминается в описании устройства"
    if device or specs >= 2 or (system and specs and not _contains(title, _MODULE)):
        return "Продаётся устройство, отдельная продажа памяти не указана"
    return None


def _goal(plan: dict) -> str:
    goal = " ".join(str(plan.get(k) or "") for k in ("goal", "criteria"))
    if not _kind(normalize(goal)):
        queries = list(plan.get("queries") or [])
        queries.extend(q["query"] for q in plan.get("ranked", []))
        goal += " " + " ".join(queries)
    return normalize(goal)


@lru_cache(maxsize=32)
def _target(goal: str) -> tuple[str | None, dict]:
    wanted = _kind(goal)
    return wanted, _extract([("plan", goal)], wanted)[0]


def requested_facts(plan: dict) -> dict:
    return _target(_goal(plan))[1].copy()


_LABELS = {
    "ddr": "поколение памяти",
    "upgrade_to": "поколение памяти после замены",
    "speed": "частота памяти",
    "form_factor": "форм-фактор",
    "ecc": "наличие ECC",
    "modules": "количество планок",
    "module_gb": "объём каждой планки",
    "total_gb": "общий объём",
    "price_unit": "за что указана цена",
    "brand": "марка",
    "model": "модель",
    "condition": "состояние",
    "size": "размер",
    "camera_type": "тип камеры",
    "lens": "наличие объектива",
    "lens_range": "фокусное расстояние",
    "speaker_type": "тип колонок",
    "speaker_count": "количество колонок",
}


def _question(keys):
    fields = list(keys)
    if len(fields) == 1:
        direct = {
            "ddr": "Какое поколение DDR указано на наклейке?",
            "form_factor": "Какой форм-фактор указан на модулях — DIMM, SO-DIMM или другой?",
            "price_unit": "Цена указана за одну планку или за весь комплект?",
            "condition": "Товар исправен? Можно проверить при встрече?",
            "speed": "Какая штатная частота указана на модулях?",
            "modules": "Сколько планок входит в комплект?",
            "module_gb": "Какой объём у каждой планки?",
            "ecc": "Поддерживают ли модули ECC?",
        }
        if fields[0] in direct:
            return direct[fields[0]]
    names = ", ".join(_LABELS.get(k, k) for k in fields)
    return f"Уточните, пожалуйста, характеристики товара ({names})."


_PRICE_MENTION = re.compile(
    r"(?<![\d.,])(?:[1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3}){1,2}|[1-9]\d{0,8})[ \t]*(?:₸|тг\b|тенге\b|kzt\b|тыс\b)",
    re.I,
)


def price_mentions(offer):
    """Literal clues only. No inferred unit, currency conversion or price changes."""
    for source in ("title", "description"):
        for match in _PRICE_MENTION.finditer(offer.get(source) or ""):
            yield dict(source=source, quote=match.group())


def _compatible(key, value, actual):
    # A desktop UDIMM satisfies a broad DIMM request. Keep the exact
    # type for price comparisons and more specific requests.
    return value == actual or (
        key == "form_factor" and value == "DIMM" and actual == "UDIMM"
    )


def result_order(card, target):
    # Compare complete units first. Separate alternatives in a
    # description never establish that the full spec is available.
    facts = card["facts"]
    variants = card["variants"]
    exact = possible = 0
    incompatible = False
    if card["group"] == "check":
        for key, value in target.items():
            if key == "kind" or value in (None, "unknown"):
                continue
            actual = facts.get(key)
            if _compatible(key, value, actual):
                exact += 1
            elif value in variants.get(key, ()):
                possible += 1
            elif actual not in (None, "unknown"):
                incompatible = True
    price = card["price"]
    comparable_unit = card["unit"] not in ("", "unknown") and not (
        (target.get("modules") or 0) > 1 and card["unit"] != "kit"
    )
    return (
        ("match", "remote", "unpriced", "check", "exclude").index(card["group"]),
        -(card["comparison"].get("discount_pct") or 0),
        incompatible,
        -(exact + possible),
        -exact,
        bool(variants),
        not comparable_unit,
        price
        if comparable_unit
        and price
        and card["currency"] == "KZT"
        and card["price_type"] in (None, "fixed", "price", "arranged")
        else float("inf"),
        -card["first_seen"],
        card["id"],
    )


def assess(offer: dict, plan: dict) -> dict:
    """Return a provisional decision. Missing information is kept for review."""
    goal = _goal(plan)
    wanted, target = _target(goal)
    sources = _sources(offer)
    text = " ".join(t for _, t in sources)
    kind = wanted or _kind(text)
    facts, evidence, conflict = _extract(sources, kind)
    decision, reason, question = "match", "Текст соответствует запросу", ""
    if facts.get("condition") == "working" and _contains(
        text,
        r"\b(?:не\s+(?:провер|протестирован)\w*|not\s+tested|без\s+проверк\w*|предположительно|вроде|не\s+знаю|не\s+уверен\w*|untested)\b|\bрабоч\w*\s*\?",
    ):
        facts["condition"] = "unknown"
    if not text.strip():
        decision, reason, question = (
            "check",
            "Нет текста для проверки",
            "Что именно продаётся?",
        )
    elif (
        _contains(text, _NEGATIVE)
        or _contains(sources[0][1], r"^(?:срочно\s+)?нуж(?:на|ен|ны|но)\b")
    ) and not _contains(text, _SALE):
        decision, reason = "exclude", "Объявление о покупке"
    elif facts.get("condition") == "faulty":
        decision, reason = "exclude", "Продавец указывает неисправность"
    elif (
        wanted == "ram"
        and target.get("ddr")
        and facts.get("ddr")
        and facts["ddr"] != target["ddr"]
    ):
        if {target["ddr"], facts["ddr"]} == {"DDR3", "DDR3L"}:
            decision, reason, question = (
                "check",
                "DDR3 и DDR3L требуют проверки совместимости",
                "Какое напряжение поддерживает модуль?",
            )
        else:
            decision, reason = "exclude", "Не совпадает поколение памяти"
    elif wanted == "ram" and _contains(
        text,
        r"\b(?:отдельно\s+не\s+прода\w*|не\s+прода\w*\s+отдельно|не\s+по\s+частям)\b",
    ):
        decision, reason, question = (
            "check",
            "Продажа по частям исключена",
            "Что входит в указанную цену?",
        )
    elif wanted == "ram" and _contains(
        text,
        r"\b(?:озу|оперативк\w*|(?:оперативн\w*\s+)?память|планк\w*|жедел\s+жад\w*)\s+(?:прода\w*\s+)?(?:отдельно|бөлек)\b|\bотдельно\s+(?:продам\s+)?(?:озу|оперативк\w*|память)\b",
    ):
        decision, reason, question = (
            "check",
            "Память предлагается отдельно от комплекта",
            "Какая полная цена за память и можно ли её проверить?",
        )
    elif wanted and _accessory(sources[0][1], wanted):
        decision, reason = "exclude", "Продаётся другой товар или аксессуар"
    elif wanted == "ram" and _contains(text, _NO_RAM):
        decision, reason = "exclude", "Память не входит в комплект"
    elif wanted == "ram" and (
        other := _other_product(normalize(offer.get("title") or ""), text)
    ):
        decision, reason = "exclude", other
    elif wanted == "ram" and _contains(
        sources[0][1],
        r"^(?:продам\s+)?(?:игровой\s+)?(?:системн\w*\s+блок|пк|компьютер|ноутбук|сервер|смартфон|телефон|процессор)\b",
    ):
        decision, reason, question = (
            "check",
            "Возможно, память продаётся в составе устройства",
            "Память продаётся отдельно и по какой цене?",
        )
    elif facts.get("layout") == "ambiguous":
        decision, reason, question = (
            "check",
            "Неясен порядок чисел в записи комплекта",
            "Сколько планок и какой объём каждой?",
        )
    elif conflict:
        decision, reason = (
            "check",
            "Характеристики в объявлении противоречат друг другу",
        )
        question = _question(k for k in evidence if facts.get(k) is None)
    elif (
        wanted
        and not _contains(text, _KINDS[wanted])
        and _kind(text) != wanted
        and not (
            wanted == "camera" and facts.get("lens") is not None and facts.get("brand")
        )
    ):
        decision, reason, question = (
            "check",
            "Тип товара не подтверждён",
            "Что входит в продажу?",
        )
    else:
        for key in (
            "ddr",
            "speed",
            "form_factor",
            "ecc",
            "modules",
            "module_gb",
            "total_gb",
            "brand",
            "size",
            "camera_type",
            "lens",
            "lens_range",
            "speaker_type",
            "speaker_count",
            "model",
        ):
            if target.get(key) is None or _compatible(key, target[key], facts.get(key)):
                continue
            if key in facts:
                decision, reason = (
                    "exclude",
                    f"Не совпадает характеристика «{_LABELS[key]}»",
                )
                break
            decision, reason, question = (
                "check",
                f"Не подтверждена характеристика «{_LABELS[key]}»",
                _question([key]),
            )
            break
        if (
            decision == "match"
            and kind == "ram"
            and (target.get("modules") or 0) > 1
            and facts.get("price_unit") == "piece"
        ):
            decision, reason, question = (
                "check",
                "Цена за одну планку",
                "Какова полная цена комплекта?",
            )
        if decision == "match" and wanted == "camera" and facts.get("lens") is None:
            decision, reason, question = (
                "check",
                "Комплектация камеры не указана",
                "Есть объектив в комплекте?",
            )
        if (
            decision == "match"
            and wanted == "speakers"
            and (not facts.get("speaker_type") or not facts.get("speaker_count"))
        ):
            decision, reason, question = (
                "check",
                "Тип или количество колонок не указаны",
                "Колонки активные или пассивные, сколько их?",
            )
        if (
            decision == "match"
            and wanted == "speakers"
            and facts.get("speaker_type") == "passive"
        ):
            reason += ". Для пассивных колонок потребуется усилитель"
        if (
            decision == "match"
            and kind == "ram"
            and (plan.get("mode") == "resale" or target.get("condition") == "working")
            and facts.get("condition") != "working"
        ):
            decision, reason, question = (
                "check",
                "Исправность не подтверждена",
                "Все планки проверены и работают?",
            )
        if (
            decision == "match"
            and wanted == "shirt"
            and _contains(goal, r"\b(?:оригинал\w*|original|түпнұсқа\w*)\b")
        ):
            decision, reason, question = (
                "check",
                "Подлинность требует проверки",
                "Есть фото бирок и подтверждение подлинности?",
            )
        if decision == "match" and not wanted:
            # Generic queries have no category-specific rules. Require a meaningful shared term.
            stop = {
                "для",
                "себя",
                "найди",
                "купить",
                "алматы",
                "продам",
                "более",
                "the",
                "for",
                "find",
                "in",
                "a",
                "of",
            }
            tokens = [w for w in _WORD.findall(goal) if len(w) >= 3 and w not in stop]
            words = _WORD.findall(text)
            numbers = set(re.findall(r"\b\d+\b", goal))
            if not numbers.issubset(re.findall(r"\b\d+\b", text)):
                decision, reason, question = (
                    "check",
                    "Числовые характеристики запроса не подтверждены",
                    "Уточните модель и характеристики товара.",
                )
            elif not tokens or not any(_near(a, b) for a in tokens for b in words):
                decision, reason, question = (
                    "check",
                    "Совпадение с запросом не подтверждено",
                    "Это искомый товар?",
                )
        if decision == "match" and facts.get("condition") == "working":
            reason += ". Исправность заявлена продавцом"
    if (
        decision == "match"
        and offer.get("price")
        and offer.get("currency") == "KZT"
        and facts.get("price_unit") not in (None, "unknown")
    ):
        for mention in price_mentions(offer):
            quote = mention["quote"]
            amount = int("".join(c for c in quote if c.isdecimal()))
            if quote.casefold().endswith("тыс"):
                amount *= 1000
            if amount != offer["price"]:
                decision, reason, question = (
                    "check",
                    "В тексте есть другая сумма",
                    "Какая итоговая цена и что в неё входит?",
                )
                break
    if (
        decision == "check"
        and wanted == "ram"
        and (target.get("modules") or 0) > 1
        and facts.get("price_unit") == "unknown"
    ):
        question += " Какая цена за весь комплект?"
    if (
        decision != "exclude"
        and plan.get("mode") == "resale"
        and offer.get("city")
        and not _almaty(offer["city"])
    ):
        decision, reason, question = (
            "exclude",
            "Для перепродажи рассматривается только Алматы",
            "",
        )
    return {
        "decision": decision,
        "reason": reason,
        "facts": facts,
        "evidence": evidence,
        "question": question,
        "unit": facts.get("price_unit") or "unknown",
        "conflict": conflict,
    }


def apply_location(analysis, offer, plan):
    """Apply the same location policy to reviewed results and worker events."""
    city = offer["city_id"]
    if city is None and plan["mode"] == "personal":
        if analysis["decision"] == "match":
            analysis.update(
                decision="check",
                reason="Город не указан",
                question="Где находится товар?",
            )
    elif city != 1 and not plan["other_cities"]:
        analysis.update(decision="exclude", reason="Алматы не подтверждён", question="")


def _almaty(city: object) -> bool:
    return isinstance(city, str) and normalize(city).strip() in {
        "алматы",
        "алма ата",
        "almaty",
        "almaty city",
        "алматы қаласы",
    }


UNAVAILABLE = {"removed", "inactive", "unavailable", "deleted", "disabled", "expired"}


def market_price(offer: dict) -> float | None:
    price = offer.get("price")
    if (
        isinstance(price, bool)
        or not isinstance(price, (int, float))
        or not 0 < price < float("inf")
        or str(offer.get("currency") or "").upper() not in {"KZT", "₸"}
    ):
        return None
    text = " ".join(str(offer.get(k) or "") for k in ("title", "description"))
    if _contains(
        text, r"(?:\bв\s+месяц\b|/\s*мес\b|\bайына\b|\bper month\b|\bтолько обмен\b)"
    ):
        return None
    price_type = str(offer.get("price_type") or "").casefold()
    if any(
        term in price_type
        for term in (
            "exchange",
            "обмен",
            "monthly",
            "month",
            "месяц",
            "installment",
            "free",
        )
    ):
        return None
    return price


def _amount(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value < float("inf")
    )


def _analysis(offer: dict, plan: dict) -> dict:
    result = offer.get("analysis")
    return (
        result
        if isinstance(result, dict) and isinstance(result.get("facts"), dict)
        else assess(offer, plan)
    )


def quote(target: dict, pool: Iterable[dict], plan: dict) -> dict:
    """Compare observed full asking prices. Missing facts never become exact matches.

    `bargain` is a hypothetical percentage reduction in purchase price. Shipping
    and costs are amounts in KZT. A resale basis must be supplied to show profit.
    """
    now = int(time.time())
    result = {
        "count": 0,
        "examples": [],
        "median": None,
        "range": None,
        "discount_pct": None,
        "reason": "",
        "calculated_at": now,
        "criteria": "",
        "warnings": [],
        "shipping_limit": None,
        "break_even_resale": None,
        "break_even_purchase": None,
        "max_purchase": None,
        "profit": None,
        "bargain_profit": None,
        "net_savings": None,
    }
    analysis = _analysis(target, plan)
    facts = analysis["facts"]
    kind = facts.get("kind", "generic")
    required = {
        "ram": ("ddr", "modules", "module_gb", "price_unit"),
        "camera": ("brand", "model", "lens"),
        "speakers": ("brand", "model", "speaker_type", "speaker_count"),
        "shirt": ("brand", "size"),
    }.get(kind, ("model",))
    # Compare all known material characteristics, including condition and ECC.
    comparable = set(required) | {"condition", "brand", "model"}
    if kind == "ram":
        comparable.update(("form_factor", "ecc", "total_gb", "speed"))
    elif kind == "camera":
        comparable.update(("camera_type", "lens_range"))
    result["criteria"] = ", ".join(sorted(comparable))
    if (
        analysis.get("decision") != "match"
        or target.get("pending_detail")
        or target.get("status") in UNAVAILABLE
        or (
            target.get("last_seen") is not None
            and now - target["last_seen"] > 90 * 86400
        )
        or target.get("review_state") == "stale"
        or target.get("duplicate_of") is not None
    ):
        result["reason"] = "Исключено, дубликат или требуется повторный разбор"
        return result
    if (
        kind == "ram"
        and facts.get("modules") not in (None, 1)
        and facts.get("price_unit") == "piece"
    ):
        result["reason"] = "Цена за одну планку, нужна стоимость комплекта"
        return result
    if analysis.get("unit") in (None, "unknown", ""):
        result["reason"] = "Нужно уточнить единицу продажи"
        return result
    if analysis.get("conflict") or any(
        facts.get(k) in (None, "unknown", "") for k in required
    ):
        result["reason"] = (
            "Недостаточно непротиворечивых характеристик для точного сравнения"
        )
        return result
    if plan.get("mode") == "resale" and not _almaty(target.get("city")):
        result["reason"] = "Для перепродажи требуется подтверждённый город Алматы"
        return result
    target_price = market_price(target)
    if target_price is None:
        result["reason"] = "Неизвестна полная положительная цена в KZT"
        return result

    if plan.get("mode") == "resale":
        resale = plan.get("resale_price")
        costs = plan.get("costs", 0)
        shipping = plan.get("shipping")
        if _amount(costs) and (shipping is None or _amount(shipping)):
            known_cost = costs + (shipping or 0)
            result["break_even_resale"] = round(target_price + known_cost, 2)
            if shipping is None:
                result["warnings"].append("Доставка неизвестна и не включена в расчёт")
            if (
                _amount(resale)
                and resale > 0
                and str(plan.get("resale_basis") or "").strip()
            ):
                result["break_even_purchase"] = round(resale - known_cost, 2)
                result["max_purchase"] = round(
                    resale - known_cost - plan.get("minimum_profit", 0), 2
                )
                result["profit"] = round(resale - target_price - known_cost, 2)
                bargain = plan.get("bargain", 0)
                if _amount(bargain) and 0 < bargain <= 100:
                    result["bargain_profit"] = round(
                        resale - target_price * (1 - bargain / 100) - known_cost, 2
                    )
    if kind == "camera" and facts.get("lens"):
        result["warnings"].append("Проверьте одинаковую модель и состояние объективов")
    if facts.get("condition") in (None, "unknown", ""):
        result["warnings"].append(
            "Состояние не подтверждено, сопоставимость ограничена"
        )
    if result["break_even_resale"] is not None:
        result["assumptions"] = {
            k: plan.get(k)
            for k in (
                "resale_price",
                "resale_basis",
                "costs",
                "shipping",
                "bargain",
                "minimum_profit",
            )
            if k in plan
        }
    examples = []
    sellers = {}
    seen_ids = set()
    target_id = target.get("id")
    for offer in pool:
        offer_id = offer.get("id")
        if (
            offer_id is None
            or offer_id == target_id
            or offer_id in seen_ids
            or offer.get("duplicate_of") is not None
            or offer.get("review_state") == "stale"
            or offer.get("pending_detail")
            or not _almaty(offer.get("city"))
        ):
            continue
        seen_ids.add(offer_id)
        if offer.get("status") in UNAVAILABLE:
            continue
        last_seen = offer.get("last_seen")
        if isinstance(last_seen, (int, float)) and now - last_seen > 90 * 86400:
            continue
        price = market_price(offer)
        if price is None:
            continue
        other = _analysis(offer, plan)
        other_facts = other.get("facts") or {}
        if (
            other.get("conflict")
            or other.get("unit") != analysis.get("unit")
            or other.get("decision") != "match"
            or other_facts.get("kind", "generic") != kind
            or any(other_facts.get(k) != facts.get(k) for k in comparable)
        ):
            continue
        seller = offer.get("seller_id")
        if seller is not None and seller == target.get("seller_id"):
            continue
        example = {
            "id": offer_id,
            "url": offer.get("url"),
            "city": offer.get("city"),
            "price": price,
        }
        if seller is None:
            examples.append(example)
        elif seller not in sellers or price < sellers[seller]["price"]:
            sellers[seller] = example
    examples.extend(sellers.values())
    examples.sort(key=lambda e: (e["price"], str(e["id"])))
    if len(examples) > len(sellers):
        result["warnings"].append(
            "Не у всех аналогов известен продавец, независимость не подтверждена"
        )
    result["examples"] = examples
    result["count"] = len(examples)
    if not examples:
        result["reason"] = "Нет независимых сопоставимых предложений"
        return result
    prices = [e["price"] for e in examples]
    midpoint = median(prices)
    result["median"] = midpoint
    result["range"] = [prices[0], prices[-1]]
    if len(prices) < 3:
        result["reason"] = "Меньше трёх аналогов, процент скидки не рассчитан"
    else:
        result["discount_pct"] = round((midpoint - target_price) / midpoint * 100, 2)
        result["reason"] = "Сравнение с медианой цен предложений"
        if prices[-1] / prices[0] >= 2:
            result["warnings"].append("Большой разброс цен аналогов")
        if not _almaty(target.get("city")):
            result["shipping_limit"] = round(midpoint - target_price, 2)
            shipping = plan.get("shipping")
            costs = plan.get("costs", 0)
            result["shipping_limit_after_costs"] = round(
                midpoint - target_price - costs, 2
            )
            if _amount(shipping) and _amount(costs):
                result["net_savings"] = round(
                    midpoint - target_price - shipping - costs, 2
                )
    if not _almaty(target.get("city")) and plan.get("shipping") is not None:
        result["warnings"].append("Согласие продавца на доставку требует проверки")
    if not _almaty(target.get("city")) and plan.get("shipping") is None:
        result["warnings"].append("Доставка и согласие продавца требуют проверки")
    return result
