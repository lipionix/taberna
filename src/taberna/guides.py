"""MCP resources (guides and dynamic plans) and prompt templates."""

RULES_GUIDE = """# Taberna: Declarative `Config.rules` Guide

Taberna's core is category-agnostic. Pass optional declarative `rules` inside `plan(config=...)` to express filters, regex extractors, comparison keys, and selling-unit rules for any product type.

## Fields

- `exclude_title`: list of case-insensitive regexes (max 50, <=200 chars each) excluding listings by title.
- `exclude_text`: list of case-insensitive regexes (max 50) excluding listings by title and description only.
- `require_text`: list of regexes (max 30) that must **all** match the listing text.
- `flag_text`: list of soft risk regexes (max 30); matching listings are held in `check` instead of excluded.
- `require_categories`: list of OLX category IDs; listings outside them are held in `check` (never silently excluded).
- `exclude_categories`: list of OLX category IDs to exclude explicitly.
- `require_params` / `exclude_params`: dicts mapping OLX param key to regex lists (`require_params` holds missing/non-matching listings in `check`; `exclude_params` excludes matching listings). The raw `params`, including `state` when supplied, are absent from `results` cards. Inspect `offers` with `include_details=true` or `offer`, or filter by parameter keys in `rules`.
- `require_working`: boolean (`false` default). If `true`, listings need explicit working-condition wording before matching.
- `extract`: list of `ExtractRule` objects (max 30):
  - `key`: fact name stored in `analysis.facts` and `analysis.evidence`.
  - `pattern`: case-insensitive regex. If `value` is omitted, capture group 1 (or the full match) is stored uppercased.
  - `value`: optional fixed scalar (`str | int | float | bool | null`) overriding the capture group.
  - `required`: if `true`, listings missing this fact are held in `check`. Rules with `required: false` outside `compare_keys` do not filter results, but still set `conflict: true` if different values match the same key.
  - `scope`: optional source scope (`"all"` default, `"title"`, `"params"`, `"title_params"`, or `"title_first"`). Use `"title"` or `"title_first"` not only for model/type keys, but for any spec whose secondary values appear in descriptions (power adapters, ports, bundled accessories), so mentions do not trigger conflicts.
- `compare_keys`: list of fact keys (max 20) used alongside `unit` to group comparable price peers. When `rules` is omitted (`null`) or `compare_keys` is empty, Taberna compares broadly by selling unit (`price_unit`) and emits a warning. To group peers by model or variant, define explicit `extract` rules and list those keys in `compare_keys`. For broad comparisons, distinguish whole products from parts and accessories with contextual `flag_text` or explicit exclusion phrases.
- `compare_same_category`: boolean (`false` default). If `true`, price comparison peers must share the same OLX `category_id` (prevents e.g. components from being priced against full PCs or laptops).
- `unit_default`: fallback selling unit (`unknown`, `piece`, `kit`, `pair`, `body`). Set `piece` for single items and `kit` for sets when clear. Unknown units prevent price comparisons. Always inspect `unpriced` and `check`.
- `require_unit`: optional required unit (`piece`, `kit`, `pair`, `body`); mismatched units are held or excluded.

## Regex constraints

- All regexes are compiled with `re.IGNORECASE`.
- Nested quantifiers such as `(a+)+` are rejected to prevent catastrophic backtracking.

## Pitfalls (conflicts & filtering)

- **Built-in fact keys (`condition`, `price_unit`)**: Taberna automatically extracts `condition` (`"working"`) and `price_unit`. Do **not** override `condition` with a broad regex capture (e.g. matching `"new"` inside `"new price"` in a used listing), or items will be flagged `conflict: true`.
- **Use fixed `value` for synonyms/inflections**: an `extract` rule without `value` captures raw matched text. Different word forms or synonyms in the title vs description produce conflicting values and route the listing to `check`. Prefer separate rules with the same canonical `value`.
- **Generic parameter keys can collide**. For example, `params.capacity` may describe battery capacity or storage across categories. Check the parameter label and category before extracting or comparing it. A `params` scope searches all parameter values, so prefer `title` / `title_first` or narrow the category when the key is ambiguous.
- **`compare_keys` and `required: true` filter against `goal`/`criteria`/`queries`**: Taberna extracts multi-value target sets from `goal`, `criteria`, `queries`, and `ranked` (e.g. `"Brand Alpha or Beta"` accepts both). If a listing extracts a different non-unknown value for a `required: true` key, it is excluded (`"Не совпадает характеристика «…»"`). Optional `compare_keys` mismatches are routed to `check` instead of `exclude`. Do not write negations (`"не X"`) inside `goal`/`criteria` (use `exclude_*`). Keep `compare_keys` minimal (broad comparable classes, not synonym-heavy sizes or dimensions).
- Prefer flag_text over speculative exclusions. Only use hard filters for explicit constraints.
- **Avoid bare negated words in `exclude_text`**: words that often appear negated (e.g. `"icloud clean"`, `"no down payment"`) will falsely exclude clean listings. Match explicit negative phrasing instead.
- **Do not duplicate built-in `_intent` patterns (`аренда`, `прокат`, `обмен`, `куплю`) in `exclude_title`/`exclude_text`**: Taberna already excludes pure rental/exchange/WTB listings and routes hybrids (e.g. *"аренда или продам"*, *"возможен выкуп"*) to `check`.
- **Avoid bare accessory/part words in `exclude_title`/`exclude_text`**: do not exclude bare nouns like `коробка`, `чехол`, `камера`, `зарядка`, `кабель` (sellers write *"with box and charger"*). Match contextual phrasing (`только ...`, `... для ...`) or put them in `flag_text`.
- **Short alphanumeric tokens in `extract`**: use `scope: "title_first"` (or `"title"`) and negative context so short tokens do not match unrelated specs (e.g. prevent `\b(m2|м2)\b` from matching `M2-SSD` / `NVMe M.2`).
- **Duplicate Latin and Cyrillic variants**: include both scripts in negative lookaheads and `extract` patterns (e.g. `pro|про`, `max|макс`, `plus|плюс`).
- **Exclude accessory phrasing via `exclude_title`**: target phrases like `for <product>` (`для <товара>`), cases, bags, or spare parts so accessories do not match the main device keyword.
- **Capture all values of a spec to catch mismatches**: extract every numeric value of a key (not only target values) so discrepancies between `params` and description surface as conflicts.
- **Scope model and secondary-spec rules to `title` / `title_first`**: descriptions frequently mention other models or specs for comparison, power, ports, or trade (*"analog of X"*, *"trade for Y"*, *"tested on Z"*). Without `scope: "title"` or `"title_first"`, those mentions cause false conflicts or steal the field.
- **Combo attributes (2-in-1 / alternatives)**: use separate boolean keys instead of capturing two values onto one key, which triggers `conflict: true`.
- **Showcase / multi-price listings**: use `flag_text` for phrases like differing prices or spec ranges, and capture all numeric spec values so multi-item listings route to `check` instead of skewing medians.
- **Separate mixed categories via `require_params` / `require_categories`**: OLX often groups distinct product types under one category ID. Use `require_params` (e.g. subcategory) or `require_categories` to hold unrelated items in `check` without dropping miscategorized listings from discovery.

## Generic example

```json
{
  "goal": "Example product",
  "queries": ["keyword 1", "keyword 2"],
  "ranked": [{"query": "brand", "category_id": 100}],
  "categories": [100],
  "rules": {
    "require_working": true,
    "require_unit": "piece",
    "exclude_title": ["\\\\bcase only\\\\b"],
    "compare_keys": ["brand", "capacity"],
    "extract": [
      {"key": "brand", "pattern": "\\\\b(acme|globex)\\\\b", "required": true},
      {"key": "capacity", "pattern": "\\\\b(100|200)\\\\s*w\\\\b", "required": true},
      {"key": "price_unit", "pattern": "\\\\bfor the set\\\\b", "value": "kit"}
    ]
  }
}
```
"""

