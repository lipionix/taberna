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
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-яі])\w+")


def _fold_mixed(match: re.Match[str]) -> str:
    token = match.group()
    latin = re.findall("[a-z]", token)
    if (
        len(latin) < len(re.findall("[а-яі]", token))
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
_WORK = r"\b(?:рабоч(?:ий|ая|ее|ие)(?!\s+(?:станци|компьютер|сборк|процесс|частот|мест))|работа(?:ет|ют|ющие)|исправн\w*|рабочем\s+состоянии|полностью\s+готов\w*\s+к\s+работе|(?:протестирован(?:а|ы|о)?|проверен(?:а|ы|о)?\s+в\s+(?:стресс[- ]?)?тестах)\s*,?\s*без\s+ошибок|без\s+дефект\w*|жұмыс\s+істей\w*|жұмыс\s+істейді|жарамды|working|works|tested without errors|functional)\b"
_PRICE_KIT = r"\b(?:за\s+(?:весь\s+)?(?:комплект\w*|обеих|обе|все(?!\s+(?:врем\w*|год\w*|лет|период\w*|месяц\w*)\b)|пару)|бағасы\s+екеуіне|екеуіне|жиынтыққа|for\s+(?:the\s+)?(?:kit|pair|both)|per\s+kit)\b"
_PRICE_PIECE = r"\b(?:за\s+(?:одну\s+|1\s*)?(?:шт|штук\w*|единиц\w*|позицию)|біреуіне|бір\s+дана|данасы|per\s+(?:piece|unit)|each)\b"
_ROMAN = {"2": "II", "3": "III", "4": "IV", "5": "V", "6": "VI"}
_UNIT_TOKEN = re.compile(
    r"(?:usb|pc|cl|ddr|gen|pcie|mp|wifi|bt|nd)\d+|ip\d{2}|m2|nvme|h26[45]|v\d{2}|u[13]|c10|\d+(?:gb|tb|mb|mhz|ghz|hz|mm|cm|kg|wh|db|dpi|mp|v|w|p|k|mah|fps|va|mt|rpm|lm|g|d|h|nm|mw|kw)|f\d{1,2}|(?:19|20)?\d0s"
)
_PAREN_CODE = re.compile(r"^[a-z]{1,3}\d{1,3}$")
_SIZE_W = re.compile(r"^(?:W\d{2}|\d{2}W)$")
_SIZE_L = re.compile(r"^(?:L\d{2}|\d{2}L)$")
_HYPHEN_MODEL = re.compile(
    r"(?<![#\w])([a-z]{1,5})\s*-\s*(\d{2,5}[a-z]{0,4}(?:-[a-z0-9]{1,6})?)(?![\w-])"
)
_PLAIN_MODEL = re.compile(
    r"(?<![#\w])(?:[a-z]{1,5}\d{1,5}[a-z]{0,4}|\d{2,5}[a-z]{1,4})(?:\s+(?:ii|iii|iv|vi|vii|viii|ix|v))?\b"
)


# Only direct assertions are evidence of a fault. Preserve context for triage
# when a mention can describe a test, warranty, other item or optional use.
_DIRECT_FAULT = re.compile(
    r"не\s+работа(?:ет|ют)|не\s*рабоч(?:ий|ая|ее|ие)|неисправ(?:ен|на|но|ны)|"
    r"сломан[аыо]?|требует(?:ся)?\s+ремонта?|жұмыс\s+істемейді|жарамсыз|сынған|"
    r"broken|faulty|defective|not\s+working"
)
_INDIRECT = re.compile(
    r"\b(?:ваш\w*|выкуп\w*|принима\w*|забер\w*|сдач\w*|гаранти\w*|"
    r"провери\w*|проверк\w*|подар\w*|если|вдруг|возможно|можно|trade[\s-]?in)\b"
)
_DIRECT_PARTS = re.compile(
    r"\b(?:только|исключительно|продаю|продам|отдам)\s+"
    r"(?:на запчасти|под ремонт)\b"
)
_DESCRIPTION_PARTS = re.compile(
    r"\b(?:только|исключительно|продаю|продам|отдам)\s+"
    r"(?:[^.!?\n,;]{0,45}\s+)?"
    r"(?:на запчасти|под ремонт|под восстановление)\b"
)
_HTML_TAG = re.compile(r"</?(?:br|p|div|li|ul|ol|b|i|strong|em|span)\b[^>]*>", re.I)


def clip_quote(quote: str, limit: int = 135) -> str:
    """Limit a quote without ending it inside a word."""
    if len(quote) <= limit:
        return quote
    clipped = quote[:limit]
    if re.match(r"\w", clipped[-1]) and re.match(r"\w", quote[limit]):
        clipped = clipped.rsplit(" ", 1)[0] if " " in clipped else ""
    return clipped.rstrip()


def _quote_snippet(
    text: str, start: int, end: int, before_len: int = 72, after_len: int = 40
) -> str:
    left = max(0, start - before_len)
    right = min(len(text), end + after_len)
    # A window may begin or end inside a tag, before complete tags are removed.
    if left and text.rfind("<", 0, left) > text.rfind(">", 0, left):
        close = text.find(">", left, start)
        if close >= 0:
            left = close + 1
    if right < len(text) and text.rfind("<", 0, right) > text.rfind(">", 0, right):
        open_tag = text.rfind("<", end, right)
        if open_tag >= 0:
            right = open_tag
    left_cut = (
        left > 0
        and bool(re.match(r"\w", text[left - 1]))
        and bool(re.match(r"\w", text[left]))
    )
    right_cut = (
        right < len(text)
        and bool(re.match(r"\w", text[right - 1]))
        and bool(re.match(r"\w", text[right]))
    )
    snippet = _HTML_TAG.sub(" ", text[left:right])
    if left_cut:
        snippet = re.sub(r"^\w+", "", snippet)
    if right_cut:
        snippet = re.sub(r"\w+$", "", snippet)
    return clip_quote(" ".join(snippet.split()))


def _fault_signals(text: str, source: str, original: str):
    headline = source == "title"
    direct_parts = _DESCRIPTION_PARTS if source == "description" else _DIRECT_PARTS
    for match in re.finditer(_FAULT, text):
        before = text[max(0, match.start() - 72) : match.start()]
        after = text[match.end() : match.end() + 40]
        quote = _quote_snippet(original, match.start(), match.end())
        direct = (
            _DIRECT_FAULT.fullmatch(match.group())
            or (
                headline
                and match.group() in ("на запчасти", "под ремонт", "под восстановление")
            )
            or (match.group() == "неисправности" and before.endswith("с учетом "))
            or (match.group() == "не рабочем" and after.startswith(" состоянии"))
            or direct_parts.search(before + match.group())
        )
        if (
            direct
            and not _INDIRECT.search(before)
            and not re.match(r"[^.!\n]{0,22}\?", after)
        ):
            yield "condition", "faulty", match.group() if headline else quote
        else:
            yield "condition", "possible_fault", quote


def _extract_universal_fields(
    text: str, source: str = "description"
) -> list[tuple[str, object, str]]:
    out: list[tuple[str, object, str]] = [
        ("price_unit", "kit", m.group()) for m in re.finditer(_PRICE_KIT, text)
    ]
    out.extend(
        ("price_unit", "piece", m.group()) for m in re.finditer(_PRICE_PIECE, text)
    )
    # Mask only negated phrases, preserving offsets for quotes from the source.
    original = text
    text = re.sub(
        r"\b(?:не\s+(?:неисправ\w*|сломан\w*|работал[аои]?|работаю|работаем|"
        r"битая|битые|на\s+запчаст\w*|под\s+ремонт|под\s+восстановлен\w*|"
        r"требует(?:ся)?\s+ремонт\w*)|"
        r"не\s*рабоч(?:ее|ие|их)\s+(?:время|дни|дней)|в\s+не\s*рабочие\s+часы|"
        r"(?:повреждений|поломок)\s+и\s+(?:повреждений|поломок)\s+нет|"
        r"(?:неисправност\w*|дефект\w*|поломок|брака|битых\s+пикселей|"
        r"поврежден\w*|полом\w*)\s+нет|"
        r"(?:без|нет)\s+\w+\s+и\s+(?:повреждений|поломок)|"
        r"(?:без|нет)\s+(?:неисправност\w*|брака|поврежден\w*|полом\w*)|"
        r"не\s+имеет\s+(?:\w+\s+)?(?:поврежден\w*|полом\w*)|"
        r"не\s+(?:разбит\w*|поврежден\w*)|"
        r"битые\s+пиксели\s+(?:отсутству\w*|не\s+обнаружен\w*))\b",
        lambda match: " " * len(match.group()),
        text,
    )
    out.extend(_fault_signals(text, source, original))
    clean = re.sub(_FAULT, " ", original)
    out.extend(("condition", "working", m.group()) for m in re.finditer(_WORK, clean))
    # Generic generation normalization (e.g. "A7 Mark 4", "R6 марк 2", "X5 M3")
    # and alphanumeric model tokens compared exactly.
    model_spans: list[tuple[int, int]] = []
    for m in re.finditer(
        r"\b([a-zа-я])\s*(\d{1,2})\s*(?:mark|марк|m)\s*([2-6]|ii|iii|iv|vi|v)\b",
        text,
    ):
        prefix = m[1].translate(_LOOKALIKES).upper()
        gen = _ROMAN.get(m[3], m[3].upper())
        model_spans.append(m.span())
        out.append(("model", f"{prefix}{m[2]} {gen}", m.group()))
    for m in _HYPHEN_MODEL.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in model_spans):
            continue
        model_spans.append(m.span())
        out.append(("model", f"{m[1]}-{m[2]}".upper(), m.group()))
    for m in _PLAIN_MODEL.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in model_spans):
            continue
        token = m.group()
        if _UNIT_TOKEN.fullmatch(token):
            continue
        # Ignore short unhyphenated shelf/branch codes inside parentheses like (TM79) or (A4).
        if (
            m.start() > 0
            and m.end() < len(text)
            and text[m.start() - 1] == "("
            and text[m.end()] == ")"
            and _PAREN_CODE.fullmatch(token)
        ):
            continue
        out.append(("model", token.upper(), token))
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


