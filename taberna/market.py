"""Local, provisional offer analysis and comparable-price calculations.

All evidence comes from the offer. Seller claims are never independently verified.
"""

from __future__ import annotations

import re
import time
import unicodedata
from difflib import SequenceMatcher
from statistics import median

# Only fold confusable Cyrillic inside mixed-script tokens, preserving ordinary words.
_LOOKALIKES = str.maketrans("авекмнорстух", "abekmhopctyx")
_WORD = re.compile(r"[\w]+", re.UNICODE)


def normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("ё", "е")

    def fold(match):
        word = match.group()
        if re.search(r"[a-z]", word) and re.search(r"[а-я]", word):
            return word.translate(_LOOKALIKES)
        return word

    return _WORD.sub(fold, text)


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
    "ram": r"\b(?:оператив\w*|озу|жедел\s+жад\w*|оперативка|ram|memory|ddr[\s-]*[2345]|ддр[\s-]*[2345])\b",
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
_NEGATIVE = r"\b(?:куплю|покупаю|ищу|нужна|нужен|сатып\s+аламын|сатып\s+аламыз|want\s+to\s+buy|wanted|wtb)\b"
_SALE = r"\b(?:прода\w*|продам|сатамын|сатам|сатылады|сату|sell\w*|sale|selling)\b"
_FAULT = r"\b(?:не\s+(?:работа\w*|рабоч\w*)|нерабоч\w*|неисправ\w*|сломан\w*|битая|битые|брак\w*|под\s+ремонт|жұмыс\s+істемей\w*|жарамсыз|сынған|broken|faulty|defective|not\s+working)\b"
_WORK = r"\b(?:рабоч(?:ий|ая|ее|ие)(?!\s+(?:станци|компьютер|сборк|процесс|частот|мест))|работа(?:ет|ют|ющие)|исправн\w*|без\s+дефект\w*|жұмыс\s+істей\w*|жұмыс\s+істейді|жарамды|working|works|tested|functional)\b"
_NO_RAM = r"\b(?:памят\w*\s+(?:в\s+комплект\w*\s+)?не\s+(?:входит|включена|прилагается)|без\s+(?:оператив\w*\s+)?памят\w*|no\s+ram|ram\s+not\s+included)\b"
_PRICE_KIT = r"\b(?:за\s+(?:весь\s+)?(?:комплект\w*|обе\w*|все\w*|пару|две\s+планк\w*)|бағасы\s+екеуіне|екеуіне|жиынтыққа|for\s+(?:the\s+)?(?:kit|pair|both)|per\s+kit)\b"
_PRICE_PIECE = r"\b(?:за\s+(?:одну\s+)?(?:планк\w*|штук\w*|1\s*шт|единиц\w*|колонк\w*)|за\s+1|біреуіне|бір\s+дана|данасы|per\s+(?:stick|piece|unit|speaker)|each)\b"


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


def _fields(source: str, text: str) -> list[tuple[str, object, str]]:
    out: list[tuple[str, object, str]] = []

    def add(key, value, quote):
        out.append((key, value, quote))

    for m in re.finditer(r"\b(?:ddr|ддр)[\s-]*([2345])\b", text):
        add("ddr", "DDR" + m[1], m.group())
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
    for m in dimensions:
        n, size = int(m[1]), int(m[2])
        add("modules", n, m.group())
        add("module_gb", size, m.group())
        add("total_gb", n * size, m.group())
    for m in re.finditer(
        r"\b(?:две|два|екі|two|2)\s+(?:планк\w*|модул\w*|модуль\w*|sticks?|modules?|дана)\b",
        text,
    ):
        add("modules", 2, m.group())
    if not dimensions:
        for m in re.finditer(r"\b(\d{1,4})\s*(?:гб|gb|гбайт)\b", text):
            add("total_gb", int(m[1]), m.group())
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
        "Kingston": r"\b(?:kingston|кингстон)\b",
        "Crucial": r"\b(?:crucial|крушиал)\b",
        "Samsung": r"\b(?:samsung|самсунг)\b",
        "Corsair": r"\b(?:corsair|корсар)\b",
        "Hynix": r"\b(?:hynix|хайникс)\b",
    }.items():
        for m in re.finditer(pattern, text):
            add("brand", brand, m.group())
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
    # Alphanumeric model identifiers are compared exactly.
    for m in re.finditer(
        r"\b(?:[a-z]{1,5}\d{1,5}[a-z]{0,4}|\d{2,5}[a-z]{1,4})(?:\s+(?:ii|iii|iv|vi|vii|viii|ix|v))?\b",
        text,
    ):
        if not re.fullmatch(
            r"(?:ddr|ддр|usb|pc|sodimm)\d+|\d+(?:gb|tb|mhz|hz|mm|kg|cm)", m.group()
        ):
            add("model", m.group().upper(), m.group())
    return out