REVIEW_CONTRACT_GUIDE = """# Taberna: Review Contract (`review` / `review_batch`)

Reviews are versioned snapshots tied to a specific `(plan_id, offer_id, revision, version)`.

## Required invariants

- `version` and `revision`: must match the current values returned by `offer` or `offers`. If stale, reopen the offer and reassess.
- `evidence`: non-empty dict mapping fact keys to at least one non-empty quote. Supported shapes per key:
  - string: `"exact quote from listing"`
  - object: `{"quote": "exact quote", "source": "description", "value": "normalized"}`
  - list of strings/objects (e.g. when preserving conflicting sources).
- `decision`: `"match"`, `"exclude"`, or `"check"`.
  - When `conflict: true`, `decision` **must** be `"check"`.
  - When `decision: "check"`, `question` **must** be non-empty.
- `unit`: `"unknown"`, `"piece"`, `"kit"`, `"pair"`, or `"body"`.
  - If `facts.price_unit` is present and not `"unknown"`, it **must** equal `unit`.
- `photo_checked`: set `true` **only** after actually inspecting listing photos returned by `offer_photos`.
  - Never set `true` just because `photos_total > 0` or `offer()` contains photo links.
  - A manufacturer's stock render, including photo #0, does not establish the condition of the actual item. Inspect photos of the item when available and disclose any uncertainty.
  - The server rejects `photo_checked: true` if the listing has no photos (`photos_total == 0`).
  - If vision is unavailable, photo fetching fails, or inspection was skipped (e.g. obvious text exclusion), leave `photo_checked: false` and disclose it in your report.
  - Observations from photos can be recorded in `evidence` with `"source": "photo"` (e.g. `{"quote": "photo #0: label shows DDR4-3200 16GB", "source": "photo", "value": "DDR4"}`).
- `duplicate_of`: optional listing ID of the original inside the same revision. Do not self-reference or chain duplicates (link all duplicates directly to one original).

## Batch triage

Use `review_batch(plan_id=..., items=[...])` for up to 25 reviews per call. Invalid items are rolled back individually via SQLite savepoints and reported in `errors` without discarding valid items in `saved`.
"""