def _prefer_title_model(entries: list[dict]) -> list[dict]:
    title_models = {e["value"] for e in entries if e["source"] == "title"}
    if len(title_models) != 1:
        return entries
    return [
        e for e in entries if e["source"] != "description" or e["value"] in title_models
    ]


def extract(
    sources: list[tuple[str, str]], rules: dict | None = None
) -> tuple[dict, dict, bool]:
    evidence: dict[str, list] = {}
    title_matched: set[str] = set()
    extract_rules = (rules or {}).get("extract") or []
    compare_keys = set((rules or {}).get("compare_keys") or ())
    has_custom_model = any(r["key"] == "model" for r in extract_rules)
    use_model = rules is None or ("model" in compare_keys and not has_custom_model)
    for source, text in sources:
        fn = _short_universal if len(text) <= 160 else _extract_universal_fields
        for key, value, quote in fn(text, source):
            if key == "model" and not use_model:
                continue
            item = {"source": source, "value": value, "quote": quote}
            if item not in evidence.setdefault(key, []):
                evidence[key].append(item)
        if extract_rules:
            _apply_extract_rules(source, text, extract_rules, evidence, title_matched)
    # Suppress clothing waist/length size pairs (e.g. W30/L32, W38/32L),
    # bare model prefixes (e.g. "A7" vs "A7 IV"), and strict prefix/suffix
    # substrings of length >= 4 (e.g. "5000U" vs "GW5000U").
    if "model" in evidence:
        vals = [e["value"] for e in evidence["model"] if isinstance(e["value"], str)]
        if any(_SIZE_W.fullmatch(v) for v in vals) and any(
            _SIZE_L.fullmatch(v) for v in vals
        ):
            evidence["model"] = [
                e
                for e in evidence["model"]
                if not (
                    isinstance(e["value"], str)
                    and (_SIZE_W.fullmatch(e["value"]) or _SIZE_L.fullmatch(e["value"]))
                )
            ]
            vals = [
                e["value"] for e in evidence["model"] if isinstance(e["value"], str)
            ]
        prefixes = {v.split()[0] for v in vals if " " in v}
        compacts = [re.sub(r"[\s-]+", "", v) for v in vals]

        def _is_subsumed(value: object) -> bool:
            if not isinstance(value, str):
                return False
            if value in prefixes:
                return True
            c = re.sub(r"[\s-]+", "", value)
            if len(c) < 4:
                return False
            return any(
                len(other) > len(c) and (other.startswith(c) or other.endswith(c))
                for other in compacts
            )

        evidence["model"] = [
            e for e in evidence["model"] if not _is_subsumed(e["value"])
        ]
        if use_model:
            evidence["model"] = _prefer_title_model(evidence["model"])
        if not evidence["model"]:
            del evidence["model"]
    return _summarize(evidence, rules)


