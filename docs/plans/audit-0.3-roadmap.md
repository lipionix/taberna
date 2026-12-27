# План: разгрузка `market/`, фиксы 0.2.x и дорожная карта 0.3.0

План фиксирует переход к **чистому двухступенчатому каскаду** (минимальные детерминированные фильтры + вся семантика на стороне хост-ИИ), подтверждённые баги и продуктовые улучшения с главным фокусом на **интерактивный поиск и историю объявлений**.

> Фоновый мониторинг (`worker`, алерты `events`, внешние уведомления) **не в текущем приоритете** и вынесен в отложенный backlog; решения по эвристикам не усложняются ради автономного `worker`.

## Цель и скоуп

- **Цель**:
  1. Убрать источник бесконечных ложных срабатываний — разгрузить `src/taberna/market/` от хрупкого NLP по свободным описаниям, авто-экстрактора `model` и `has_other_price`-гейта, переписав/удалив устаревшие тесты (Батч 1).
  2. Исправить подтверждённые баги сбора, фильтрации, `plan(replace=...)` и администрирования (Батч 2).
  3. Ускорить `catalog.py`, облегчить `views` и добавить локальный регрессионный дифф по `.private/evals/` (Батч 3).
  4. Снизить расход токенов MCP в 2–2.5 раза и улучшить UX интерактивного поиска (Батч 4, требует согласования контракта MCP).
  5. Усилить аналитику истории объявлений (`history`, `created_time`, квартили) и защиту от перекупов (Батч 5, контракт + БД v4).
  6. Расширить интерактивный поиск (мульти-город, справочник категорий) и зафиксировать отложенный backlog (Батч 6).
- **Явно вне скоупа**:
  - Серверные/локальные LLM и категорийные словари/бренды в `src/taberna/`.
  - Бесконечное допиливание regex-эвристик под формулировки в описаниях объявлений.
  - Развитие фонового `worker` и доставки уведомлений на текущем этапе.
  - Изменение контракта MCP, схемы БД или добавление зависимостей без явного согласования.

## Инварианты

Соблюдаются «Продуктовые аксиомы» и «Ключевые инварианты» из [AGENTS.md](../../AGENTS.md), плюс:
- **Двухступенчатый каскад**: Ступень 1 (`market/`) держит только дешёвые, стабильные и предсказуемые правила (`Config.rules`, структурные поля OLX, очевидные сигналы заголовка, базовую защиту черновой медианы). Всю тонкую семантику описаний, модели, оговорки и цены в тексте разбирает Ступень 2 (хост-ИИ через `offers()` → `review_batch()`).
- **Охват > фильтрация**: фильтры `results()` (`seller_type`, `min_price`/`max_price`) применяются *после* расчёта аналогов и не сужают пул `peers`.
- **Жёсткие запреты плана сильнее `stale`**: устаревший разбор не возвращает в `check` лот, уже исключённый `Config.rules` или заголовком.
- **Покрытие ветвей ≥ 90%** (`fail_under = 90`) и полная синхронность `instructions.md`, `guides.py`, `docs/ARCHITECTURE.md`, `docs/MCP_REFERENCE.md`, `tests/mcp_contract.snapshot.json`.

---

## Батч 1 — Разгрузка `market/` до чистого каскада *(убирает ~250–300 строк хрупких регулярок)*

- [x] **1.1. Убрать `has_other_price()` и `_BACKGROUND` как гейт `match → check`**
  - Файлы: `src/taberna/market/evidence.py` (строки 501–506, 550–581), `src/taberna/market/selection.py` (строки 509–520).
  - Правка: удалить `_BACKGROUND`, параметр `sale_only` и функцию `has_other_price()`; перестать выкидывать `match → check` из-за упоминаний сумм в описании.
  - Оставить: `price_mentions(offer)` как чистую отображаемую подсказку для хост-ИИ в `brief()`/`offer()` и `queue.py`.