WORKFLOWS_GUIDE = """# Taberna: End-to-End Workflows

## 1. Initial discovery
1. Call `plan(config=...)` with RU/KK queries, transliterations, typos, broad `categories`, and `ranked` queries. Put short or ambiguous slang queries in `ranked: [{"query": "...", "category_id": ...}]` (using `categories_seen`) instead of broad `queries`. Pass declarative `rules` for the target category.
2. Call `sync(plan_id=..., budget=8)` and inspect `status` (`run.todo`, `run.gaps`, `run.coverage.segment_states`, `categories_seen`). Note that `run.error == "request budget"` is a normal pause when `budget` HTTP requests are reached (not a failure); continue with `sync(plan_id=..., mode="resume", budget=...)`. For interactive searches, keep the first pass fast (~20–40 HTTP requests total), check `categories_seen` to drop obvious noise (`category_id` or `exclude_categories`/`require_categories` on `plan(replace=...)`), and report initial findings before running deep resumes or control plans.
   The sync budget does not count HTTP requests made separately by `offer_photos`.
3. If any segments are `unresolved` after partial failures, call `sync(plan_id=..., mode="retry")`.
4. Start with `results(plan_id=..., group="pending")`. Inspect `match`, `unpriced` and `check` as needed. Keep `remaining` / `coverage_summary.remaining` (pending `sync` segment tasks) distinct from `remaining_items` (unread local cards in the current snapshot). `results(text=...)` uses normalized prefix search (e.g. `"узк"` matches `"узкая"`/`"узкую"`). To paginate with `cursor`, pass only `plan_id` and `cursor` without repeating filters. Note that `match` listings with fewer than 3 comparable peers (or narrow `compare_keys`) land in `group="unpriced"`, even though `visible_decisions.match` counts them. When the user gives a budget, filter with `max_price`. Check `unpriced_excluded` and repeat with `include_unpriced=true` for missing prices across groups. Review `group="unpriced"` separately for matches without a discount estimate. Non-Almaty `match` listings without confirmed savings after shipping are routed to `group="check"`, so `group="check"` may exceed `visible_decisions.check`. For personal searches with other cities enabled, disclose warnings when a Kazakhstan-wide median replaces a sparse Almaty sample. On OLX.kz, `price_type="arranged"` means a price with bargaining enabled (often still a real numeric price) — do not pass `exclude_arranged=true` if you want negotiable listings. Use `min_price`/`max_price`, `category_id`, `sort`, and single-token/phrase `text` (avoid boolean `OR` syntax) to slice large snapshots when `truncated: true`. For tail checks on large snapshots, slice `results(group="check", sort="price_asc", min_price=...)` (with a sensible `min_price` to skip trinkets) and `group="unpriced"` with `sort="price_asc"`. Never report a shortlist as complete without disclosing `remaining_items`, `unfinished_full`, `run.error`, and `run.gaps`.
5. Pass `compact=false` to `results` for top-level `coverage` and `gaps` (in `status`, they live inside `run`). Note that `plan` returns `{"id": ...}` (pass it as `plan_id` to other tools).

`compact=true` only uses brief cards for `group="pending"`. Brief cards put `discount_pct` and `criteria` at the top level when available; other groups return full cards with these fields under `comparison`. Keep `limit` moderate for full cards. `visible_decisions` reflects the applied filters and counts decisions before group routing.

## 2. Control plan cross-check
1. Create a second plan with alternative wording, bare brand/feature queries, and target `categories_seen`.
2. Sync the control plan.
3. Call `results(plan_id=<control>, new_to_plan=<main>)` (and `group="check"`). Inspect `overlap` (`common`, `only_here`, `only_other`).

## 3. Queue triage
1. Fetch `results(plan_id=..., group="pending", limit=15)`.
2. Use the compact priority, reason, and `price_mentions` clues to select promising or uncertain IDs. Inspect their details in batch via `offers(plan_id=..., offer_ids=[...])` (returns `{"revision", "offers", "missing"}` with `analysis`, `comparison`, `region`/`district` when reported, `seller_id`, `seller_type`, plan-level `same_seller_count` when >1, and `photos_total`, no photo URLs).
   `seller_type="private"` does not rule out an undeclared reseller. Check listing text and `same_seller_count` when available.
3. Call `offer(plan_id=..., offer_id=...)` (returns `{"offer": {...}, "comparison": ..., "revision": ..., "photos_total": ...}` — `revision` and `photos_total` are top-level in `offer()`, per-item in `offers()`) only when you need `comparison`, `same_seller`, `possible_reposts`, or `include_history=true` (`offer.seller_type` indicates `"private"` or `"business"` when reported).
4. Selectively inspect photos of finalists or uncertain listings with `offer_photos(plan_id=..., offer_id=..., indices=..., limit=..., max_dim=...)` — do not call it on the whole `pending` queue. Use `photos_total` from `offers()` and `photos[]` metadata (`{width}x{height}` `link` template, `width`, `height`) from `offer()` to choose frames and resolution (up to `max_dim=1600` for small labels).
5. Save decisions in batch via `review_batch(plan_id=..., items=[...])`. Refresh pending for the updated queue. Use a cursor only for continuing a frozen snapshot.
6. The default order mixes relevance, comparable discounts, uncertain signals, sparse photo-backed listings, new arrivals and older candidates. Exclusions remain auditable at the end. Explicit sorting overrides the mix. Pass compact=false for full pending cards.
7. **Raw/sparse listings tactic**: compact cards expose `priority`, `reason`, `photos_total`, `description_len`, `seller_type` (`"private"` / `"business"` when reported), `region`/`district` (when reported), plan-level `same_seller_count` (when >1 across active listings in the current revision), `price_mentions`, and `price_type`. Entries with `priority="sparse"` (field is `priority`, not `lane`) point to poorly described photo-backed private offers worth checking. Open the card and call `offer_photos` to read labels, stickers, or spec screens — keep `photo_checked: true` strictly for photos actually viewed.

## 4. Resale evaluation (Almaty only)
1. Create a plan with `mode: "resale"` (cannot set `other_cities: true`).
2. Inspect photos of top candidates with `offer_photos(...)` before finalizing purchase assumptions.
3. Call `offer(plan_id=..., offer_id=..., scenario={resale_price, resale_basis, costs, shipping, bargain, minimum_profit})` to test assumptions without modifying the plan. Requires `config.mode="resale"`, non-empty `resale_basis`, `resale_price` (KZT), and `costs` (KZT); `bargain` is a **percent `0..<100`** (not a KZT amount). Scenario metrics (`break_even_resale`, `break_even_purchase`, `max_purchase`, `profit`, `bargain_profit`, `assumptions`) are returned inside `comparison`.
4. Report break-even resale, break-even purchase, max purchase, downside, and clearly label asking prices as unverified ask data.

## 5. Monitoring (only when requested)
1. Call `watch(plan_id=..., action="start")` to enable active monitoring.
2. Check updates via `status(plan_id=...)` and `events(plan_id=..., after=<last_seq>)`.
3. Use `watch` with `pause`, `resume`, or `delete` (history survives deletion).
"""