def _extract(
    sources: list[tuple[str, str]], kind: str | None
) -> tuple[dict, dict, bool]:
    evidence: dict[str, list] = {}
    for source, text in sources:
        for key, value, quote in _fields(source, text):
            # Restrict specialized fields to relevant item types.
            if (
                key
                in (
                    "ddr",
                    "speed",
                    "form_factor",
                    "ecc",
                    "modules",
                    "module_gb",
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


def assess(offer: dict, plan: dict) -> dict:
    """Return a provisional decision. Missing information is kept for review."""
    goal = " ".join(str(plan.get(k) or "") for k in ("goal", "criteria"))
    if not _kind(normalize(goal)):
        goal += " " + " ".join(str(q) for q in (plan.get("queries") or []))
    goal = normalize(goal)
    wanted = _kind(goal)
    sources = _sources(offer)
    text = " ".join(t for _, t in sources)
    kind = wanted or _kind(text)
    facts, evidence, conflict = _extract(sources, kind)
    target, _, _ = _extract([("plan", goal)], wanted)
    decision, reason, question = "match", "Текст соответствует запросу", ""
    if facts.get("condition") == "working" and _contains(
        text,
        r"\b(?:не\s+провер\w+|без\s+проверк\w*|предположительно|вроде|не\s+знаю|не\s+уверен\w*|untested)\b|\bрабоч\w*\s*\?",
    ):
        facts["condition"] = "unknown"
    if not text.strip():
        decision, reason, question = (
            "check",
            "Нет текста для проверки",
            "Что именно продаётся?",
        )
    elif _contains(text, _NEGATIVE) and not _contains(text, _SALE):
        decision, reason = "exclude", "Объявление о покупке"
    elif wanted and _accessory(sources[0][1], wanted):
        decision, reason = "exclude", "Продаётся другой товар или аксессуар"
    elif wanted == "ram" and _contains(text, _NO_RAM):
        decision, reason = "exclude", "Память не входит в комплект"
    elif wanted == "ram" and _contains(
        sources[0][1],
        r"^(?:продам\s+)?(?:системн\w*\s+блок|пк|компьютер|ноутбук|сервер|смартфон|телефон|процессор)\b",
    ):
        decision, reason, question = (
            "check",
            "Возможно, память продаётся в составе устройства",
            "Память продаётся отдельно и по какой цене?",
        )
    elif facts.get("condition") == "faulty":
        decision, reason = "exclude", "Продавец указывает неисправность"
    elif (
        wanted == "ram"
        and target.get("ddr")
        and facts.get("ddr")
        and facts["ddr"] != target["ddr"]
    ):
        decision, reason = "exclude", "Не совпадает характеристика ddr"
    elif conflict:
        decision, reason = (
            "check",
            "Характеристики в объявлении противоречат друг другу",
        )
        question = "Уточните противоречивые характеристики: " + ", ".join(
            k for k in evidence if facts.get(k) is None
        )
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
            if (
                key in target
                and target[key] is not None
                and key in facts
                and facts[key] != target[key]
            ):
                decision, reason = "exclude", f"Не совпадает характеристика {key}"
                break
            if key in target and target[key] is not None and key not in facts:
                decision, reason, question = (
                    "check",
                    f"Не подтверждена характеристика {key}",
                    f"Уточните {key}.",
                )
                break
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


def quote(target: dict, pool: list[dict], plan: dict) -> dict:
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
        if (
            _amount(resale)
            and resale > 0
            and str(plan.get("resale_basis") or "").strip()
        ):
            if _amount(costs) and (shipping is None or _amount(shipping)):
                known_cost = costs + (shipping or 0)
                result["profit"] = round(resale - target_price - known_cost, 2)
                bargain = plan.get("bargain", 0)
                if _amount(bargain) and 0 < bargain <= 100:
                    result["bargain_profit"] = round(
                        resale - target_price * (1 - bargain / 100) - known_cost, 2
                    )
                if shipping is None:
                    result["warnings"].append(
                        "Доставка неизвестна и не включена в прибыль"
                    )
    if kind == "camera" and facts.get("lens"):
        result["warnings"].append("Проверьте одинаковую модель и состояние объективов")
    if facts.get("condition") in (None, "unknown", ""):
        result["warnings"].append(
            "Состояние не подтверждено, сопоставимость ограничена"
        )
    if plan.get("mode") == "resale" and result["profit"] is not None:
        result["assumptions"] = {
            k: plan.get(k)
            for k in ("resale_price", "resale_basis", "costs", "shipping", "bargain")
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