- [x] **1.2. Упростить детекцию состояния до `title`/`params.` и убрать тяжёлый NLP по описаниям**
  - Файлы: `src/taberna/market/evidence.py` (строки 115, 143–155, 229–249), `src/taberna/market/selection.py` (строки 244–270, 471–475, 490–498).
  - Удалить:
    - 20-строчный маскировщик отрицаний в `evidence.py:229-249` (включая мёртвую ветку на строке 237);
    - `_INDIRECT`, `_DESCRIPTION_PARTS` и ветки `possible_fault` / `description`-only fault;
    - нейтрализатор `selection.py:471-475` и регекс «трещины / под замену / есть нюансы / из минусов» (`selection.py:490-498`).
  - Оставить:
    - прямое исключение неисправных лотов **только по `title` и `params.`** (`на запчасти`, `не работает`, `неисправен`, `сломан`, `broken`/`faulty`);
    - минимальный позитивный check `_WORK` для `rules.require_working=true`, убрав ложное срабатывание на `рабочее время / дни / часы` (`evidence.py:115`).
  - Проверить `queue.py` (`ambiguous` lane) и `catalog.py` (`signal`): при удалении `possible_fault`/`description`-fault упростить или перенаправить слот в `uncertain`/`relevance`, обновить `docs/ARCHITECTURE.md`.

- [x] **1.3. Удалить универсальный авто-экстрактор `model` и отвязать дефолт `compare_keys=("model",)`**
  - Файлы: `src/taberna/market/evidence.py` (строки 119–130, 257–278, 365–404), `src/taberna/market/pricing.py` (строки 24–27), `src/taberna/market/selection.py` (строки 305–327), `src/taberna/instructions.md`, `src/taberna/guides.py`, `docs/ARCHITECTURE.md`.
  - Удалить: `_ROMAN`, `_UNIT_TOKEN`, `_PAREN_CODE`, `_SIZE_W`, `_SIZE_L`, `_HYPHEN_MODEL`, `_PLAIN_MODEL`, логику subsumption и `_prefer_title_model`.
  - Правка привязок:
    - В `pricing.compare_keys(plan)`: при `rules is None` возвращать `()` (широкое сравнение по `price_unit` с уже существующим предупреждением), а не `("model",)`. Группировка по модели задаётся явно через `Config.rules.extract` + `compare_keys` или через `review_batch` от хост-ИИ.
    - В `selection._is_decisive_mismatch`: убрать ветку жёсткого `exclude` по inferred-`model`.

- [x] **1.4. Минимальные точечные правки оставшихся базовых утилит `market/`**
  - `evidence.py` (`_MIXED`, `_fold_mixed`, строки 16–27): добавить казахские буквы `[а-яәғқңөұүһі]`.
  - `selection.py` (`_intent`, строки 169–176): синхронизировать `"только обмен"` с `pricing.market_price` (реагировать на `\bтолько\s+обмен\b` и при наличии `price` → `check`, иначе `exclude`).
  - `evidence.py` (`is_monthly_price`, строки 515–529): оставить как защиту черновой медианы, но в описании (без `RENTAL`) не считать помесячной ценой рассрочку (`рассрочк\w*|кредит\w*|kaspi|каспи|на\s+\d+\s+мес`), если сумма платежа явно меньше полной цены (`payment <= price * 0.65`).

- [x] **1.5. Переписать / почистить тесты и синхронизировать документацию**
  - Удалить или переписать устаревшие тесты хрупких регулярок (авто-`model`, `has_other_price`, `_BACKGROUND`, `possible_fault`, 20-строчные отрицания) в `tests/test_market.py`, `tests/test_selection.py`, `tests/test_queue.py`, `tests/test_acceptance.py`.
  - Обновить `src/taberna/instructions.md`, `src/taberna/guides.py`, `docs/ARCHITECTURE.md` и выполнить `make docs-sync`.

---

## Батч 2 — Исправления сбора, выдачи, `plan(replace)` и администрирования (без смены контракта MCP)

