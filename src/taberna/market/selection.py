"""Category-agnostic relevance decisions driven by universal signals and plan rules."""

import re

from .evidence import (
    NEGATIVE,
    RENTAL,
    SALE,
    WORD,
    contains,
    extract,
    has_other_price,
    is_home_city_offer,
    is_unknown_city,
    listing_sources,
    near,
    plan_goal,
    price_mentions,
    requested_facts,
)
from .profile import OLX_KZ_PROFILE, MarketProfile, category_id

GENERIC_STOP = {
    "для",
    "себя",
    "найди",
    "купить",
    "продам",
    "более",
    "the",
    "for",
    "find",
    "in",
    "a",
    "of",
}


def _question(keys) -> str:
    fields = list(keys)
    if len(fields) == 1:
        direct = {
            "price_unit": "Цена указана за одну единицу или за весь комплект?",
            "condition": "Товар исправен? Можно проверить при встрече?",
            "model": "Какая точная модель продаётся?",
        }
        if fields[0] in direct:
            return direct[fields[0]]
    names = ", ".join(fields)
    return f"Уточните, пожалуйста, характеристики товара ({names})."


def target_values(value: object) -> tuple[object, ...]:
    if value is None or value == "unknown":
        return ()
    if isinstance(value, (tuple, list, set, frozenset)):
        return tuple(v for v in value if v not in (None, "unknown"))
    return (value,)


def result_order(
    card: dict, target: dict, *, profile: MarketProfile = OLX_KZ_PROFILE
) -> tuple:
    facts = card["facts"]
    variants = card["variants"]
    exact = possible = 0
    incompatible = False
    if card["group"] == "check":
        for key, value in target.items():
            if key == "kind":
                continue
            expected = target_values(value)
            if not expected:
                continue
            actual = facts.get(key)
            if actual in expected:
                exact += 1
            elif any(v in variants.get(key, ()) for v in expected):
                possible += 1
            elif actual not in (None, "unknown"):
                incompatible = True
    from .pricing import sortable_price

    price = sortable_price(card, profile=profile)
    comparable_unit = card["unit"] not in ("", "unknown")
    return (
        ("match", "remote", "unpriced", "check", "exclude").index(card["group"]),
        -(card["comparison"].get("discount_pct") or 0),
        card["group"] == "check" and card.get("review_state") != "stale",
        incompatible,
        -(exact + possible),
        -exact,
        bool(variants),
        not comparable_unit,
        price if comparable_unit and price is not None else float("inf"),
        -card["first_seen"],
        card["id"],
    )