def _summarize(evidence: dict, rules: dict | None) -> tuple[dict, dict, bool]:
    # A second, weaker mention of the same fault does not contradict a direct
    # assertion. Keep real contradictions (working and faulty) for review.
    condition = evidence.get("condition", [])
    if {e["value"] for e in condition} == {"faulty", "possible_fault"}:
        evidence["condition"] = [e for e in condition if e["value"] == "faulty"]
    facts: dict = {"kind": "generic"}
    conflict = False
    for key, entries in evidence.items():
        values = list(dict.fromkeys(e["value"] for e in entries))
        facts[key] = values[0] if len(values) == 1 else None
        if len(values) > 1:
            conflict = True
    unit_default = (rules or {}).get("unit_default") or "unknown"
    facts.setdefault("price_unit", unit_default)
    if facts.get("condition") == "possible_fault":
        facts["condition"] = "unknown"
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
_BACKGROUND = re.compile(
    r"\b(?:(?:покупал[аи]?|брал[аи]?)(?:\s+\d+\s+\w+\s+назад)?|новый\s+стоит|в\s+магазине|чек|торг|скину|"
    r"скидк\w*|доставк\w*|рассрочк\w*|пробег|ресурс)"
    r"(?:\s+(?:за|на|от|по|стоит))?\s*[:–-]?\s*$",
    re.I,
)