- [x] **2.1. `stale` и `reviewed` не перетирают жёсткий `exclude`**
  - Файлы: `src/taberna/catalog.py` (строки 96–101), `src/taberna/ingest.py` (строки 122–141).
  - Правка: переводить в `check` только при `a["decision"] != "exclude"`. В `ingest.py` в SQL-подзапросе `reviewed` учитывать `reviews.revision = plans.revision`.

- [x] **2.2. `_queue_missing_details` пропускает все статусы из `UNAVAILABLE`**
  - Файл: `src/taberna/crawl.py` (`_queue_missing_details`, строки 464–485).
  - Правка: заменить `status is not 'unavailable'` на `coalesce(json_extract(body,'$.status'), '') not in ({placeholders})` со всеми статусами из `UNAVAILABLE`, чтобы `inactive`/`removed`/`expired` не тратили HTTP-бюджет на каждом `full`-проходе.

- [x] **2.3. Фильтры `min_price`/`max_price` через `sortable_price` и точный `unpriced_excluded`**
  - Файл: `src/taberna/catalog.py` (`_visible` строки 244–257, `_cards` строки 370–386).
  - Правка: использовать `market.sortable_price(item, profile=profile)` для ценовых фильтров (защита от чужих валют вроде `500 USD` и заглушек `1 ₸ arranged`); уточнить `unpriced_excluded` для `group="check"`, не засчитывая `exclude` и домашние `match`.

- [x] **2.4. Сохранять `checked`, `full`, `baseline` и `coverage` при `plan(replace=...)` без смены `SCOPE_FIELDS`**
  - Файлы: `src/taberna/api.py` (строки 107–115), `src/taberna/crawl.py` (`_latest_run` строки 122–128), `src/taberna/catalog.py` (`pool` строки 108–112, `snapshot` строка 515).
  - Проблема: правка только `rules` или финансовых полей сохраняет `items`, но обнуляет `checked`/`full` и скрывает `coverage`/`gaps` последнего прохода.
  - Правка: при неизменных `SCOPE_FIELDS` сохранять `checked`, `full`, `baseline` и согласованно сохранять видимость последнего `full` + последующих `retry` (`unfinished_full` и `unresolved_details` в `pool()`). Инкремент `revision` оставить при смене `rules`/`criteria`, чтобы старые `reviews` становились `stale`.

- [x] **2.5. Безопасные транзакции, понятные ошибки `mark()`, `doctor` и `_compile_safe_regex`**
  - `src/taberna/catalog.py` (`offer_detail` строка 586, `offers_batch` строка 717): заменить безусловный `db.execute("begin")` на `if not db.in_transaction: db.execute("begin")`.
  - `src/taberna/api.py` (`mark`, строки 277–296): при отсутствии оффера в плане возвращать понятную ошибку с подсказкой `plan_id` (как в `offer_detail`).
  - `src/taberna/ops.py` (`doctor`, строки 214–228): добавить `curl_version` и проверку совместимости (`>= 7.83` для `%header{retry-after}`).
  - `src/taberna/schemas.py` (`_NESTED_QUANTIFIER` строка 24, `_compile_safe_regex` строка 589): усилить защиту от вложенных групп с квантификаторами (`((a|b)+)+`) и дублирующихся альтернаций.

---

## Батч 3 — Инженерная база и производительность (без смены контракта MCP и схемы БД)

- [ ] **3.1. Локальный регрессионный дифф по живым архивам (`scripts/eval_diff.py`, `make eval-diff`)**
  - Read-only утилита поверх `.private/evals/*/db.sqlite.gz`: прогоняет `assess()`, `quote()` и `order_pending()`, сравнивает два снимка/бейзлайна и выводит таблицу переходов `match ↔ check ↔ exclude` с примерами заголовков.
  - Цель `eval-diff` в `Makefile` (безопасно пропускается, если `.private/evals` отсутствует).