def _param_map(sources: list[tuple[str, str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for source, val in sources:
        if source.startswith("params."):
            out.setdefault(source.removeprefix("params."), []).append(val)
    return out


def _check_exclude_rules(
    cat_id: int | None,
    pmap: dict[str, list[str]],
    title: str,
    text: str,
    rules: dict,
) -> tuple[str, str, str] | None:
    exclude_cats = set(rules.get("exclude_categories") or ())
    if cat_id is not None and cat_id in exclude_cats:
        return ("exclude", f"Исключено правилом категории: {cat_id}", "")
    for pkey, pats in (rules.get("exclude_params") or {}).items():
        for val in pmap.get(pkey, ()):
            for pat in pats:
                if contains(val, pat):
                    return (
                        "exclude",
                        f"Исключено правилом параметра «{pkey}»: {pat}",
                        "",
                    )
    for pat in rules.get("exclude_title") or ():
        if contains(title, pat):
            return ("exclude", f"Исключено правилом заголовка: {pat}", "")
    for pat in rules.get("exclude_text") or ():
        if contains(text, pat):
            return ("exclude", f"Исключено правилом текста: {pat}", "")
    return None


def _check_require_rules(
    cat_id: int | None,
    pmap: dict[str, list[str]],
    text: str,
    rules: dict,
) -> tuple[str, str, str] | None:
    req_cats = set(rules.get("require_categories") or ())
    if req_cats and (cat_id is None or cat_id not in req_cats):
        return (
            "check",
            f"Категория {cat_id} не входит в целевые",
            "Проверьте, тот ли это тип товара.",
        )
    for pkey, pats in (rules.get("require_params") or {}).items():
        if not any(contains(val, pat) for val in pmap.get(pkey, ()) for pat in pats):
            return (
                "check",
                f"Не подтверждён параметр «{pkey}»",
                f"Уточните параметр «{pkey}».",
            )
    for pat in rules.get("require_text") or ():
        if not contains(text, pat):
            return (
                "check",
                f"Не подтверждено обязательное условие: {pat}",
                "Подтвердите, соответствует ли товар запросу?",
            )
    return None


def _intent(
    offer: dict,
    title: str,
    text: str,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[str, str, str] | None:
    sale = contains(text, SALE)
    exchange = profile.is_exchange(offer.get("price_type"))
    if exchange or (
        not offer.get("price") and contains(text, r"\bтолько\s+обмен\b") and not sale
    ):
        if (
            sale
            or offer.get("price")
            or any(price_mentions(offer))
            or not contains(text, r"\b(?:обмен\w*|меняю|айырбас\w*|exchange|swap)\b")
            or contains(text, r"\b(?:торг\w*|цена\s*[:–-]?\s*\d+|за\s+деньги)\b")
        ):
            return (
                "check",
                "Указан обмен, но возможна продажа",
                "Возможна покупка за деньги?",
            )
        return ("exclude", "Объявление об обмене", "")
    if (
        contains(title, NEGATIVE)
        or contains(title, r"^(?:срочно\s+)?нуж(?:на|ен|ны|но)\b")
    ) and not sale:
        if not contains(
            title,
            r"^\s*(?:срочно\s+)?(?:куплю|покупаю|сатып\s+аламын|сатып\s+аламыз|want\s+to\s+buy|wtb)\b",
        ):
            return ("check", "Неясно намерение продавца", "Это продажа товара?")
        return ("exclude", "Объявление о покупке", "")
    if contains(title, RENTAL) and not contains(title, SALE):
        if sale or contains(text, r"\bвыкуп\w*"):
            return ("check", "Возможен выкуп", "Какова полная цена выкупа?")
        if contains(title, r"\b(?:без|не)\s+(?:в\s+)?(?:аренд\w*|прокат\w*)"):
            return ("check", "Упоминание аренды", "Это продажа товара?")
        return ("exclude", "Аренда или прокат товара", "")
    return None


def _conflict_reason(conflict_keys: list[str], evidence: dict) -> str:
    if not conflict_keys:
        return "Характеристики в объявлении противоречат друг другу"
    parts = []
    for k in conflict_keys[:3]:
        vals = list(dict.fromkeys(str(e["value"]) for e in evidence.get(k, [])))
        shown = " / ".join(vals[:3])
        if len(vals) > 3:
            shown += "…"
        parts.append(f"{k} ({shown})" if shown else k)
    suffix = "…" if len(conflict_keys) > 3 else ""
    reason = f"Противоречие: {', '.join(parts)}{suffix}"
    return reason if len(reason) <= 100 else reason[:99] + "…"


def _check_rules(
    offer: dict,
    sources: list[tuple[str, str]],
    text: str,
    rules: dict | None,
    facts: dict,
    evidence: dict,
    conflict: bool,
    conflict_keys: list[str],
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[str, str, str] | None:
    if not text.strip():
        return ("check", "Нет текста для проверки", "Что именно продаётся?")
    title = sources[0][1] if sources and sources[0][0] == "title" else ""
    intent = _intent(offer, title, text, profile=profile)
    if intent and intent[0] == "exclude":
        return intent
    condition_evidence = evidence.get("condition", [])
    if facts.get("condition") == "faulty" and any(
        e["value"] == "faulty"
        and (e["source"] == "title" or e["source"].startswith("params."))
        for e in condition_evidence
    ):
        return ("exclude", "Продавец указывает неисправность", "")
    cat_id = category_id(offer)
    pmap = _param_map(sources) if rules else {}
    if rules:
        listing_text = " ".join(
            value for source, value in sources if source in ("title", "description")
        )
        excluded = _check_exclude_rules(cat_id, pmap, title, listing_text, rules)
        if excluded is not None:
            return excluded
    if intent:
        return intent
    if facts.get("condition") == "faulty":
        return (
            "check",
            "В описании упомянута неисправность",
            "Относится ли упоминание неисправности к самому товару?",
        )
    if any(e["value"] == "possible_fault" for e in condition_evidence):
        return (
            "check",
            "Упоминание возможного дефекта",
            "К чему относится упоминание неисправности?",
        )
    if not contains(text, SALE) and any(
        source == "description" and contains(value, NEGATIVE)
        for source, value in sources
    ):
        return (
            "check",
            "В описании упомянута покупка или поиск",
            "Это продажа товара?",
        )
    if conflict:
        return (
            "check",
            _conflict_reason(conflict_keys, evidence),
            _question(conflict_keys),
        )
    if rules:
        return _check_require_rules(cat_id, pmap, text, rules)
    return None


_BYTE_UNITS = str.maketrans("гмтб", "gmtb")


def _join_units(text: str) -> str:
    return re.sub(
        r"\b(\d+)\s*(гб|мб|тб|gb|mb|tb)\b",
        lambda m: m[1] + m[2].translate(_BYTE_UNITS),
        text,
    )


def _is_decisive_mismatch(
    key: str,
    actual: object,
    expected: tuple,
    sources: set[str],
    rules: dict | None,
    required_rule_keys: set[str],
    mismatches: set[str],
) -> bool:
    inferred = key == "model" and not any(
        rule["key"] == key for rule in (rules or {}).get("extract", [])
    )
    if inferred:
        # Different numbers in one explicit series (e.g. T14 vs T15).
        return (
            "title" in sources
            and isinstance(actual, str)
            and any(
                isinstance(exp, str)
                and (series := re.fullmatch(r"([A-Z]+)\d+", exp))
                and re.fullmatch(series[1] + r"\d+", actual)
                for exp in expected
            )
        )
    return (rules is None or key in required_rule_keys) and (
        sources != {"description"} or len(mismatches) > 1
    )


def _match_target(
    target: dict,
    facts: dict,
    evidence: dict,
    rules: dict | None,
    goal: str,
    text: str,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[str, str, str]:
    required_rule_keys = {
        r["key"] for r in ((rules or {}).get("extract") or ()) if r.get("required")
    }
    compare_keys = set((rules or {}).get("compare_keys") or ()) | required_rule_keys
    # When rules are supplied, the host AI explicitly controls required/compare keys.
    keys = (
        compare_keys
        if rules is not None
        else {
            k
            for k, v in target.items()
            if k not in ("kind", "price_unit", "condition") and v is not None
        }
    )
    # Multiple contradictory required fields still identify a different configuration.
    mismatches = {
        key
        for key in required_rule_keys
        if (expected := target_values(target.get(key)))
        and facts.get(key) not in (None, "unknown", *expected)
    }
    uncertain = []
    soft_mismatch: list[str] = []
    for key in sorted(keys):
        expected = target_values(target.get(key))
        actual = facts.get(key)
        if expected:
            if actual in expected:
                continue
            if actual not in (None, "unknown"):
                sources = {entry["source"] for entry in evidence.get(key, [])}
                if _is_decisive_mismatch(
                    key,
                    actual,
                    expected,
                    sources,
                    rules,
                    required_rule_keys,
                    mismatches,
                ):
                    return ("exclude", f"Не совпадает характеристика «{key}»", "")
                if rules is not None and key not in required_rule_keys:
                    soft_mismatch.append(key)
            uncertain.append(key)
        elif key in required_rule_keys and actual in (None, "unknown"):
            uncertain.append(key)
    if soft_mismatch:
        return (
            "check",
            f"Не совпадает характеристика «{soft_mismatch[0]}»",
            _question(uncertain),
        )
    if uncertain:
        return (
            "check",
            f"Не подтверждена характеристика «{uncertain[0]}»",
            _question(uncertain),
        )
    if (rules or {}).get("require_working") and facts.get("condition") != "working":
        return ("check", "Исправность не подтверждена", _question(["condition"]))
    require_unit = (rules or {}).get("require_unit")
    if require_unit and facts.get("price_unit") != require_unit:
        return (
            "check",
            f"Цена не подтверждена как «{require_unit}»",
            _question(["price_unit"]),
        )
    if not rules:
        goal = _join_units(goal)
        text = _join_units(text)
        stop = GENERIC_STOP | profile.stop_words
        tokens = [w for w in WORD.findall(goal) if len(w) >= 3 and w not in stop]
        words = WORD.findall(text)
        numbers = set(re.findall(r"\b\d+", goal))
        if not numbers.issubset(re.findall(r"\b\d+", text)) or any(
            re.fullmatch(r"\d+[gmt]b", token) and token not in words for token in tokens
        ):
            return (
                "check",
                "Числовые характеристики запроса не подтверждены",
                "Уточните модель и характеристики товара.",
            )
        # A common capacity alone cannot confirm a named item.
        names = [token for token in tokens if not re.fullmatch(r"\d+[gmt]b", token)]
        if not tokens or not any(near(a, b) for a in (names or tokens) for b in words):
            return (
                "check",
                "Совпадение с запросом не подтверждено",
                "Это искомый товар?",
            )
    reason = "Текст соответствует запросу"
    if facts.get("condition") == "working":
        reason += ". Исправность заявлена продавцом"
    return ("match", reason, "")


def assess(offer: dict, plan: dict, *, profile: MarketProfile = OLX_KZ_PROFILE) -> dict:
    """Return a provisional decision. Missing information is kept for review."""
    rules = plan.get("rules")
    goal = plan_goal(plan)
    target = requested_facts(plan)
    sources = listing_sources(offer)
    text = " ".join(t for _, t in sources)
    facts, evidence, conflict = extract(sources, rules)
    relevant: set[str] | None = None
    if rules is not None:
        relevant = (
            set(rules.get("compare_keys") or ())
            | {r["key"] for r in (rules.get("extract") or ())}
            | {"price_unit", "condition"}
        )
        conflict = any(
            len(dict.fromkeys(e["value"] for e in entries)) > 1
            for k, entries in evidence.items()
            if k in relevant
        )
    conflict_keys = (
        [
            k
            for k, entries in evidence.items()
            if facts.get(k) is None
            and (relevant is None or k in relevant)
            and len(dict.fromkeys(e["value"] for e in entries)) > 1
        ]
        if conflict
        else []
    )
    if facts.get("condition") == "working" and contains(
        text,
        r"\b(?:не\s+(?:провер|протестирован)\w*|not\s+tested|без\s+проверк\w*\b(?!\s+не\s+(?:отда|прода)\w*)|предположительно|вроде|не\s+знаю[,\s]+(?:работа|исправ|жив|включа|состояни)\w*|не\s+уверен\w*|untested|работает\s+только(?!\s+от\s+сети\b)|работа\w*\s+(?:через\s+раз|с\s+перебо\w*|с\s+нюанс\w*|нестабильн\w*)|есть\s+(?:нюанс\w*|минус\w*|дефект\w*|проблем\w*)|из\s+минусов)\b|\bрабоч\w*\s*\?",
    ):
        facts["condition"] = "unknown"
    early = _check_rules(
        offer,
        sources,
        text,
        rules,
        facts,
        evidence,
        conflict,
        conflict_keys,
        profile=profile,
    )
    decision, reason, question = (
        early
        if early is not None
        else _match_target(target, facts, evidence, rules, goal, text, profile=profile)
    )
    if decision == "match" and contains(
        text,
        r"\b(?:под\s+замену|требу\w*\s+замен\w*|трещин\w*|есть\s+(?:нюанс\w*|минус\w*|дефект\w*|проблем\w*)|из\s+минусов)\b",
    ):
        decision, reason, question = (
            "check",
            "Возможны повреждения или замена деталей",
            "Что нужно заменить?",
        )
    if decision == "match" and rules:
        for pat in rules.get("flag_text") or ():
            if contains(text, pat):
                decision, reason, question = (
                    "check",
                    f"Отмечено правилом проверки: {pat}",
                    "Проверьте упомянутое условие в описании.",
                )
                break
    if (
        decision == "match"
        and offer.get("price")
        and profile.is_currency(offer.get("currency"))
        and has_other_price(offer)
    ):
        decision, reason, question = (
            "check",
            "В тексте есть другая сумма",
            "Какая итоговая цена и что в неё входит?",
        )
    if (
        decision != "exclude"
        and plan.get("mode") == "resale"
        and (offer.get("city_id") is not None or offer.get("city"))
        and not is_home_city_offer(offer, profile)
    ):
        decision, reason, question = (
            "exclude",
            f"Для перепродажи рассматривается только {profile.home_city_label}",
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


def apply_location(
    analysis: dict,
    offer: dict,
    plan: dict,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> None:
    """Apply the same location policy to reviewed results and worker events."""
    if is_home_city_offer(offer, profile):
        return
    unknown = is_unknown_city(offer)
    if unknown and offer.get("review_state") == "current":
        return
    if unknown and plan["mode"] == "personal":
        if analysis["decision"] == "match":
            analysis.update(
                decision="check",
                reason="Город не указан",
                question="Где находится товар?",
            )
    elif not plan["other_cities"]:
        analysis.update(
            decision="exclude",
            reason=f"{profile.home_city_label} не подтверждён",
            question="",
        )


def classify_offer(
    item: dict,
    comparison: dict,
    config: dict,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[str, dict]:
    """Map an assessed offer and its price comparison to a result group."""
    analysis = item["analysis"]
    if analysis["decision"] != "match":
        return analysis["decision"], analysis
    discount = comparison["discount_pct"]
    if is_home_city_offer(item, profile):
        return ("unpriced" if discount is None else "match"), analysis
    if is_unknown_city(item):
        # A manual match is not proof of local or remote delivery costs.
        return "check", analysis
    costs = (config["shipping"] or 0) + config["costs"]
    if discount and discount > 0 and comparison["median"] - item["price"] > costs:
        return "remote", analysis
    return "check", dict(
        analysis,
        reason="Экономия с доставкой не подтверждена",
        question="Возможна ли доставка и сколько она стоит?",
    )
