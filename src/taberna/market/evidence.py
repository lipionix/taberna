"""Extract universal facts, declarative rule matches, and source quotes."""

import re
import unicodedata
from collections.abc import Mapping
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from .profile import OLX_KZ_PROFILE, MarketProfile

# Preserve Cyrillic words with Latin typos, keeping model codes Latin.
_TO_CYRILLIC = str.maketrans("abekmhopctyxi", "авекмнорстухі")
_LOOKALIKES = str.maketrans("авекмнорстухі", "abekmhopctyxi")
WORD = re.compile(r"[\w]+", re.UNICODE)
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-яәғқңөұүһі])\w+")


def _fold_mixed(match: re.Match[str]) -> str:
    token = match.group()
    latin = re.findall("[a-z]", token)
    if (
        len(latin) < len(re.findall("[а-яәғқңөұүһі]", token))
        and not any(c.isdigit() for c in token)
        and all(ord(c) in _TO_CYRILLIC for c in latin)
    ):
        return token.translate(_TO_CYRILLIC)
    return token.translate(_LOOKALIKES)


_QUOTES = str.maketrans({"\u2033": '"', "\u201c": '"', "\u201d": '"'})


def normalize(value: str) -> str:
    text = (
        unicodedata.normalize("NFKC", str(value).translate(_QUOTES))
        .casefold()
        .replace("\u0307", "")
        .replace("ё", "е")
    )
    return _MIXED.sub(_fold_mixed, text)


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


_POSITIVE_PARAM_VALUES = frozenset(
    {"да", "da", "yes", "иә", "ия", "true", "1", "есть", "бар"}
)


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
            name = param.get("name")
            value = param.get("value")
            if isinstance(value, dict):
                parts: list[str] = []
                for k in ("label", "key", "value"):
                    raw_v = value.get(k)
                    if isinstance(raw_v, (str, int, float)):
                        parts.append(str(raw_v))
                    elif isinstance(raw_v, list):
                        parts.extend(
                            str(item)
                            for item in raw_v
                            if isinstance(item, (str, int, float))
                        )
                value = " ".join(parts)
            if isinstance(value, (str, int, float)):
                norm_val = normalize(str(value)).strip()
                tokens = norm_val.split()
                if (
                    isinstance(name, str)
                    and name.strip()
                    and norm_val
                    and len(tokens) <= 2
                    and all(token in _POSITIVE_PARAM_VALUES for token in tokens)
                ):
                    result.append((f"params.{key}", f"{normalize(name)}: {norm_val}"))
                else:
                    result.append((f"params.{key}", norm_val))
    return result


NEGATIVE = r"\b(?:куплю|покупаю|ищу|сатып\s+аламын|сатып\s+аламыз|want\s+to\s+buy|wanted|wtb)\b"
SALE = r"\b(?:прода\w*|продам|сатамын|сатам|сатылады|сату|sell\w*|sale|selling)\b"
RENTAL = r"\b(?:аренд\w*|прокат\w*|напрокат|в\s+аренду|сутки|посуточно|rent|rental)\b"
_FAULT = r"\b(?:не\s+(?:работа\w*|рабоч\w*)|нерабоч\w*|неисправ\w*|сломан\w*|разбит\w*|поврежден\w*|поломк\w*|битая|битые|брак\w*|под\s+ремонт|на\s+запчаст\w*|под\s+восстановлен\w*|требует(?:ся)?\s+ремонт\w*|жұмыс\s+істемей\w*|жарамсыз|сынған|broken|faulty|defective|not\s+working)\b"
_WORK = r"\b(?:рабоч(?:ий|ая|ее|ие)(?!\s+(?:станци|компьютер|сборк|процесс|частот|мест|врем|дн|час))|работа(?:ет|ют|ющие)|исправн\w*|рабочем\s+состоянии|полностью\s+готов\w*\s+к\s+работе|(?:протестирован(?:а|ы|о)?|проверен(?:а|ы|о)?\s+в\s+(?:стресс[- ]?)?тестах)\s*,?\s*без\s+ошибок|без\s+дефект\w*|жұмыс\s+істей\w*|жұмыс\s+істейді|жарамды|working|works|tested without errors|functional)\b"
_PRICE_KIT = r"\b(?:за\s+(?:весь\s+)?(?:комплект\w*|обеих|обе|все(?!\s+(?:врем\w*|год\w*|лет|период\w*|месяц\w*)\b)|пару)|бағасы\s+екеуіне|екеуіне|жиынтыққа|for\s+(?:the\s+)?(?:kit|pair|both)|per\s+kit)\b"
_PRICE_PIECE = r"\b(?:за\s+(?:одну\s+|1\s*)?(?:шт|штук\w*|единиц\w*|позицию)|біреуіне|бір\s+дана|данасы|per\s+(?:piece|unit)|each)\b"