def _amount(quote: str) -> int:
    value = int("".join(c for c in quote if c.isdecimal()))
    return value * 1000 if re.search(r"(?:тыс|к)\b", quote, re.I) else value


def is_monthly_price(offer: dict, price: float) -> bool:
    for source in ("title", "description"):
        text = offer.get(source) or ""
        if contains(text, rf"\b(?:цена|стоимость|price)\s*{_MONTH}"):
            return True
        for match in _MONTHLY.finditer(text):
            # Keep ambiguous headline prices out of comparisons. A separate
            # small payment in the body can coexist with a full asking price.
            if (
                source == "title"
                or contains(match.string, RENTAL)
                or _amount(match[1] or match[2]) >= price / 2
            ):
                return True
    return False


def price_mentions(offer: dict, *, sale_only: bool = False):
    """Keep literal clues for display even when they do not challenge the price."""
    for source in ("title", "description"):
        text = offer.get(source) or ""
        seen_spans: list[tuple[int, int]] = []
        for match in _PRICE_MENTION.finditer(text):
            before = text[max(0, match.start() - 48) : match.start()]
            after = text[match.end() : match.end() + 32]
            if re.search(
                r"\b(?:пробег|ресурс)\s*[:–-]?\s*$", before, re.I
            ) and match.group().casefold().endswith(("к", "тыс")):
                continue
            if sale_only and (
                _BACKGROUND.search(before)
                or re.match(
                    rf"\.?\s*(?:{_CURRENCY}\.?\s*)?(?:в\s+подарок\b|{_MONTH})",
                    after,
                    re.I,
                )
                or re.search(rf"{_MONTH}\s*[:–-]?\s*$", before, re.I)
            ):
                continue
            seen_spans.append(match.span())
            yield dict(source=source, quote=match.group())
        for match in _CONTEXT_PRICE.finditer(text):
            span = match.span(1)
            if any(s <= span[1] and span[0] <= e for s, e in seen_spans):
                continue
            before = text[max(0, match.start() - 48) : match.start()]
            after = text[match.end(1) : match.end(1) + 32]
            if sale_only and (
                _BACKGROUND.search(before)
                or re.match(
                    rf"\.?\s*(?:{_CURRENCY}\.?\s*)?(?:в\s+подарок\b|{_MONTH})",
                    after,
                    re.I,
                )
                or re.search(rf"{_MONTH}\s*[:–-]?\s*$", before, re.I)
            ):
                continue
            yield dict(source=source, quote=match.group(1))


def has_other_price(offer: dict) -> bool:
    price = offer["price"]
    return any(
        abs(_amount(mention["quote"]) - price) > price * 0.01
        for mention in price_mentions(offer, sale_only=True)
    )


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