- [ ] **3.2. Производительность `catalog.py` и облегчение `views`**
  - `offers_batch` (`src/taberna/catalog.py`, строка 739): группировать `matches` по `_comparable_key` (как в `_cards()`).
  - `_find_reposts` (`src/taberna/catalog.py`, строки 596–615): сократить повторные `normalize()` на длинных описаниях.
  - `views` (`src/taberna/catalog.py`, строка 869): хранить сжатый `base64(zlib)` в существующей колонке `body TEXT` (не ломая `db.validate_schema` для старых бэкапов) и чистить истёкшие `views` также при чтении курсора.

---

## Батч 4 — Токеномика и UX интерактивного поиска в MCP *(требует согласования контракта MCP)*

- [ ] **4.1. Компактные карточки (`brief()`) для всех групп при `results(..., compact=True)`**
  - Файлы: `src/taberna/catalog.py`, `src/taberna/market/queue.py`, `src/taberna/api.py`, `src/taberna/schemas.py`.
  - Распространить `brief()` на `match`, `check`, `exclude`, `all`, `unpriced` при `compact=True` (с `url` и `duplicate_of` где нужно), оставив `compact=False` для полных карточек. Ожидаемая экономия: **50–60% токенов ответов** (вместо 48–52 KB на вызов).

- [ ] **4.2. Фильтр `seller_type` в `results()`**
  - Файлы: `src/taberna/api.py`, `src/taberna/catalog.py`, `src/taberna/schemas.py`.
  - Добавить `seller_type: Literal["private", "business"] | None = None` в `results()` (применяется после расчёта аналогов, не сужая `peers`).

- [ ] **4.3. Контрактные доработки `offer_detail.gaps` и `mark.note`**
  - `src/taberna/catalog.py` (`offer_detail`, строка 696) + `src/taberna/schemas.py` (`OfferOut`, строка 524): парсить `json.loads(row["payload"])` в `gaps`, добавить `LIMIT` (`OFFER_LIST_LIMIT`) и `gaps_total`.
  - `src/taberna/api.py` (`mark`, строки 277–296): добавить `max_length=2000` для `note` с разрешением пустой строки `""`.

- [ ] **4.4. Лёгкий сигнал «витрина / многопозиционный прайс» в `brief()`**
  - Файлы: `src/taberna/market/evidence.py`, `src/taberna/market/queue.py`, `src/taberna/catalog.py`.
  - Простая отображаемая подсказка (не гейт!), если в описании ≥3 разных сумм в `price_mentions`, чтобы агент не тратил `offers()`/`offer_photos()` на прайс-листы магазинов.

- [ ] **4.5. Оптимизация стартового размера MCP-схем (~16.5K токенов)**
  - Файлы: `src/taberna/schemas.py`, `src/taberna/instructions.md`, `src/taberna/guides.py`.
  - Сократить дублирующиеся `Field(description=...)` в выходных `TypedDict` (`OfferOut`, `PlanOut`, `ResultsOut`) и вынести редкие детали из `instructions.md` в `taberna://guide/*`. После правок: `make docs-sync` и `make mcp-smoke`.

---

## Батч 5 — Аналитика истории объявлений и борьба с перекупами *(согласование контракта + БД v4)*

- [ ] **5.1. Сигналы истории объявления из `history` и `created_time` (0 HTTP)**
  - Файлы: `src/taberna/catalog.py`, `src/taberna/market/queue.py`, `src/taberna/schemas.py`.
  - Вычислять и показывать `initial_price`, `price_dropped_pct`, `price_changes_count` (из `history`) и `age_days` (по `created_time`) в `offer()`, `offers()` и опционально в `brief()`.

- [ ] **5.2. Квартили цен (`p25`, `p75`) и ликвидность (`median_time_to_unavailable`)**
  - Файлы: `src/taberna/market/pricing.py`, `src/taberna/catalog.py`, `src/taberna/schemas.py`.
  - Добавить `p25`/`p75` в `ComparisonInfo` при `count >= 4` и `median_time_to_unavailable_days` по закрытым сопоставимым аналогам (с явным предупреждением, что исчезновение ≠ продажа).

