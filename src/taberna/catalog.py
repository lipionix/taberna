"""SQL/FTS5 search, 90-day independent-seller price median, offer details, and reviews."""

from __future__ import annotations

import json
import sqlite3
import time
from statistics import median
from typing import Any

from .db import normalize, plan_row, ru_stem

PEER_WINDOW_SECONDS = 90 * 86400
KZT_CODES = frozenset({"KZT", "₸"})
DEFAULT_MAX_DESC_CHARS = 2000

# price_type is normalized (casefolded + NFKC) in Python on ingest, so direct
# substring checks work for Cyrillic ('обмен') as well as ASCII.
VALID_KZT_SQL = (
    "(o.price IS NOT NULL AND o.price > 0"
    " AND (o.currency IS NULL OR UPPER(o.currency) IN ('KZT', '₸'))"
    " AND COALESCE(o.price_type, '') NOT IN ('exchange', 'free', 'monthly')"
    " AND COALESCE(o.price_type, '') NOT LIKE '%exchange%'"
    " AND COALESCE(o.price_type, '') NOT LIKE '%обмен%'"
    " AND COALESCE(o.price_type, '') NOT LIKE '%free%'"
    " AND COALESCE(o.price_type, '') NOT LIKE '%monthly%'"
    " AND NOT (COALESCE(o.price_type, '') = 'arranged' AND o.price <= 1))"
)


def is_valid_kzt_price(
    price: float | None, currency: str | None, price_type: str | None
) -> bool:
    if price is None or price <= 0:
        return False
    if currency and currency.upper() not in KZT_CODES:
        return False
    pt = (price_type or "").casefold()
    if pt == "exchange" or any(
        w in pt for w in ("exchange", "обмен", "free", "monthly")
    ):
        return False
    return not (pt == "arranged" and price <= 1)


def _fts_token(token: str) -> str:
    stem = ru_stem(token)
    target = stem if stem else token
    return '"' + target.replace('"', '""') + '"*'


def _fts_query(text: str) -> str | None:
    tokens = normalize(text).split()
    if not tokens:
        return None
    return " AND ".join(_fts_token(t) for t in tokens)


def _fts_expr(queries: list[str]) -> str | None:
    parts = [expr for q in queries if (expr := _fts_query(q))]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return " OR ".join(f"({p})" for p in parts)