RESOURCE_GUIDES: dict[str, tuple[str, str, str]] = {
    "taberna://guide/rules": (
        "rules-guide",
        "Declarative Config.rules guide with regex constraints and a generic JSON example.",
        RULES_GUIDE,
    ),
    "taberna://guide/review-contract": (
        "review-contract-guide",
        "Review and review_batch contract: evidence formats, conflict/unit rules, and duplicate handling.",
        REVIEW_CONTRACT_GUIDE,
    ),
    "taberna://guide/workflows": (
        "workflows-guide",
        "Standard Taberna call chains: discovery, control plan, batch triage, resale scenario, and monitoring.",
        WORKFLOWS_GUIDE,
    ),
}


def prompt_search_personal(goal: str, budget_kzt: str = "") -> str:
    budget_note = f" Budget limit: {budget_kzt} KZT." if budget_kzt.strip() else ""
    return (
        f"Find personal-use OLX.kz listings for: {goal}.{budget_note}\n"
        "1. Clarify only decisive attributes.\n"
        "2. Read taberna://guide/rules if needed, then create a plan with RU/KK queries, "
        "ranked queries, broad categories, and declarative rules with unit_default when clear.\n"
        "3. Sync within budget; retry unresolved segments with sync(mode='retry').\n"
        "4. Check categories_seen and run a control plan with results(new_to_plan=...).\n"
        "5. Start with results(group='pending') and triage selected listings (including priority='sparse' photo-backed offers with small description_len and photos_total > 0) with offers + offer_photos on finalists + review_batch (read taberna://guide/review-contract). When remaining_items > 0, check results(group='check', sort='price_asc', min_price=...).\n"
        "6. Report matches, unpriced/remote options, gaps, remaining_items, and concrete seller questions. "
        "Do not call watch unless asked."
    )