def _extract_universal_fields(
    text: str, source: str = "description"
) -> list[tuple[str, object, str]]:
    out: list[tuple[str, object, str]] = [
        ("price_unit", "kit", m.group()) for m in re.finditer(_PRICE_KIT, text)
    ]
    out.extend(
        ("price_unit", "piece", m.group()) for m in re.finditer(_PRICE_PIECE, text)
    )
    if source == "title" or source.startswith("params."):
        out.extend(
            ("condition", "faulty", m.group()) for m in re.finditer(_FAULT, text)
        )
    clean = re.sub(_FAULT, " ", text)
    out.extend(("condition", "working", m.group()) for m in re.finditer(_WORK, clean))
    return out


_short_universal = lru_cache(maxsize=2048)(_extract_universal_fields)


def _scope_matches(scope: str, source: str) -> bool:
    if source == "plan":
        return True
    if scope == "title":
        return source == "title"
    if scope == "params":
        return source.startswith("params.")
    if scope == "title_params":
        return source == "title" or source.startswith("params.")
    return True


def _apply_extract_rules(
    source: str,
    text: str,
    rules: list[dict],
    evidence: dict[str, list],
    title_matched: set[str],
) -> None:
    for rule in rules:
        scope = rule.get("scope") or "all"
        key = rule["key"]
        if scope == "title_first" and source != "title" and key in title_matched:
            continue
        if not _scope_matches(scope, source):
            continue
        pattern = rule["pattern"]
        const_val = rule.get("value")
        matched = False
        for m in re.finditer(pattern, text, re.I):
            matched = True
            if const_val is not None:
                value: object = const_val
            else:
                raw = m[1] if m.lastindex else m.group()
                value = raw.upper() if isinstance(raw, str) else raw
            item = {"source": source, "value": value, "quote": m.group()}
            if item not in evidence.setdefault(key, []):
                evidence[key].append(item)
        if matched and source == "title":
            title_matched.add(key)


def extract(
    sources: list[tuple[str, str]], rules: dict | None = None
) -> tuple[dict, dict, bool]:
    evidence: dict[str, list] = {}
    title_matched: set[str] = set()
    extract_rules = (rules or {}).get("extract") or []
    for source, text in sources:
        fn = _short_universal if len(text) <= 160 else _extract_universal_fields
        for key, value, quote in fn(text, source):
            item = {"source": source, "value": value, "quote": quote}
            if item not in evidence.setdefault(key, []):
                evidence[key].append(item)
        if extract_rules:
            _apply_extract_rules(source, text, extract_rules, evidence, title_matched)
    return _summarize(evidence, rules)


def _summarize(evidence: dict, rules: dict | None) -> tuple[dict, dict, bool]:
    facts: dict = {"kind": "generic"}
    conflict = False
    for key, entries in evidence.items():
        values = list(dict.fromkeys(e["value"] for e in entries))
        facts[key] = values[0] if len(values) == 1 else None
        if len(values) > 1:
            conflict = True
    unit_default = (rules or {}).get("unit_default") or "unknown"
    facts.setdefault("price_unit", unit_default)
    facts.setdefault("condition", "unknown")
    return facts, evidence, conflict


def plan_goal(plan: dict) -> str:
    goal = " ".join(str(plan.get(k) or "") for k in ("goal", "criteria"))
    if not goal.strip():
        queries = list(plan.get("queries") or [])
        queries.extend(q["query"] for q in plan.get("ranked", []))
        goal = " ".join(queries)
    return normalize(goal)


def _plan_sources(plan: dict) -> list[tuple[str, str]]:
    texts: list[str] = []
    goal = " ".join(str(plan.get(k) or "") for k in ("goal", "criteria")).strip()
    if goal:
        texts.append(normalize(goal))
    texts.extend(
        normalize(q)
        for q in plan.get("queries") or ()
        if isinstance(q, str) and q.strip()
    )
    texts.extend(
        normalize(rq["query"])
        for rq in plan.get("ranked") or ()
        if isinstance(rq, dict)
        and isinstance(rq.get("query"), str)
        and rq["query"].strip()
    )
    return [("plan", text) for text in dict.fromkeys(t for t in texts if t)]


def requested_facts(plan: dict) -> dict[str, tuple[object, ...]]:
    sources = _plan_sources(plan)
    if not sources:
        return {}
    _, evidence, _ = extract(sources, plan.get("rules"))
    out: dict[str, tuple[object, ...]] = {}
    for key, entries in evidence.items():
        if key in ("kind", "condition", "price_unit"):
            continue
        values = tuple(
            dict.fromkeys(
                e["value"] for e in entries if e["value"] not in (None, "unknown")
            )
        )
        if values:
            out[key] = values
    return out