def _peer_stats(
    db: sqlite3.Connection,
    plan_id: int,
    *,
    fts_expr: str | None = None,
    category_id: int | None = None,
    city_norm: str | None = None,
    unit: str | None = None,
    exclude_plan_id: int | None = None,
    exclude_offer_id: int | None = None,
    exclude_seller_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """90-day median asking price across independent sellers in the comparable subset."""
    cutoff = (time.time() if now is None else now) - PEER_WINDOW_SECONDS
    joins = ["JOIN offers o ON o.id = pi.offer_id"]
    clauses = [
        "pi.plan_id = ?",
        "pi.hidden = 0",
        "pi.decision != 'exclude'",
        "pi.duplicate_of IS NULL",
        "LOWER(o.status) = 'active'",
        "o.last_seen >= ?",
        VALID_KZT_SQL,
    ]
    params: list[Any] = [plan_id, cutoff]
    if fts_expr:
        joins.append("JOIN search s ON s.rowid = o.id")
        clauses.append("s.search MATCH ?")
        params.append(fts_expr)
    if category_id is not None:
        clauses.append("o.category_id = ?")
        params.append(category_id)
    if city_norm:
        clauses.append("o.city_norm = ?")
        params.append(city_norm)
    if unit and unit != "unknown":
        clauses.append("pi.unit = ?")
        params.append(unit)
    if exclude_plan_id is not None:
        clauses.append(
            "o.id NOT IN (SELECT offer_id FROM plan_items WHERE plan_id = ?)"
        )
        params.append(exclude_plan_id)
    if exclude_offer_id is not None:
        clauses.append("o.id != ?")
        params.append(exclude_offer_id)

    rows = db.execute(
        f"""SELECT o.id, o.price, o.currency, o.price_type, o.seller_id, o.city, o.url
            FROM plan_items pi
            {" ".join(joins)}
            WHERE {" AND ".join(clauses)}""",
        params,
    ).fetchall()

    # Aggregate per seller using median (not min) so a seller's single cheap
    # accessory does not drag down the market median.
    by_seller: dict[str, list[dict[str, Any]]] = {}
    anonymous: list[dict[str, Any]] = []
    for r in rows:
        if r["seller_id"] and r["seller_id"] == exclude_seller_id:
            continue
        if not is_valid_kzt_price(r["price"], r["currency"], r["price_type"]):
            continue
        entry = {"id": r["id"], "price": r["price"], "city": r["city"], "url": r["url"]}
        sid = r["seller_id"]
        if sid is None:
            anonymous.append(entry)
        else:
            by_seller.setdefault(sid, []).append(entry)

    peers: list[dict[str, Any]] = []
    for entries in by_seller.values():
        entries.sort(key=lambda x: (x["price"], x["id"]))
        seller_med = round(float(median(e["price"] for e in entries)), 2)
        rep = entries[len(entries) // 2]
        peers.append(
            {
                "id": rep["id"],
                "price": seller_med,
                "city": rep["city"],
                "url": rep["url"],
            }
        )
    peers.extend(anonymous)
    peers.sort(key=lambda x: (x["price"], x["id"]))

    prices = [p["price"] for p in peers]
    med = round(float(median(prices)), 2) if len(prices) >= 3 else None
    scope: dict[str, Any] = {}
    if category_id is not None:
        scope["category_id"] = category_id
    if city_norm:
        scope["city"] = city_norm
    if unit and unit != "unknown":
        scope["unit"] = unit
    if fts_expr:
        scope["query"] = True
    return {
        "count": len(peers),
        "median": med,
        "min": prices[0] if prices else None,
        "max": prices[-1] if prices else None,
        "scope": scope,
        "examples": peers[:5],
    }


def _discount_pct(price: float | None, peer_median: float | None) -> float | None:
    if price is None or peer_median is None or peer_median <= 0:
        return None
    return round((peer_median - price) / peer_median * 100, 1)


def resale_calc(
    price: float | None,
    resale_price: float,
    costs: float = 0.0,
    shipping: float = 0.0,
    min_profit: float = 0.0,
) -> dict[str, Any]:
    total_costs = costs + shipping
    out: dict[str, Any] = {
        "resale_price": resale_price,
        "costs": costs,
        "shipping": shipping,
        "break_even_purchase": round(resale_price - total_costs, 2),
        "max_purchase": round(resale_price - total_costs - min_profit, 2),
    }
    if price is not None and price > 0:
        invested = price + total_costs
        profit = round(resale_price - invested, 2)
        out["break_even_resale"] = round(invested, 2)
        out["profit"] = profit
        out["roi_pct"] = round(profit / invested * 100, 1) if invested > 0 else None
        out["margin_pct"] = (
            round(profit / resale_price * 100, 1) if resale_price > 0 else None
        )
    return out


def search_plan(
    db: sqlite3.Connection,
    plan_id: int,
    *,
    query: str = "",
    queries: list[str] | None = None,
    decision: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    include_unpriced: bool = False,
    city: str | None = None,
    category_id: int | None = None,
    seller_type: str | None = None,
    exclude_plan_id: int | None = None,
    sort: str = "price_asc",
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    plan_row(db, plan_id)
    if exclude_plan_id is not None:
        if exclude_plan_id == plan_id:
            raise ValueError("exclude_plan_id must differ from plan_id")
        plan_row(db, exclude_plan_id)
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ValueError("min_price must be <= max_price")

    joins = ["JOIN offers o ON o.id = pi.offer_id"]
    where = ["pi.plan_id = ?"]
    params: list[Any] = [plan_id]

    if decision == "favorite":
        where.append("pi.favorite = 1")
    elif decision == "hidden":
        where.append("pi.hidden = 1")
    elif decision == "all":
        pass
    elif decision in ("pending", "match", "check", "exclude"):
        where.append("pi.hidden = 0 AND pi.decision = ?")
        params.append(decision)
    else:
        where.append("pi.hidden = 0")

    if query and queries:
        raise ValueError("Specify either query or queries, not both")
    search_terms = queries if queries else ([query] if query.strip() else None)
    fts_match: str | None = None
    if search_terms:
        fts_match = _fts_expr(search_terms)
        if not fts_match:
            return {
                "plan_id": plan_id,
                "total": 0,
                "offset": offset,
                "limit": limit,
                "has_more": False,
                "peer_median": None,
                "peer_count": 0,
                "items": [],
            }
        joins.append("JOIN search s ON s.rowid = o.id")
        where.append("s.search MATCH ?")
        params.append(fts_match)

    if exclude_plan_id is not None:
        where.append("o.id NOT IN (SELECT offer_id FROM plan_items WHERE plan_id = ?)")
        params.append(exclude_plan_id)

    if min_price is not None or max_price is not None:
        price_conds = [VALID_KZT_SQL]
        if min_price is not None:
            price_conds.append("o.price >= ?")
            params.append(min_price)
        if max_price is not None:
            price_conds.append("o.price <= ?")
            params.append(max_price)
        joined = " AND ".join(price_conds)
        where.append(
            f"(({joined}) OR NOT {VALID_KZT_SQL})"
            if include_unpriced
            else f"({joined})"
        )

    city_norm: str | None = None
    if city and city.strip():
        city_norm = normalize(city.strip())
        where.append("o.city_norm = ?")
        params.append(city_norm)
    if category_id is not None:
        where.append("o.category_id = ?")
        params.append(category_id)
    if seller_type:
        where.append("o.seller_type = ?")
        params.append(seller_type)

    order_map = {
        "price_asc": (
            f"CASE WHEN {VALID_KZT_SQL} THEN 0 ELSE 1 END ASC, "
            "o.price ASC, COALESCE(o.created_ts, o.first_seen) DESC, o.id DESC"
        ),
        "price_desc": (
            f"CASE WHEN {VALID_KZT_SQL} THEN 0 ELSE 1 END ASC, "
            "o.price DESC, COALESCE(o.created_ts, o.first_seen) DESC, o.id DESC"
        ),
        "newest": "o.created_ts IS NULL ASC, COALESCE(o.created_ts, o.first_seen) DESC, o.id DESC",
        "oldest": "o.created_ts IS NULL ASC, COALESCE(o.created_ts, o.first_seen) ASC, o.id ASC",
        "discovered": "o.first_seen DESC, o.id DESC",
    }
    order_sql = order_map.get(sort, order_map["price_asc"])
    join_sql = " ".join(joins)
    where_sql = " AND ".join(where)

    total = int(
        db.execute(
            f"SELECT COUNT(*) FROM plan_items pi {join_sql} WHERE {where_sql}",
            params,
        ).fetchone()[0]
    )
    rows = db.execute(
        f"""SELECT
                o.id, o.title, o.price, o.previous_price, o.currency, o.price_type,
                o.city, o.district, o.category_id, o.seller_id, o.seller_type,
                o.status, o.promoted, o.created_time, o.url, o.photos,
                o.version, o.first_seen, o.last_seen,
                pi.decision, pi.note, pi.favorite, pi.hidden, pi.unit,
                pi.duplicate_of, pi.reviewed_version,
                (SELECT h.price FROM history h WHERE h.offer_id = o.id ORDER BY h.version ASC LIMIT 1) AS initial_price
            FROM plan_items pi
            {join_sql}
            WHERE {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?""",
        [*params, limit, offset],
    ).fetchall()

    seller_counts = dict(
        db.execute(
            """SELECT o.seller_id, COUNT(*)
               FROM plan_items pi JOIN offers o ON o.id = pi.offer_id
               WHERE pi.plan_id = ? AND o.seller_id IS NOT NULL
               GROUP BY o.seller_id""",
            (plan_id,),
        ).fetchall()
    )
    peers = _peer_stats(
        db,
        plan_id,
        fts_expr=fts_match,
        category_id=category_id,
        city_norm=city_norm,
        exclude_plan_id=exclude_plan_id,
    )
    med = peers["median"]

    items: list[dict[str, Any]] = []
    for r in rows:
        valid_price = is_valid_kzt_price(r["price"], r["currency"], r["price_type"])
        card: dict[str, Any] = {
            "id": r["id"],
            "title": r["title"][:120],
            "price": r["price"],
            "currency": r["currency"],
            "city": r["city"],
            "decision": r["decision"],
            "photos_total": len(json.loads(r["photos"])),
            "url": r["url"],
        }
        if r["district"]:
            card["district"] = r["district"]
        if r["created_time"]:
            card["created_time"] = r["created_time"]
        if r["status"].lower() != "active":
            card["status"] = r["status"]
        if r["promoted"]:
            card["promoted"] = True
        if r["price_type"] and r["price_type"] != "price":
            card["price_type"] = r["price_type"]
        if r["seller_type"]:
            card["seller_type"] = r["seller_type"]
        if r["seller_id"] and seller_counts.get(r["seller_id"], 0) > 1:
            card["same_seller_count"] = seller_counts[r["seller_id"]]
        if r["note"]:
            card["note"] = r["note"]
        if r["favorite"]:
            card["favorite"] = True
        if r["unit"] != "unknown":
            card["unit"] = r["unit"]
        if r["reviewed_version"] is not None and r["reviewed_version"] < r["version"]:
            card["stale"] = True
        if (
            r["previous_price"] is not None
            and r["price"] is not None
            and r["previous_price"] != r["price"]
        ):
            card["previous_price"] = r["previous_price"]
        if (
            r["initial_price"] is not None
            and r["price"] is not None
            and r["initial_price"] != r["price"]
        ):
            card["initial_price"] = r["initial_price"]
        if valid_price and med is not None:
            card["discount_pct"] = _discount_pct(r["price"], med)
        items.append(card)

    decision_counts = dict(
        db.execute(
            "SELECT decision, COUNT(*) FROM plan_items WHERE plan_id = ? AND hidden = 0 GROUP BY decision",
            (plan_id,),
        ).fetchall()
    )

    return {
        "plan_id": plan_id,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < total,
        "decision_counts": decision_counts,
        "peer_median": med,
        "peer_count": peers["count"],
        "peer_scope": peers["scope"],
        "items": items,
    }


def get_offers(
    db: sqlite3.Connection,
    plan_id: int,
    offer_ids: list[int],
    *,
    query: str = "",
    resale_price: float | None = None,
    costs: float = 0.0,
    shipping: float = 0.0,
    min_profit: float = 0.0,
    max_description_chars: int = DEFAULT_MAX_DESC_CHARS,
) -> dict[str, Any]:
    plan_row(db, plan_id)
    unique_ids = list(dict.fromkeys(offer_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    rows = db.execute(
        f"""SELECT o.*, pi.decision, pi.note, pi.favorite, pi.hidden,
                   pi.unit, pi.duplicate_of, pi.reviewed_version
            FROM plan_items pi
            JOIN offers o ON o.id = pi.offer_id
            WHERE pi.plan_id = ? AND o.id IN ({placeholders})""",
        [plan_id, *unique_ids],
    ).fetchall()
    by_id = {int(r["id"]): r for r in rows}

    found: list[dict[str, Any]] = []
    missing: list[int] = []
    for oid in unique_ids:
        r = by_id.get(oid)
        if r is None:
            missing.append(oid)
            continue
        hist = [
            dict(h)
            for h in db.execute(
                "SELECT version, seen_at, price, title, status FROM history WHERE offer_id = ? ORDER BY version ASC",
                (oid,),
            ).fetchall()
        ]
        same_seller = 0
        if r["seller_id"]:
            same_seller = int(
                db.execute(
                    "SELECT COUNT(*) FROM plan_items pi JOIN offers o ON o.id = pi.offer_id "
                    "WHERE pi.plan_id = ? AND o.seller_id = ?",
                    (plan_id, r["seller_id"]),
                ).fetchone()[0]
            )
        fts_match = _fts_expr([query]) if query.strip() else None
        peers = _peer_stats(
            db,
            plan_id,
            fts_expr=fts_match,
            category_id=r["category_id"],
            city_norm=r["city_norm"] or None,
            unit=r["unit"],
            exclude_offer_id=oid,
            exclude_seller_id=r["seller_id"],
        )
        valid_price = is_valid_kzt_price(r["price"], r["currency"], r["price_type"])
        comparison = {
            **peers,
            "discount_pct": _discount_pct(r["price"], peers["median"])
            if valid_price
            else None,
        }
        photos_list = json.loads(r["photos"])
        full_desc: str = r["description"] or ""
        desc = full_desc[:max_description_chars]
        entry: dict[str, Any] = {
            "id": r["id"],
            "version": r["version"],
            "title": r["title"],
            "description": desc,
            "price": r["price"],
            "previous_price": r["previous_price"],
            "currency": r["currency"],
            "price_type": r["price_type"],
            "city": r["city"],
            "region": r["region"],
            "district": r["district"],
            "category_id": r["category_id"],
            "seller_id": r["seller_id"],
            "seller_type": r["seller_type"],
            "same_seller_count": same_seller,
            "status": r["status"],
            "promoted": bool(r["promoted"]),
            "created_time": r["created_time"],
            "last_refresh_time": r["last_refresh_time"],
            "url": r["url"],
            "params": json.loads(r["params"]),
            "photos_total": len(photos_list),
            "decision": r["decision"],
            "note": r["note"],
            "favorite": bool(r["favorite"]),
            "hidden": bool(r["hidden"]),
            "unit": r["unit"],
            "duplicate_of": r["duplicate_of"],
            "history": hist,
            "comparison": comparison,
        }
        if len(full_desc) > max_description_chars:
            entry["description_truncated"] = True
            entry["description_length"] = len(full_desc)
        if resale_price is not None:
            entry["resale"] = resale_calc(
                r["price"] if valid_price else None,
                resale_price,
                costs=costs,
                shipping=shipping,
                min_profit=min_profit,
            )
        found.append(entry)

    return {"plan_id": plan_id, "offers": found, "missing": missing}


def save_reviews(
    db: sqlite3.Connection, plan_id: int, items: list[dict[str, Any]]
) -> dict[str, Any]:
    plan_row(db, plan_id)
    saved: list[int] = []
    errors: list[dict[str, Any]] = []
    for item in items:
        oid = item["offer_id"]
        row = db.execute(
            "SELECT o.version FROM plan_items pi JOIN offers o ON o.id = pi.offer_id "
            "WHERE pi.plan_id = ? AND pi.offer_id = ?",
            (plan_id, oid),
        ).fetchone()
        if row is None:
            errors.append(
                {"offer_id": oid, "error": f"Offer {oid} not in plan {plan_id}"}
            )
            continue
        dup = item.get("duplicate_of")
        if dup is not None and dup == oid:
            errors.append(
                {"offer_id": oid, "error": "duplicate_of cannot reference itself"}
            )
            continue

        updates: list[str] = ["reviewed_version = ?"]
        vals: list[Any] = [int(row["version"])]
        for col in ("decision", "note", "unit", "duplicate_of"):
            if col in item and item[col] is not None:
                updates.append(f"{col} = ?")
                vals.append(item[col])
        for col in ("favorite", "hidden"):
            if col in item and item[col] is not None:
                updates.append(f"{col} = ?")
                vals.append(1 if item[col] else 0)
        vals.extend([plan_id, oid])
        db.execute(
            f"UPDATE plan_items SET {', '.join(updates)} WHERE plan_id = ? AND offer_id = ?",
            vals,
        )
        saved.append(oid)
    return {"saved": saved, "errors": errors, "saved_count": len(saved)}
