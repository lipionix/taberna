"""Compare asking prices of independent sellers and calculate resale scenarios."""

import time
from collections.abc import Iterable
from statistics import median
from typing import TypedDict, TypeGuard

from .evidence import contains, is_home_city_offer, is_monthly_price, is_unknown_city
from .profile import OLX_KZ_PROFILE, MarketProfile, category_id
from .selection import assess


class _Example(TypedDict):
    id: int
    url: str | None
    city: str | None
    price: float


UNAVAILABLE = {"removed", "inactive", "unavailable", "deleted", "disabled", "expired"}
PEER_WINDOW_SECONDS = 90 * 86400


def compare_keys(plan: dict) -> tuple[str, ...]:
    rules = plan.get("rules")
    if rules is None:
        return ("model",)
    return tuple(rules.get("compare_keys") or ())


def market_price(
    offer: dict, *, profile: MarketProfile = OLX_KZ_PROFILE
) -> float | None:
    price = offer.get("price")
    if (
        isinstance(price, bool)
        or not isinstance(price, (int, float))
        or not 0 < price < float("inf")
        or not profile.is_currency(offer.get("currency"))
    ):
        return None
    text = " ".join(str(offer.get(k) or "") for k in ("title", "description"))
    if contains(text, r"\bтолько обмен\b") or is_monthly_price(offer, price):
        return None
    price_type = str(offer.get("price_type") or "").casefold()
    # A negotiable 1-unit price is a placeholder (e.g. 1 KZT "договорная"), not a market price.
    if profile.is_negotiable(price_type) and price <= 1:
        return None
    if profile.is_exchange(price_type) or any(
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


def sortable_price(
    offer: dict, *, profile: MarketProfile = OLX_KZ_PROFILE
) -> float | None:
    """Return a positive asking price suitable for sorting, or None for placeholders."""
    price = offer.get("price")
    if (
        isinstance(price, bool)
        or not isinstance(price, (int, float))
        or not 0 < price < float("inf")
        or not profile.is_currency(offer.get("currency"))
    ):
        return None
    raw_type = offer.get("price_type")
    norm_type = raw_type.casefold() if isinstance(raw_type, str) else None
    if (
        norm_type is None
        or norm_type in profile.fixed_price_types
        # A negotiable 1-unit price is a placeholder, not a sortable asking price.
        or (profile.is_negotiable(norm_type) and price > 1)
    ):
        return price
    return None


def _amount(value: object) -> TypeGuard[float]:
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


def _resale_metrics(result: dict, target_price: float, plan: dict) -> None:
    resale = plan.get("resale_price")
    costs = plan.get("costs", 0)
    shipping = plan.get("shipping")
    if not (_amount(costs) and (shipping is None or _amount(shipping))):
        return
    known_cost = costs + (shipping or 0)
    result["break_even_resale"] = round(target_price + known_cost, 2)
    if shipping is None:
        result["warnings"].append("Доставка неизвестна и не включена в расчёт")
    if _amount(resale) and resale > 0 and str(plan.get("resale_basis") or "").strip():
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


def _collect_examples(
    target: dict,
    pool: Iterable[dict],
    plan: dict,
    analysis: dict,
    facts: dict,
    kind: str,
    comparable: set[str],
    target_cat: int | None,
    now: int,
    *,
    include_remote: bool = False,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> tuple[list[_Example], int, bool]:
    examples: list[_Example] = []
    sellers: dict[object, _Example] = {}
    seen_ids = set()
    target_id = target.get("id")
    has_unknown_cond = False
    for offer in pool:
        offer_id = offer.get("id")
        if (
            offer_id is None
            or offer_id == target_id
            or offer_id in seen_ids
            or offer.get("duplicate_of") is not None
            or offer.get("review_state") == "stale"
            or offer.get("pending_detail")
        ):
            continue
        if is_unknown_city(offer) or (
            not include_remote and not is_home_city_offer(offer, profile)
        ):
            continue
        if target_cat is not None and category_id(offer) != target_cat:
            continue
        seen_ids.add(offer_id)
        if offer.get("status") in UNAVAILABLE:
            continue
        last_seen = offer.get("last_seen")
        if (
            isinstance(last_seen, (int, float))
            and now - last_seen > PEER_WINDOW_SECONDS
        ):
            continue
        price = market_price(offer, profile=profile)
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
        if other_facts.get("condition") in (None, "unknown", ""):
            has_unknown_cond = True
        example: _Example = {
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
    return examples, len(sellers), has_unknown_cond


def _target_rejection(
    target: dict,
    analysis: dict,
    facts: dict,
    required: tuple[str, ...],
    plan: dict,
    now: int,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> str | None:
    if target.get("pending_detail"):
        return "Ожидается проверка карточки (pending_detail)"
    if target.get("review_state") == "stale":
        return "Разбор устарел (stale review)"
    if target.get("duplicate_of") is not None:
        return f"Дубликат объявления (duplicate_of={target['duplicate_of']})"
    if target.get("status") in UNAVAILABLE:
        return f"Объявление недоступно ({target['status']})"
    if (
        target.get("last_seen") is not None
        and now - target["last_seen"] > PEER_WINDOW_SECONDS
    ):
        return "Объявление не наблюдалось более 90 дней"
    if analysis.get("decision") != "match":
        return "Для сравнения требуется decision=match"
    if analysis.get("unit") in (None, "unknown", ""):
        return "Нужно уточнить единицу продажи"
    if analysis.get("conflict"):
        return "Характеристики противоречат друг другу"
    missing = [k for k in required if facts.get(k) in (None, "unknown", "")]
    if missing:
        default = " (по умолчанию)" if plan.get("rules") is None else ""
        return f"Не хватает характеристик compare_keys{default}: {', '.join(missing)}"
    if plan.get("mode") == "resale" and not is_home_city_offer(target, profile):
        return (
            f"Для перепродажи требуется подтверждённый город {profile.home_city_label}"
        )
    return None


def _peer_warnings(
    result: dict,
    target: dict,
    plan: dict,
    required: tuple[str, ...],
    facts: dict,
    examples: list[_Example],
    known_sellers: int,
    peer_unknown_cond: bool,
    profile: MarketProfile,
) -> None:
    if facts.get("condition") in (None, "unknown", "") or peer_unknown_cond:
        result["warnings"].append(
            "Состояние не подтверждено, сопоставимость ограничена"
        )
    if len(examples) > known_sellers:
        result["warnings"].append(
            "Не у всех аналогов известен продавец, независимость не подтверждена"
        )
    if examples and not is_home_city_offer(target, profile):
        result["warnings"].append(
            "Согласие продавца на доставку требует проверки"
            if plan.get("shipping") is not None
            else "Доставка и согласие продавца требуют проверки"
        )
    if examples and plan.get("rules") is not None and not required:
        result["warnings"].append(
            "Сравнение без compare_keys: аналоги сгруппированы только по единице продажи"
        )


def quote(
    target: dict,
    pool: Iterable[dict],
    plan: dict,
    *,
    allow_unverified_scenario: bool = False,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> dict:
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
    required = compare_keys(plan)
    rules = plan.get("rules") or {}
    compare_condition = bool(rules.get("require_working")) or "condition" in required
    # Compare all known material characteristics; isolate condition only when required.
    comparable = (
        set(required) | {"price_unit"} | ({"condition"} if compare_condition else set())
    )
    target_cat = category_id(target) if rules.get("compare_same_category") else None
    criteria_parts = sorted(comparable) + (
        ["category_id"] if target_cat is not None else []
    )
    result["criteria"] = ", ".join(criteria_parts)
    rejection = _target_rejection(
        target, analysis, facts, required, plan, now, profile=profile
    )
    target_price = market_price(target, profile=profile)
    if rejection:
        result["reason"] = rejection
        if (
            allow_unverified_scenario
            and plan.get("mode") == "resale"
            and analysis.get("decision") != "exclude"
            and not analysis.get("conflict")
            and target.get("duplicate_of") is None
            and target_price is not None
            and target.get("status") not in UNAVAILABLE
            and not target.get("pending_detail")
            and is_home_city_offer(target, profile)
        ):
            _resale_metrics(result, target_price, plan)
            result["warnings"].append(
                "Сценарий рассчитан для неподтверждённого лота; проверьте цену и характеристики"
            )
        return result
    if target_price is None:
        result["reason"] = (
            f"Неизвестна полная положительная цена в {'/'.join(sorted(profile.currency_codes))}"
        )
        return result

    if plan.get("mode") == "resale":
        _resale_metrics(result, target_price, plan)
    national = plan.get("mode") == "personal" and plan.get("other_cities")
    # The fallback may need a second pass over a single-use iterator.
    pool = list(pool) if national and not isinstance(pool, list) else pool

    def collect(include_remote: bool):
        return _collect_examples(
            target,
            pool,
            plan,
            analysis,
            facts,
            kind,
            comparable,
            target_cat,
            now,
            include_remote=include_remote,
            profile=profile,
        )

    examples, known_sellers, peer_unknown_cond = collect(False)
    if national and len(examples) < 3:
        all_cities = collect(True)
        if len(all_cities[0]) >= 3:
            examples, known_sellers, peer_unknown_cond = all_cities
            result["warnings"].append(
                f"Медиана рассчитана по {profile.all_regions_label} из-за нехватки аналогов в {profile.home_city_label}"
            )
    _peer_warnings(
        result,
        target,
        plan,
        required,
        facts,
        examples,
        known_sellers,
        peer_unknown_cond,
        profile,
    )
    result["examples"] = examples
    result["count"] = len(examples)
    if not examples:
        result["reason"] = "Нет независимых сопоставимых предложений (нужно ≥3)"
        return result
    prices = [e["price"] for e in examples]
    midpoint = median(prices)
    result["median"] = midpoint
    result["range"] = [prices[0], prices[-1]]
    if len(prices) >= 2 and prices[-1] / prices[0] >= 2:
        result["warnings"].append("Большой разброс цен аналогов")
    if len(prices) < 3:
        result["reason"] = "Меньше 3 независимых аналогов, процент скидки не рассчитан"
    else:
        result["discount_pct"] = round((midpoint - target_price) / midpoint * 100, 2)
        result["reason"] = "Сравнение с медианой цен предложений"
        if not is_home_city_offer(target, profile):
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
    return result
