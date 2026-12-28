"""Order a complete review snapshot. Ranking never authorizes a price comparison."""

import re
from collections import Counter, deque

from .evidence import WORD, is_home_city_offer, normalize, plan_goal
from .pricing import UNAVAILABLE, market_price
from .profile import OLX_KZ_PROFILE, MarketProfile
from .selection import GENERIC_STOP, target_values

# Interleave lanes even for clients requesting fewer than 15 cards.
SPARSE_DESC_MAX = 120
_SLOTS = (
    "relevance",
    "discount",
    "uncertain",
    "relevance",
    "fresh",
    "uncertain",
    "relevance",
    "discount",
    "sparse",
    "oldest",
    "relevance",
    "relevance",
    "fresh",
    "discount",
    "relevance",
)


BATCH = len(_SLOTS)


def _words(text: str) -> set[str]:
    text = re.sub(r"(?<=\d)(?=[^\W\d_])", " ", normalize(text))
    # Fold common inflections only for ranking. Never shorten identifiers
    # or use these stems as facts, exclusions or price comparison keys.
    return {
        re.sub(r"(?<=[а-я]{5})(?:ые|ая|ую|ой|ый|ое|ие|ий|[аыяиу])$", "", w)
        if w.isalpha()
        else w
        for w in WORD.findall(text)
        if len(w) >= 2
    }


def _feedback(rows: list[dict]) -> set[str]:
    # Tiny positive tie-breaker only. Never learn a veto from past reviews.
    positive = Counter()
    negative = set()
    for row in rows:
        if row["review_state"] != "current" or row["hidden"] or row["pending_detail"]:
            continue
        words = _words(row["title"])
        decision = row["analysis"]["decision"]
        if decision == "match":
            positive.update(words)
        elif decision == "exclude":
            negative.update(words)
    return {w for w, count in positive.items() if count >= 2} - negative


def _priority(card, row, goal, queries, target, learned, profile=OLX_KZ_PROFILE):
    title = _words(card["title"])
    body = _words(row.get("description") or "")
    # Match the best query, so a long list of synonyms never dilutes a hit.
    affinity = max(
        ((2 * len(q & title) + len((q - title) & body)) / len(q) for q in queries),
        default=0,
    )
    facts = card["facts"]
    matched = sum(
        bool(exp := target_values(value)) and facts.get(key) in exp
        for key, value in target.items()
        if key not in ("kind", "condition", "price_unit")
    )
    discount = card["comparison"]["discount_pct"] or 0
    # Title hits count more than description-only mentions. A discount or
    # review hint can break close ties without overruling a strong title.
    score = 3 * affinity + 5 * min(2, len(title & goal)) + min(2, len(body & goal))
    if goal and not (title | body) & goal and not any(q & title for q in queries):
        score -= 3
    if re.match(
        r"\s*(?:ремонт|услуги|запчасти|жөндеу|қызмет|бөлшек|repair|service|parts)\b",
        normalize(card["title"]),
    ):
        score -= 5
    if facts.get("condition") == "faulty":
        score -= 3
    score += min(matched, 3) + is_home_city_offer(row, profile)
    score += market_price(row, profile=profile) not in (None, 1)
    score += facts.get("condition") == "working"
    score += card["decision"] == "match"
    score += card["review_state"] == "stale"
    score += min(2, max(-1, discount / 20))
    score += 0.25 * bool(title & learned)
    return score - 2 * bool(row["pending_detail"])


def _pick(queue, remaining, sellers, titles, identities):
    # Only postpone repeats within this batch. Bound the lookahead even for
    # thousands of near-identical offers from a single seller.
    skipped = []
    chosen = None
    while queue and len(skipped) < BATCH * 2:
        i = queue.popleft()
        if i not in remaining:
            continue
        seller, title = identities[i]
        if (seller is not None and seller in sellers) or (title and title in titles):
            skipped.append(i)
            continue
        chosen = i
        break
    queue.extendleft(reversed(skipped))
    return chosen


