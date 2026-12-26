"""Provisional relevance decisions, necessary seller questions and display order."""

import re

from .evidence import (
    KINDS,
    NEGATIVE,
    NO_RAM,
    SALE,
    WORD,
    accessory,
    contains,
    extract,
    infer_kind,
    is_almaty,
    listing_sources,
    near,
    normalize,
    other_product,
    plan_goal,
    price_mentions,
    target_facts,
)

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
    goal = plan_goal(plan)
    wanted, target = target_facts(goal)
    sources = listing_sources(offer)
    text = " ".join(t for _, t in sources)
    kind = wanted or infer_kind(text)
    facts, evidence, conflict = extract(sources, kind)
    decision, reason, question = "match", "Текст соответствует запросу", ""
    if facts.get("condition") == "working" and contains(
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
        contains(text, NEGATIVE)
        or contains(sources[0][1], r"^(?:срочно\s+)?нуж(?:на|ен|ны|но)\b")
    ) and not contains(text, SALE):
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
    elif wanted == "ram" and contains(
        text,
        r"\b(?:отдельно\s+не\s+прода\w*|не\s+прода\w*\s+отдельно|не\s+по\s+частям)\b",
    ):
        decision, reason, question = (
            "check",
            "Продажа по частям исключена",
            "Что входит в указанную цену?",
        )
    elif wanted == "ram" and contains(
        text,
        r"\b(?:озу|оперативк\w*|(?:оперативн\w*\s+)?память|планк\w*|жедел\s+жад\w*)\s+(?:прода\w*\s+)?(?:отдельно|бөлек)\b|\bотдельно\s+(?:продам\s+)?(?:озу|оперативк\w*|память)\b",
    ):
        decision, reason, question = (
            "check",
            "Память предлагается отдельно от комплекта",
            "Какая полная цена за память и можно ли её проверить?",
        )
    elif wanted and accessory(sources[0][1], wanted):
        decision, reason = "exclude", "Продаётся другой товар или аксессуар"
    elif wanted == "ram" and contains(text, NO_RAM):
        decision, reason = "exclude", "Память не входит в комплект"
    elif wanted == "ram" and (
        other := other_product(normalize(offer.get("title") or ""), text)
    ):
        decision, reason = "exclude", other
    elif wanted == "ram" and contains(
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
        and not contains(text, KINDS[wanted])
        and infer_kind(text) != wanted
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
            and contains(goal, r"\b(?:оригинал\w*|original|түпнұсқа\w*)\b")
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
            tokens = [w for w in WORD.findall(goal) if len(w) >= 3 and w not in stop]
            words = WORD.findall(text)
            numbers = set(re.findall(r"\b\d+\b", goal))
            if not numbers.issubset(re.findall(r"\b\d+\b", text)):
                decision, reason, question = (
                    "check",
                    "Числовые характеристики запроса не подтверждены",
                    "Уточните модель и характеристики товара.",
                )
            elif not tokens or not any(near(a, b) for a in tokens for b in words):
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
        and not is_almaty(offer["city"])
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