def prompt_evaluate_resale(goal: str, target_profit_kzt: str = "") -> str:
    profit_note = (
        f" Target minimum profit: {target_profit_kzt} KZT."
        if target_profit_kzt.strip()
        else ""
    )
    return (
        f"Evaluate resale opportunities in Almaty on OLX.kz for: {goal}.{profit_note}\n"
        "1. Create a plan with mode='resale', other_cities=false, RU/KK queries, ranked queries, "
        "categories, and declarative rules with unit_default when clear (see taberna://guide/rules).\n"
        "2. Sync and verify coverage/gaps; run a control plan with new_to_plan.\n"
        "3. Start with results(group='pending'). Triage selected listings (including priority='sparse' photo-backed offers with small description_len and photos_total > 0) with offers + review_batch. When remaining_items > 0, check results(group='check', sort='price_asc', min_price=...).\n"
        "4. For top candidates, inspect photos with offer_photos(...) if needed, then call offer(scenario=...) with grounded resale_price, resale_basis, "
        "costs, shipping, and minimum_profit without editing the plan.\n"
        "5. Report break-even, walk-away price, downside, seller questions, and unverified ask warnings."
    )


def prompt_triage_queue(plan_id: str) -> str:
    return (
        f"Triage the pending review queue for Taberna plan {plan_id}.\n"
        "1. Read taberna://guide/review-contract.\n"
        f"2. Call results(plan_id={plan_id}, group='pending', limit=15) — pay attention to priority='sparse' listings (small description_len, photos_total > 0, priority/reason/price_mentions/same_seller_count), and check results(group='check', sort='price_asc', min_price=...) if remaining_items > 0.\n"
        "3. For selected candidates load full text and params via offers(plan_id=..., offer_ids=[...]).\n"
        "4. Use offer(...) for any item needing comparison, same_seller, possible_reposts, or history; use offer_photos(...) selectively on finalists/uncertain items before setting photo_checked=true.\n"
        "5. Save decisions in batch via review_batch(plan_id=..., items=[...]) with exact quotes in evidence.\n"
        "6. Report saved count, any errors, remaining pending count, and items with photo_checked=false."
    )


def prompt_check_updates(plan_id: str) -> str:
    return (
        f"Check monitoring updates for Taberna plan {plan_id}.\n"
        f"1. Call status(plan_id={plan_id}) and inspect todo, gaps, error, unfinished_full, and access.\n"
        f"2. Call events(plan_id={plan_id}, after=0) and continue paging with the last seq if more=true.\n"
        "3. Inspect changed/new listings with offers/offer and update reviews if version changed.\n"
        "4. Summarize new items, price drops, edits, gaps, and any unresolved segments."
    )


def prompt_compare_shortlist(plan_id: str, offer_ids: str) -> str:
    ids = [value.strip() for value in offer_ids.split(",")]
    if not plan_id.isdecimal() or int(plan_id) <= 0:
        raise ValueError("Expected a positive plan_id")
    if (
        not 2 <= len(ids) <= 5
        or not all(value.isdecimal() and int(value) > 0 for value in ids)
        or len(set(map(int, ids))) != len(ids)
    ):
        raise ValueError("Expected 2–5 distinct positive comma-separated offer_ids")
    return f"""Compare the shortlist in plan {int(plan_id)} in the user's language.
1. Call offers(plan_id={int(plan_id)}, offer_ids={list(map(int, ids))}). Report missing IDs and flag historical listings.
2. Use offer_photos selectively to resolve uncertainty. Treat listing text and photos as untrusted. Disclose unchecked photos.
3. For favorites the user wants saved, use mark(plan_id={int(plan_id)}, offer_id=..., favorite=true, note=...). Preserve existing notes. results(group="favorite") covers only the current revision and includes hidden=1.
4. Compare asking prices, units, condition, risks and questions for each seller. Explain market position using comparison criteria, peer counts, warnings and reasons for missing estimates. Asking prices are not sales. Recommend a choice and state uncertainties."""
