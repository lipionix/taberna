"""Extract normalized facts and source quotes without making purchase decisions."""

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

# Only fold confusable Cyrillic inside mixed-script tokens, preserving ordinary words.
_LOOKALIKES = str.maketrans("авекмнорстух", "abekmhopctyx")
WORD = re.compile(r"[\w]+", re.UNICODE)
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-я])\w+")


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("ё", "е")

    return _MIXED.sub(lambda m: m.group().translate(_LOOKALIKES), text)


def near(a: str, b: str) -> bool:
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


def contains(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def listing_sources(offer: dict) -> list[tuple[str, str]]:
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


KINDS = {
    "ram": r"\b(?:оператив(?:н\w*|к\w*|а)?|озу|жедел\s+жад\w*|оперативка|ram|memory|(?:ddr|ддр)[\s-]*(?:[12345]|3l))\b",
    "shirt": r"\b(?:рубаш\w*|жейде\w*|көйлек\w*|shirt\w*|рубашка)\b",
    "camera": r"\b(?:камер\w*|фотоаппарат\w*|фотик\w*|фотоаппарат\w*|камера\w*|camera\w*|фотокамера\w*)\b",
    "speakers": r"\b(?:колонк\w*|акустик\w*|динамик\w*|дыбыс\s+зорайтқыш\w*|зорайтқыш\w*|speakers?|loudspeakers?)\b",
}
_ACCESSORY = {
    "ram": r"\b(?:материнк\w*|материнск\w*\s+плат\w*|motherboard\w*|плат[аы]\s+системн\w*|аналық\s+плата\w*)\b",
    "shirt": r"\b(?:пуговиц\w*|вешалк\w*|ткань|fabric|shirt\s+buttons?|түйме\w*|мата)\b",
    "camera": r"\b(?:чехол\w*|сумк\w*|об[ъь]ектив\w*|крышк\w*|зарядк\w*|адаптер\w*|переходник\w*|клетк\w*|кулер\w*|риг|rig|cage|cooler|adapter|lens|case|battery)\s+(?:для|к|for|на)\b|\b(?:об[ъь]ектив\w*|чехол|сумка|клетк\w*|кулер\w*|адаптер\w*|lens|camera case|қап|объективтер|playstation|ps[45]|плейстейшн|телевизор\w*|блок\w*\s+питания|зарядк\w*)\b",
    "speakers": r"\b(?:стойк\w*|кронштейн\w*|кабел\w*|провод\w*|усилител\w*|speaker stands?|amplifier|cables?|күшейткіш\w*|сым\w*)\b",
}
NEGATIVE = r"\b(?:куплю|покупаю|ищу|сатып\s+аламын|сатып\s+аламыз|want\s+to\s+buy|wanted|wtb)\b"
SALE = r"\b(?:прода\w*|продам|сатамын|сатам|сатылады|сату|sell\w*|sale|selling)\b"
_FAULT = r"\b(?:не\s+(?:работа\w*|рабоч\w*)|нерабоч\w*|неисправ\w*|сломан\w*|битая|битые|брак\w*|под\s+ремонт|жұмыс\s+істемей\w*|жарамсыз|сынған|broken|faulty|defective|not\s+working)\b"
_WORK = r"\b(?:рабоч(?:ий|ая|ее|ие)(?!\s+(?:станци|компьютер|сборк|процесс|частот|мест))|работа(?:ет|ют|ющие)|исправн\w*|рабочем\s+состоянии|полностью\s+готов\w*\s+к\s+работе|(?:протестирован(?:а|ы|о)?|проверен(?:а|ы|о)?\s+в\s+(?:стресс[- ]?)?тестах)\s*,?\s*без\s+ошибок|без\s+дефект\w*|жұмыс\s+істей\w*|жұмыс\s+істейді|жарамды|working|works|tested without errors|functional)\b"
NO_RAM = r"\b(?:памят\w*\s+(?:в\s+комплект\w*\s+)?не\s+(?:входит|включена|прилагается)|без\s+(?:оператив\w*\s+)?памят\w*|no\s+ram|ram\s+not\s+included)\b"
_PRICE_KIT = r"\b(?:обе\s+(?:планки|плашки)\s+(?:отдам\s+)?за|за\s+(?:весь\s+)?(?:комплект\w*|обе\w*|все\w*|пару|(?:две|2)\s+планк\w*)|бағасы\s+екеуіне|екеуіне|жиынтыққа|for\s+(?:the\s+)?(?:kit|pair|both)|per\s+kit)\b"
_PRICE_PIECE = r"\b(?:за\s+(?:одну\s+)?(?:планк\w*|штук\w*|1\s*шт|единиц\w*|колонк\w*)|за\s+1|цена\s+(?:1\s*)?одной\s+планки|біреуіне|бір\s+дана|данасы|per\s+(?:stick|piece|unit|speaker)|each)\b"


def infer_kind(text: str) -> str | None:
    for kind, pattern in KINDS.items():
        if contains(text, pattern):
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
    for token in WORD.findall(text):
        for alias, kind in aliases.items():
            if near(token, alias):
                return kind
    return None


def _extract_ram_capacity(text: str, add) -> None:
    # Resolve explicit "32 GB (16 x 2)" before generic dimension extraction.
    bracket_kits = list(
        re.finditer(
            r"\b(\d{1,3})\s*(?:гб|gb|гбайт)\s*\(\s*(\d{1,3})\s*[xх×*]\s*([1-8])\s*\)",
            text,
        )
    )
    bracket_spans = [m.span() for m in bracket_kits]
    for m in bracket_kits:
        total, size, n = int(m[1]), int(m[2]), int(m[3])
        if size in (2, 4, 8, 16, 32, 64) and n * size == total:
            add("modules", n, m.group())
            add("module_gb", size, m.group())
            add("total_gb", total, m.group())
    dimensions = [
        m
        for m in re.finditer(
            r"\b([1-9]\d?)\s*[xх×*]\s*(\d{1,4})\s*(?:гб|gb|гбайт)?\b", text
        )
        if not any(s <= m.start() and m.end() <= e for s, e in bracket_spans)
    ]
    dimensions.extend(
        re.finditer(
            r"\b(2|4|8|две|два|четыре|восемь)\s+(?:планк\w*|плашк\w*|модул\w*)\s+по\s+(\d{1,3})\s*(?:гб|gb)\b",
            text,
        )
    )
    reverse = list(
        re.finditer(r"\b(\d{1,4})\s*(?:гб|gb)\s*[xх×*]\s*([1-9]\d?)\b", text)
    )
    if not dimensions and not reverse and not bracket_kits:
        for m in re.finditer(
            r"\b(\d{1,3})\s*(?:гб|gb|гбайт)\b(?=.{0,24}\b[xх×*]\s*([1-8])\b)",
            text,
        ):
            size, n = int(m[1]), int(m[2])
            if size in (2, 4, 8, 16, 32, 64):
                add("modules", n, m.group())
                add("module_gb", size, m.group())
                add("total_gb", n * size, m.group())
                reverse.append(m)
    words = {"две": 2, "два": 2, "четыре": 4, "восемь": 8}
    for m in dimensions + reverse:
        if m in reverse and m.group(0)[-1].isalpha():
            continue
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
    if not dimensions and not reverse and not bracket_kits:
        for m in re.finditer(r"\b(\d{1,4})\s*(?:гб|gb|гбайт)\b", text):
            ctx_before = text[max(0, m.start() - 16) : m.start()]
            ctx_after = text[m.end() : m.end() + 16]
            if re.search(
                r"\b(?:ssd|hdd|nvme|msata|m\.?2|sata|emmc|диск|накопитель)\s*$",
                ctx_before,
            ) or re.match(
                r"\s*(?:ssd|hdd|nvme|msata|m\.?2|sata|emmc|диск|накопитель)\b",
                ctx_after,
            ):
                continue
            field = (
                "module_gb"
                if re.match(r"\s*(?:за\s+)?(?:планк[ау]|модуль)\b", text[m.end() :])
                else "total_gb"
            )
            add(field, int(m[1]), m.group())


def _extract_ram_fields(text: str, add) -> None:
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
    _extract_ram_capacity(text, add)


_BRAND_PATTERNS = {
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
}


def _extract_condition_and_identity(text: str, kind: str | None, add) -> str:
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
    for m in re.finditer(_FAULT, text):
        add("condition", "faulty", m.group())
    clean = re.sub(_FAULT, " ", text)
    for m in re.finditer(_WORK, clean):
        add("condition", "working", m.group())
    for brand, pattern in _BRAND_PATTERNS.items():
        for m in re.finditer(pattern, text):
            add("brand", brand, m.group())
    # Alphanumeric model identifiers are compared exactly.
    sony_spans: list[tuple[int, int]] = []
    if kind == "camera":
        for canonical, pat in (
            (
                "A7 IV",
                r"\b(?:[aа]\s*7\s*(?:m\s*4|mark\s*(?:iv|4)|марк\s*(?:iv|4)|iv|4)|ilce[\s-]*7m4)\b",
            ),
            (
                "A7 III",
                r"\b(?:[aа]\s*7\s*(?:m\s*3|mark\s*(?:iii|3)|марк\s*(?:iii|3)|iii|3)|ilce[\s-]*7m3)\b",
            ),
            (
                "A7 II",
                r"\b(?:[aа]\s*7\s*(?:m\s*2|mark\s*(?:ii|2)|марк\s*(?:ii|2)|ii|2)|ilce[\s-]*7m2)\b",
            ),
            (
                "A7 V",
                r"\b(?:[aа]\s*7\s*(?:m\s*5|mark\s*(?:v|5)|марк\s*(?:v|5)|v|5)|ilce[\s-]*7m5)\b",
            ),
        ):
            for m in re.finditer(pat, text):
                sony_spans.append(m.span())
                add("model", canonical, m.group())
    for m in re.finditer(
        r"\b(?:[a-z]{1,5}\d{1,5}[a-z]{0,4}|\d{2,5}[a-z]{1,4})(?:\s+(?:ii|iii|iv|vi|vii|viii|ix|v))?\b",
        text,
    ):
        if any(s <= m.start() and m.end() <= e for s, e in sony_spans):
            continue
        token = m.group()
        if kind == "ram" and token in ("tm5", "anta777"):
            continue
        if kind == "camera" and re.fullmatch(
            r"f\d{1,2}|\d{2,3}p|s?log\d*|hlg\d*|fz\d{2,3}|fw\d{2}|nd\d{1,4}|p\d{2}|m[1-5]|\d{1,2}k|ilce|dg|dn",
            token,
        ):
            continue
        if not re.fullmatch(
            r"(?:ddr|ддр|usb|pc|sodimm|prime|memtest|cl)\d+|\d+(?:gb|tb|mhz|hz|mm|kg|cm|v)",
            token,
        ):
            add("model", token.upper(), token)
    return text


def _extract_category_fields(text: str, add) -> None:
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
        True: r"\b(?:с\s+об[ъь]ектив\w*|об[ъь]ектив\s+в\s+комплект\w*|with\s+(?:a\s+)?lens|kit\s+lens|объективпен)\b|\+\s*(?:sigma|tamron|sony\s+fe|fe\s+\d|gm\b|samyang|viltrox|zeiss|об[ъь]ектив\w*|lens|\d{2}\s*-\s*\d{2})",
        False: r"\b(?:без\s+об[ъь]ектив\w*|только\s+корпус|body\s+only|without\s+(?:a\s+)?lens|объективсіз|тушк[ау]|боди|body)(?!\s*(?:\+|с\s+об[ъь]ектив|with\s+lens))\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("lens", value, m.group())
    for m in re.finditer(
        r"(?<![\w.–—×xх-])(\d{1,3})(?:\s*[-–—]\s*(\d{1,3}))?(?:\s*(mm|мм))?\b", text
    ):
        lo = int(m[1])
        hi = int(m[2]) if m[2] else None
        if not (10 <= lo <= 800 and (hi is None or lo < hi <= 800)):
            continue
        if m[3] or (
            m[2] and re.search(r"(?:об[ъь]ектив\w*|lens|kit)\s*$", text[: m.start()])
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


def _fields(text: str, kind: str | None) -> list[tuple[str, object, str]]:
    out: list[tuple[str, object, str]] = []

    def add(key: str, value: object, quote: str) -> None:
        out.append((key, value, quote))

    _extract_ram_fields(text, add)
    for m in re.finditer(
        r"\b(?:прода(?:ется|ются)\s+(?:только\s+)?(?:парой|комплектом)|продается\s+(?:оригинальный\s+)?(?:парный\s+)?комплект\s+оперативной\s+памяти)\b",
        text,
    ):
        add("price_unit", "kit", m.group())
    for m in re.finditer(_PRICE_KIT, text):
        add("price_unit", "kit", m.group())
    for m in re.finditer(_PRICE_PIECE, text):
        add("price_unit", "piece", m.group())
    text = _extract_condition_and_identity(text, kind, add)
    if kind in ("shirt", "camera", "speakers"):
        _extract_category_fields(text, add)
    return out


# Structured OLX attributes and short titles recur between pages and plans.
_short_fields = lru_cache(maxsize=2048)(_fields)


def _finalize_facts(kind: str | None, evidence: dict[str, list]) -> tuple[dict, bool]:
    # Suppress bare "A7" when a specific Sony A7 generation is also extracted.
    if kind == "camera" and "model" in evidence:
        vals = {e["value"] for e in evidence["model"]}
        if "A7" in vals and any(
            isinstance(v, str) and v.startswith("A7 ") for v in vals
        ):
            evidence["model"] = [e for e in evidence["model"] if e["value"] != "A7"]
    facts: dict = {"kind": kind or "generic"}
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
    return facts, conflict


def extract(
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
    facts, conflict = _finalize_facts(kind, evidence)
    return facts, evidence, conflict


def accessory(title: str, wanted: str) -> bool:
    if contains(
        title,
        r"\b(?:камера\w*|фотоаппарат\w*|жейде\w*)\s+арналған\s+(?:қап\w*|түйме\w*)\b",
    ):
        return True
    accessory = re.search(_ACCESSORY[wanted], title, re.I)
    item = re.search(KINDS[wanted], title, re.I)
    return bool(accessory and (not item or accessory.start() < item.start()))


# A memory specification in an advertisement for a computer is not a sale
# of modules. Never use a category alone: standalone lots may be misfiled.
_DEVICE = (
    r"\b(?:ноутбук\w*|ультрабук\w*|моноблок\w*|неттоп\w*|сервер|системн\w*\s+блок|"
    r"пк|компь?ютер\w*|сборка|мфу|принтер\w*|автосканер\w*|телефон\w*|смартфон\w*|планшет\w*|телевизор\w*|"
    r"macbook\w*|imac|mac\s+mini|iphone|redmi|poco|поко|realme|ideapad|thinkpad|"
    r"matepad\w*|tab\s+s\d+|gpd\s+win|fortigate|"
    r"laptop|desktop|gaming\s+pc|жүйелік\s+блок)\b"
)
_COMPONENT = (
    r"\b(?:видеокарт\w*|процессор\w*|блок\w*\s+питания|адаптер\w*|кабел\w*|"
    r"кулер\w*|корпус\w*|вентилятор\w*|клавиатур\w*|зарядк\w*|радиатор\w*|"
    r"райзер\w*|сетев\w*\s+карт\w*|tp-link|fortigate|msata|nvme|m\.?2|xeon|x99|"
    r"sas|ssd|hdd|бесперебойн\w*|ups|охлаждение|rtx\s*\d+\w*|жестк\w*\s+диск\w*|geforce|ryzen|core\s+i[3579]|i[3579]-\d+\w*)\b"
)
_MODULE = r"\b(?:планк\w*|модул\w*\s+памят\w*|(?:so[\s-]*|lr|r|u)?dimm|pc[345]-\d+)\b"


def other_product(title: str, text: str) -> str | None:
    """Conservative negative evidence for searches for standalone RAM."""
    if contains(
        text,
        r"\b(?:по\s+частям|по\s+отдельности|по\s+комплектующим|разборк\w*|бөлек|parting\s+out)\b",
    ):
        return None
    memory = re.search(KINDS["ram"] + "|" + _MODULE, title)
    device = re.search(_DEVICE, title)
    prefix = title[: memory.start()] if memory else title
    system = contains(
        prefix,
        r"\b(?:i[3579][ -]?\d{4,5}\w*|1[0-4]\d{3}[kf]{1,2}|z[4567]90|b[4567]60|x[79]9|core\s+i\d|ryzen|xeon|rtx\s*\d*|gtx\s*\d*|экран|комп|intel|samsung\s+(?:tab|galaxy|a\s?\d+)|самсунг\s+а\s?\d+|honor|iqoo|zte|matepad\w*|gpd\s+win)\b",
    )
    if (
        memory
        and not system
        and (not device or memory.start() < device.start())
        and not contains(prefix, r"\b(?:ssd|hdd|ноут|amd)\b")
    ):
        return None
    if contains(
        title,
        r"\b(?:для|под|на)\s+(?:пк|компь?ютер\w*|сборка|мфу|принтер\w*|автосканер\w*|ноутбук\w*|сервер\w*)\b",
    ) and contains(text, KINDS["ram"]):
        return None
    if contains(
        text,
        r"\b(?:прода\w*|сатамын|отдельно|цена\s+за)\s+(?:(?:нов\w*|рабоч\w*|серверн\w*|комплект|\d+)\s+){0,2}(?:планк\w*|озу|оператив\w*|жедел\s+жад|ddr\d)\b",
    ) or contains(text, r"\b(?:озу|память|планк\w*|ddr\d)\b.{0,36}\bотдельно\b"):
        return None
    specs = sum(
        bool(re.search(p, text))
        for p in (
            r"\b(?:процессор|cpu|intel|ryzen|xeon|core\s+i\d|i[3579](?:[ -]?\d{4,5}\w*)?)\b",
            r"\b(?:ssd\w*|hdd\w*|накопитель|nvme|m\.?2|msata)\b",
            r"\b(?:gtx\s*\d+|rtx\s*\d+|видеокарта|geforce|видеокартасы|radeon)\b",
            r"\b(?:экран\w*|дисплей\w*|диагональ|аккумулятор\w*|камера|батарея|android|sim)\b",
        )
    )
    if (
        specs < 2
        and contains(text, _PRICE_KIT + "|" + _PRICE_PIECE)
        and contains(text, _MODULE)
    ):
        return None
    if memory and contains(prefix, r"\b(?:ssd|hdd)\b") and not (system or device):
        return None
    if contains(title, r"\b(?:процессор|видеокарт\w*)\b") and contains(
        text,
        r"\b(?:поменяю|обменяю|обмен)\s+на\s+(?:планк\w*|озу|оператив\w*|память|ddr\d)\b",
    ):
        return "Память нужна продавцу в обмен"
    if (
        not memory
        and contains(title, _COMPONENT)
        and not contains(text, KINDS["ram"] + "|" + _MODULE)
    ):
        return "Продаётся другая комплектующая"
    if (
        not memory
        and not contains(text, _MODULE)
        and contains(title, r"\b(?:установка\s+программ|компьютерн\w+\s+услуги)\b")
    ):
        return "Предлагается услуга"
    if (
        not memory
        and contains(text, r"\b(?:серверы|серверов|ноутбук|компьютер|смартфон)\b")
        and specs >= 1
        and not contains(text, _MODULE)
    ):
        return "Память упоминается в описании устройства"
    if device or specs >= 2 or (system and specs and not contains(title, _MODULE)):
        return "Продаётся устройство, отдельная продажа памяти не указана"
    return None


def plan_goal(plan: dict) -> str:
    goal = " ".join(str(plan.get(k) or "") for k in ("goal", "criteria"))
    if not infer_kind(normalize(goal)):
        queries = list(plan.get("queries") or [])
        queries.extend(q["query"] for q in plan.get("ranked", []))
        goal += " " + " ".join(queries)
    return normalize(goal)


@lru_cache(maxsize=32)
def target_facts(goal: str) -> tuple[str | None, dict]:
    wanted = infer_kind(goal)
    return wanted, extract([("plan", goal)], wanted)[0]


def requested_facts(plan: dict) -> dict:
    return target_facts(plan_goal(plan))[1].copy()


_PRICE_MENTION = re.compile(
    r"(?<![\d.,])(?:[1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3}){1,2}|[1-9]\d{0,8})[ \t]*(?:₸|тг\b|тенге\b|kzt\b|тыс\b)",
    re.I,
)


def price_mentions(offer):
    """Literal clues only. No inferred unit, currency conversion or price changes."""
    for source in ("title", "description"):
        for match in _PRICE_MENTION.finditer(offer.get(source) or ""):
            yield dict(source=source, quote=match.group())


def is_almaty(city: object) -> bool:
    return isinstance(city, str) and normalize(city).strip() in {
        "алматы",
        "алма ата",
        "almaty",
        "almaty city",
        "алматы қаласы",
    }