- [ ] **5.3. Кросс-аккаунтный `desc_hash` (миграция БД v3 → v4)**
  - Файлы: `src/taberna/db.py`, `src/taberna/ingest.py`, `src/taberna/catalog.py`, `src/taberna/market/pricing.py`.
  - Хранить `desc_hash` (SHA-256 нормализованного описания ≥80 символов) с индексом в `offers`: `O(1)`-поиск перепостов в `_find_reposts`, пометка перепостов в `results()` и дедупликация копипастных аккаунтов одного перекупа в `pricing._collect_examples`.

- [ ] **5.4. Глобальный `seller_offers_total` и массовое скрытие продавца**
  - Файлы: `src/taberna/catalog.py`, `src/taberna/api.py`, `src/taberna/db.py`.
  - Показывать общее число активных объявлений продавца во всей базе (`seller_offers_total`) и добавить возможность скрыть все лоты продавца в плане (`mark(..., hide_seller=True)` или `hidden_sellers`).

---

## Батч 6 — Развитие интерактивного поиска 0.3.0+ и отложенный backlog *(отдельное согласование)*

- [ ] **6.1. Мульти-город (не только Алматы)**
  - Опциональный `city_id: PositiveInt = 1` в `Config` + справочник городов РК (`/geo-encoder/`); динамический `MarketProfile` вместо захардкоженного `city_id=1`, включая `mode="resale"` в выбранном городе.

- [ ] **6.2. Локальный справочник дерева категорий OLX**
  - Опциональный локальный кэш категорий из GraphQL-эндпоинта (`docs/OLX-KZ-API.md`) как CLI `taberna categories` / MCP-ресурс `taberna://categories`.

- [ ] **6.3. Отложено (Post-0.3 backlog)**:
  - Интерактивный экспорт шортлиста (`taberna report <plan_id>` в автономный HTML/Markdown и/или MCP App-виджет).
  - Доставка уведомлений из фонового `worker` (`TABERNA_ON_EVENT` / `notify-send` / webhook через `curl`, строго вне MCP) — когда фоновый мониторинг станет востребован.
  - Реестр `PROVIDERS` в `src/taberna/providers/__init__.py` для подключения других площадок.

---

## Тесты и проверки

- **Батч 1**: переписать/почистить тесты в `tests/test_market.py`, `tests/test_selection.py`, `tests/test_queue.py`, `tests/test_acceptance.py` под упрощённый каскад; добавить тесты на: `price_mentions` без `has_other_price`-гейта, `title`/`params.`-only дефекты, `rules=None` → `compare_keys=()`, `рабочее время` (не `working`), казахский `_fold_mixed`, «только обмен» с ценой, рассрочка Kaspi (`<= 0.65 * price` vs `≈ price`). Проверка: `make docs-sync && make test-fast && make lint`.
- **Батч 2**: регрессионные тесты в `tests/test_crawl.py`, `tests/test_search.py`, `tests/test_ops.py`, `tests/test_contract.py`.
- **Батч 3**: тест `scripts/eval_diff.py` на фикстуре + локальный `make eval-diff`, тест сжатых `views` + `db.validate_schema`.
- **Батчи 4–6**: `make docs-sync`, `make mcp-smoke`, `tests/test_contract.py`; при БД v4 — миграции v1/v2/v3 → v4 и `backup`/`restore` в `tests/test_recovery.py`.
- **Финал каждого этапа**: `make check` + независимый read-only ревью (`reviewer`).

## Definition of Done

1. `CHANGELOG.md` (`## [Unreleased]`), anti-drift документации (`docs/ARCHITECTURE.md`, `PROJECT_STATE.md`, `make docs-sync`), чистый `git status`, `make check`, коммит без `Co-authored-by`.
2. Если менялся `src/taberna/` — напомнить перезапустить `taberna` MCP в IDE.
3. По завершении реализации удалить этот файл из `docs/plans/` (или перенести исторический отчёт в `docs/archive/`).