def order_pending(
    cards: list[dict],
    rows: list[dict],
    config: dict,
    target: dict,
    *,
    profile: MarketProfile = OLX_KZ_PROFILE,
) -> list[dict]:
    """Emit each ID once, with automatic exclusions available at the tail."""
    by_id = {row["id"]: row for row in rows}
    learned = _feedback(rows)
    goal = _words(plan_goal(config)) - GENERIC_STOP - profile.stop_words
    terms = list(config.get("queries", []))
    terms.extend(q["query"] for q in config.get("ranked", []))
    queries = [words for term in terms if (words := _words(term))] or (
        [goal] if goal else []
    )
    remaining = {}
    excluded = []
    identities = {}
    priorities = {}
    for card in cards:
        i = card["id"]
        row = by_id[i]
        if card["decision"] == "exclude":
            card["priority"] = "audit"
            excluded.append(card)
            continue
        remaining[i] = card
        identities[i] = (row["seller_id"], " ".join(normalize(card["title"]).split()))
        priorities[i] = _priority(card, row, goal, queries, target, learned, profile)
    ranked = sorted(
        remaining, key=lambda i: (-priorities[i], -remaining[i]["first_seen"], i)
    )
    discounts = {i: remaining[i]["comparison"]["discount_pct"] or 0 for i in ranked}
    query_words = goal.union(*queries)
    seller_counts = Counter(
        row["seller_id"]
        for row in rows
        if row["seller_id"] is not None and row.get("status") not in UNAVAILABLE
    )
    sparse_ids = [
        i
        for i in ranked
        if remaining[i]["group"] in ("check", "unpriced")
        and remaining[i].get("photos_total", 0) > 0
        and remaining[i].get("description_len", 0) <= SPARSE_DESC_MAX
        and (not goal or bool(_words(remaining[i]["title"]) & query_words))
        and (
            market_price(by_id[i], profile=profile) not in (None, 1)
            or bool(remaining[i].get("price_mentions"))
        )
    ]
    resale_price = config.get("resale_price")
    if (
        isinstance(resale_price, (int, float))
        and not isinstance(resale_price, bool)
        and resale_price > 0
    ):
        sparse_ids.sort(
            key=lambda i: (
                not (
                    (p := market_price(by_id[i], profile=profile)) is not None
                    and 0.15 * resale_price <= p <= 0.85 * resale_price
                )
            )
        )
    else:
        sparse_ids.sort(
            key=lambda i: (
                not (
                    by_id[i]["seller_id"] is not None
                    and seller_counts.get(by_id[i]["seller_id"], 0) == 1
                )
            )
        )
    lanes = {
        "relevance": deque(ranked),
        "discount": deque(
            sorted((i for i in ranked if discounts[i] > 0), key=lambda i: -discounts[i])
        ),
        "uncertain": deque(i for i in ranked if remaining[i]["group"] == "check"),
        "sparse": deque(sparse_ids),
        "fresh": deque(sorted(ranked, key=lambda i: -remaining[i]["first_seen"])),
        "oldest": deque(sorted(ranked, key=lambda i: remaining[i]["first_seen"])),
    }
    result = []
    while remaining:
        sellers, titles = set(), set()
        for lane in _SLOTS:
            if not remaining:
                break
            i = _pick(lanes[lane], remaining, sellers, titles, identities)
            if i is None:
                lane = "relevance"
                i = _pick(lanes[lane], remaining, sellers, titles, identities)
            if i is None:
                i = lanes[lane].popleft()
            card = remaining.pop(i)
            seller, title = identities[i]
            sellers.add(seller)
            titles.add(title)
            card["priority"] = lane
            result.append(card)
    return result + excluded


def card_hints(card: dict, *, profile: MarketProfile) -> dict:
    """Shared bounded signals for compact result cards."""
    result = {}
    if card.get("same_seller_count", 0) > 1:
        result["same_seller_count"] = card["same_seller_count"]
    if card.get("seller_type"):
        result["seller_type"] = card["seller_type"]
    price_type = card.get("price_type")
    if profile.is_negotiable(price_type) or profile.is_exchange(price_type):
        result["price_type"] = price_type
    mentions = list(
        dict.fromkeys(
            m["quote"][:40] for m in card.get("price_mentions", ()) if m.get("quote")
        )
    )[:3]
    if mentions:
        result["price_mentions"] = mentions
    if card.get("pending_detail"):
        result["pending_detail"] = True
    if card.get("review_state") == "stale":
        result["review_state"] = "stale"
    return result


def brief(card: dict, *, profile: MarketProfile = OLX_KZ_PROFILE) -> dict:
    """Bound the text sent for first-pass triage. Full evidence stays in offer()."""
    fields = (
        "id",
        "version",
        "title",
        "city",
        "price",
        "currency",
        "group",
        "priority",
        "reason",
        "photos_total",
        "description_len",
    )
    result = {k: card[k] for k in fields if k in card}
    result["title"] = result["title"][:100]
    result["reason"] = result["reason"][:100]
    if card.get("region"):
        result["region"] = card["region"]
    if card.get("district"):
        result["district"] = card["district"]
    result.update(card_hints(card, profile=profile))
    if criteria := card["comparison"].get("criteria"):
        result["criteria"] = criteria
    if card["comparison"]["discount_pct"] is not None:
        result["discount_pct"] = card["comparison"]["discount_pct"]
        result["warnings"] = card["comparison"]["warnings"]
    return result