_NUMBER = r"(?:[1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3}){1,2}|[1-9]\d{0,8})"
_CURRENCY = r"(?:₸|тг\b|тенге\b|kzt\b)"
_COUNT = (
    r"(?!\s*(?:км|кадр\w*|пробег\w*|час\w*|цикл\w*|оборот\w*|раз\b|ом\b|м\b|кг\b|"
    r"г\b|л\b|шт\b|об\b|слов\b|пользоват\w*|подписч\w*))"
)
_PRICE_MENTION = re.compile(
    rf"(?<![\d.,])(?:{_NUMBER}[ \t]*(?:{_CURRENCY}|тыс\b{_COUNT})|"
    rf"[1-9]\d{{1,2}}[ \t]*к\b{_COUNT}(?!\s*(?:гц|hz|fps|вт|w\b|v\b|a\b|мгц|mhz|ghz)))",
    re.I,
)
_CONTEXT_PRICE = re.compile(
    r"\b(?:цена|отдам\s+за|продам\s+за|стоимость|бағасы)\s*[:–-]?\s*"
    r"([1-9]\d{0,2}(?:[ \u00a0\u202f]\d{3}){1,2}|[1-9]\d{3,7})\b"
    r"(?!\s*(?:\$|€|₽|usd\b|eur\b|rub\b|руб\w*|р\.?(?!\w)|у\.е\.?|доллар\w*|евро\b|%))"
    r"(?!\s*(?:/\d|км\b|кадр\w*|пробег\w*|час\w*|цикл\w*|год\w*|лет\b|мес\w*|дн\w*|шт\b|гб\b|gb\b|тб\b|tb\b|мгц\b|mhz\b|гц\b|hz\b|вт\b|w\b))",
    re.I,
)
_MONTH = r"(?:\bв\s+месяц\b|/\s*мес(?:яц)?\b|\bайына\b|\bper\s+month\b)"
_PAYMENT = rf"{_NUMBER}(?:\s*(?:тыс\b\.?|к\b))?(?:\s*{_CURRENCY})?"
_MONTHLY = re.compile(
    rf"(?<![\d.,])({_PAYMENT})\.?\s*{_MONTH}|{_MONTH}\s*[:–-]?\s*({_PAYMENT})(?!\d)",
    re.I,
)
_INSTALLMENT = re.compile(
    r"\b(?:рассрочк\w*|кредит\w*|kaspi|каспи|на\s+\d+\s+мес\w*)\b", re.I
)


def _amount(quote: str) -> int:
    value = int("".join(c for c in quote if c.isdecimal()))
    return value * 1000 if re.search(r"(?:тыс|к)\b", quote, re.I) else value


def is_monthly_price(offer: dict, price: float) -> bool:
    for source in ("title", "description"):
        text = offer.get(source) or ""
        if contains(text, rf"\b(?:цена|стоимость|price)\s*{_MONTH}"):
            return True
        is_rental = contains(text, RENTAL)
        for match in _MONTHLY.finditer(text):
            # Keep ambiguous headline prices out of comparisons. A separate
            # small payment in the body can coexist with a full asking price.
            if source == "title" or is_rental:
                return True
            payment = _amount(match[1] or match[2])
            context = text[max(0, match.start() - 60) : match.end() + 40]
            if _INSTALLMENT.search(context) and payment <= price * 0.65:
                continue
            if payment >= price / 2:
                return True
    return False


def price_mentions(offer: dict):
    """Keep literal clues for display even when they do not challenge the price."""
    for source in ("title", "description"):
        text = offer.get(source) or ""
        seen_spans: list[tuple[int, int]] = []
        for match in _PRICE_MENTION.finditer(text):
            before = text[max(0, match.start() - 48) : match.start()]
            if re.search(
                r"\b(?:пробег|ресурс)\s*[:–-]?\s*$", before, re.I
            ) and match.group().casefold().endswith(("к", "тыс")):
                continue
            seen_spans.append(match.span())
            yield dict(source=source, quote=match.group())
        for match in _CONTEXT_PRICE.finditer(text):
            span = match.span(1)
            if any(s <= span[1] and span[0] <= e for s, e in seen_spans):
                continue
            yield dict(source=source, quote=match.group(1))


def is_unknown_city(offer: Mapping[str, Any]) -> bool:
    city = offer.get("city")
    return offer.get("city_id") is None and not (isinstance(city, str) and city.strip())


def norm_repost_title(value: str) -> str:
    text = normalize(value)
    text = re.sub(r"(\d)\s*гб\b", r"\1gb", text)
    return " ".join(text.split())


def is_home_city(city: object, profile: MarketProfile = OLX_KZ_PROFILE) -> bool:
    return isinstance(city, str) and normalize(city).strip() in profile.home_city_names


def is_home_city_offer(offer: dict, profile: MarketProfile = OLX_KZ_PROFILE) -> bool:
    city_id = offer.get("city_id")
    if city_id is not None:
        return city_id in profile.home_city_ids
    return is_home_city(offer.get("city"), profile)
