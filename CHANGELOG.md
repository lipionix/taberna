# Changelog

Все заметные изменения в Taberna фиксируются в этом файле.
Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), версионирование — [Semantic Versioning](https://semver.org/lang/ru/).

## [Unreleased]

## [0.4.0] - 2026-12-31

Большая перезагрузка проекта: выкинули всё лишнее, переписали ядро компактно и починили то, что реально мешало искать выгодные лоты на OLX.kz.

### Что изменилось по сути

- **Проще кодовая база.** Вместо громоздкого DSL и десятков модулей осталось 6 компактных файлов — код легко читать, править и тестировать.
- **Честные цены и медиана.** В фильтрах и сортировке больше не вылезают доллары, «обмен», `1 ₸` и проданные лоты. Медиана считается по похожим активным объявлениям в том же городе, а один магазин с кучей мелочи больше не занижает среднюю цену.
- **Поиск работает по-человечески.** Поиск и фильтрация идут прямо в SQLite + FTS5: понимают русские падежи («видеокарта» находит «видеокарту»), опечатки RU/KK/EN и города в любом регистре («алматы» = «Алматы»).
- **Не только Алматы.** В плане теперь можно задать любой город, область, район или радиус, а поиск по всему Казахстану больше не качает Алматы дважды.
- **Парсер стал живучим.** Обрыв сети или таймаут не сжигают очередь страниц, случайный редирект не блокирует базу навсегда (а если словили блок — есть `taberna unblock`), большие выдачи дробятся аккуратно и без дублей.
- **Живая проверка актуальности.** Через `sync(verify_ids=[...])` можно точечно проверить финалистов на OLX и сразу отсеять проданные или снятые объявления.
- **Больше пользы в карточках и CLI.** Видны реальная дата публикации, район, прошлая цена и ROI/маржа при перепродаже; длинные SEO-описания больше не забивают контекст ИИ. Удаление плана вынесено в отдельный безопасный инструмент `delete_plan`. В терминале появились `taberna watch` (отлов новых лотов и падений цены), `taberna unblock` и `--save-dir` для сохранения фото.
- **Без потери данных.** Старая база `v4` мигрирует на `v5` автоматически, история цен и заметки сохраняются.

## [0.3.0] - 2026-12-27

### Добавлено

- Оформлен публичный релиз `0.3.0`: обновлён `README.md` (баннер `docs/assets/banner.jpg`, Mermaid-схема архитектуры, дисклеймер, таблицы инструментов и групп `results`), добавлены `[project.urls]` в `pyproject.toml`, `docs/assets/*` включены в `sdist`, удалены неиспользуемые `TypedDict` (`RunState`, `Analysis`) в `src/taberna/types.py`, заменены локальные `file://`-ссылки в `docs/archive/LIVE_AUDIT.md`.
- Локальные инструменты трассировки и архивирования полевых симуляций MCP (`scripts/mcp_tap.py`, `scripts/eval_archive.py` с подкомандами `pack`, `list`, `show`, `compare`, `unpack`): санитизация base64-изображений, раздельные корзины ошибок (`protocol`/`tool`/`upstream`), безопасный WAL-снимок `data.sqlite` в `db.sqlite.gz`, хранение строго в `.private/evals/`; опциональная связка `--trace` / `MCP_TAP_TRACE` и поддержка многоблочных ответов с изображениями в `scripts/client.py`; обновлены плейбук `field-eval` и `AGENTS.md` (без изменений `src/taberna/` и MCP-контракта).
- Сводка `plans` по текущей редакции, возраст проверки в `plans`, `status` и `results`, промпт `compare_shortlist` для сравнения 2–5 объявлений.
- Фильтр `results(include_unpriced=true)` сохраняет лоты без цены при заданном бюджете. По умолчанию число пропущенных видно в `unpriced_excluded`. Карточки показывают критерии сравнения и причины отсутствия оценки. Курсоры прежнего формата требуют обновить выдачу.
- Кэш `offer_photos` в памяти процесса на 15 минут с ограничениями в 32 фото и 20 МиБ. Фикстуры и блокировка доступа обходят кэш.
- В `offer` (`OfferSummary`) продублировано поле `photos_total` (при сохранении верхнеуровневого `OfferOut.photos_total`).
- В `status` (`StatusOut`, а также в ответе `sync`) добавлены лёгкие SQL-счётчики `items_in_scope` и `pending_reviews` без пересчёта прайсинга.
- Сигналы и триаж плохо оформленных объявлений (поверх `MarketProfile`, без миграции БД v3 и изменений контракта `TOOLS`): в `_card()` и компактном `brief()` добавлены `photos_total`, `description_len` и условные `same_seller_count` (>1), `price_type` (`arranged`/`exchange`) и компактный список `price_mentions` (до 3 уникальных строк по ≤40 символов); в `market/queue.py` выделен 1 слот полосы `sparse` в 15-карточном `pending` для скудных непроверенных лотов с фото (в `resale` с приоритетом коридора `0.15..0.85 * resale_price`, в `personal` — одиночных продавцов); в `market/evidence.py` добавлено распознавание контекстных цен без валюты (`цена`, `отдам за`, `продам за`, `стоимость`, `бағасы`) с защитой от склейки цифр, чужих валют и дублей; обновлены `instructions.md` и `guides.py`.
- Изоляция провайдера площадки в `src/taberna/providers/` (`base.py` — протокол `MarketplaceProvider`, `NormalizedListing`, `PageResult`, `MalformedResponse`, `MalformedListing`; `olx_kz.py` — чистая реализация `OLX_KZ` без I/O и SQLite) и профиль рынка `MarketProfile` (`src/taberna/market/profile.py`, дефолт `OLX_KZ_PROFILE`). Контракт MCP, схема SQLite v3 и формат `offers.body` сохранены без изменений.
- Инструмент `offer_photos` (MCP и CLI) для выборочной загрузки и осмотра фотографий объявлений (`ImageContent` в MCP, метаданные без base64 в CLI) с проверкой HTTPS-доменов `apollo.olxcdn.com`, `Content-Type`, magic bytes (`image/jpeg`, `image/png`, `image/webp`) и лимитов размера, без сохранения бинарников в SQLite.
- Единый агентный пайплайн для Antigravity и Codex: плейбуки `.agents/skills/` (`plan-handoff`, `field-eval`, `audit-backlog`, `project-hygiene`), секция эстафеты в `PROJECT_STATE.md`, разделение `docs/plans/` и `docs/archive/`, цели `make setup` и `make mcp-smoke`, расширенный pre-commit хук и автоматические anti-drift проверки документации и реального stdio-протокола MCP.

### Изменено

- Разгружен модуль `src/taberna/market/` до чистого двухступенчатого каскада (удалено ~300 строк хрупких регулярок): убраны `has_other_price()` / `_BACKGROUND` (теперь `price_mentions` передаются только подсказкой без понижения `match → check`), авто-экстрактор `model` и дефолт `compare_keys=("model",)` (при `rules=None` сравнение идёт широко по `price_unit` с предупреждением), а также сложный NLP-анализ описаний (`possible_fault`, 20-строчный маскировщик отрицаний, `description`-only неисправности). Очевидные неисправности исключаются только по `title` и `params.*`; улучшена обработка казахского `_fold_mixed`, «рабочее время/дни/часы», «только обмен» с ценой и рассрочки Kaspi (`payment <= price * 0.65`). Обновлены `instructions.md`, `guides.py`, `docs/ARCHITECTURE.md` и `docs/MCP_REFERENCE.md`.

- Уточнены описания `results` и MCP-гайды. В них отмечены область действия `compact`, фильтры `visible_decisions`, коллизии ключей `params`, ограничения `seller_type`, проверка фото и раздельный учёт HTTP-запросов `sync` и `offer_photos`.

- Агентные доки сведены к единым источникам правды: карта модулей и поведение сбора — только `docs/ARCHITECTURE.md`, команды — `make help`, `AGENTS.md` и `PROJECT_STATE.md` сокращены примерно вдвое и втрое (меньше токенов в каждом ходе агента), плейбуки ссылаются на DoD в `AGENTS.md` вместо его копий. Тест документации проверяет, что каждая цель `Makefile` описана для `make help`; отчёт покрытия пропускает полностью покрытые файлы.

### Исправлено

- Батч 2 и исправления по итогам полевых симуляций (без смены входного контракта `TOOLS` и схемы БД v3):
  - **`catalog.py`, `ingest.py`**: `stale`-ревью и `reviewed`-уведомления больше не перебивают жёсткий `exclude`; в `ingest._notify()` проверка `reviewed` учитывает `reviews.revision = plans.revision`.
  - **`crawl.py`**: `_queue_missing_details` пропускает все статусы из `market.UNAVAILABLE` (`removed`, `inactive`, `unavailable`, `deleted`, `disabled`, `expired`), не тратя бюджет на повторные `detail`-запросы.
  - **`catalog.py`**: фильтры `min_price`/`max_price` используют `market.sortable_price()` (защита от чужих валют, заглушек `1 ₸ arranged` и `exchange` с `price=0`); уточнён подсчёт `unpriced_excluded` для `check`/`match`/`remote`/`unpriced`.
  - **`api.py`**: `plan(replace=...)` при неизменных `SCOPE_FIELDS` сохраняет `checked`, `full`, `baseline` и переносит `runs.revision`, сохраняя `coverage`/`gaps`/`unfinished_full` при переводе старых `reviews` в `stale`; `mark()` при отсутствии лота в плане возвращает понятную ошибку с `plan_id` и подсказкой других планов.
  - **`catalog.py`**: устранён SQLite WAL `database is locked` при параллельных вызовах `results()` (разделение read-снапшота и `BEGIN IMMEDIATE` для записи `views`); в `offer_detail()` и `offers_batch()` добавлена защита `if not db.in_transaction: db.execute("begin")`; в `_card()`, `brief()` и `offers_batch()` добавлены гео-поля `region` и `district` (когда непустые) для различения тёзок населённых пунктов.
  - **`ops.py`, `schemas.py`**: `doctor` возвращает `curl_version` и `curl_ok` (`>= 7.83`); `_compile_safe_regex` усилен сканером скобок/квантификаторов против произвольно вложенных квантификаторов и дублирующихся альтернаций.
  - **`instructions.md`, `guides.py`, `docs/MCP_REFERENCE.md`**: добавлены ориентир быстрого первого `sync` (`~20–40` запросов), использование `categories_seen`, уточнения семантики `unpriced`/`match`/`evidence` и гео-полей `region`/`district`.

- Цитаты о дефектах очищаются от HTML-тегов и не обрывают слова. Формулировки «продам [товар] на запчасти» в описании получают прямой сигнал для проверки; общие слова о повреждении дают только мягкий сигнал, с учётом отрицаний.

- Перевод `condition="faulty"` только из `description` в `check` вместо жёсткого `exclude`:
  - **`market/evidence.py`**: `_fault_signals()` сохраняет оконный контекст (`before + match + after`) для `faulty` вне заголовка (`description` и `params.*`).
  - **`market/selection.py`**: жёсткий `exclude` остаётся для `faulty` в `title`/`params.*` и явных правил `rules.exclude_*`; `faulty` только из `description` возвращает `check` с причиной *«В описании упомянута неисправность»*.
  - **`catalog.py`, `market/queue.py`**: компактные карточки получают `signal` с `certainty: "description"` для `description`-`faulty`; в `_priority()` добавлен штраф `-3`, а слот `ambiguous` ограничен `certainty: "weak"`.
  - **`instructions.md`, `guides.py`**: добавлен запрет дублировать встроенные слова `_intent` (`аренда`, `прокат`, `обмен`, `куплю`) в `exclude_title`/`exclude_text` и описание `signal.certainty`.

- Исправления P0–P2 по итогам полевых симуляций на `ff4a4b9` (схема БД v3 и входные сигнатуры `TOOLS` без изменений):
  - **P0 (`market/pricing.py`)**: при переданном `rules` и пустом `compare_keys: []` больше не подставляется дефолт `("model",)` — сравнение идёт широко по единице продажи с явным предупреждением; дефолт `("model",)` остаётся только для `rules is None`.
  - **P1 (`providers/olx_kz.py`, `schemas.py`, `catalog.py`, `market/queue.py`)**: добавлено аддитивное опциональное поле `seller_type` (`"private" | "business" | None`) из булева `raw["business"]` OLX.kz (валидация в `normalize_listing`, проброс в `OfferSummary`, `_card`, `brief` и `offers`).
  - **P1 (`catalog.py`)**: `results(text=...)` нормализует запрос через `market.normalize()` перед FTS5-поиском; `same_seller_count` считается по всем активным (`not UNAVAILABLE`) строкам текущей редакции плана и доступен в `offers()`.
  - **P2 (`market/evidence.py`, `catalog.py`, `schemas.py`, `guides.py`, `instructions.md`)**: нормализация типографских кавычек/дюймов `″`/`“`/`”` → `"` до `NFKC`; в ошибке несовпадения фильтров `cursor` перечисляются расходящиеся поля; уточнены описания `remaining`/`remaining_items`, `run.error="request budget"` и `compare_keys`.
  - **Оснастка (`scripts/client.py`, `scripts/mcp_tap.py`)**: `client.py --save-images` сохраняет фото как `p{plan_id}_o{offer_id}_idx{loaded_index}.{ext}` без перезаписи; `mcp_tap.py` не помечает штатную паузу `"request budget"` как `upstream_error`.

- Рефакторинг архитектуры, универсальности и границ слоёв (без изменений контракта MCP `TOOLS` и схемы БД v3):
  - **Транспорт и 429-безопасность (`source.py`, `photos.py`, `db.py`, `ops.py`)**: добавлен единый `fixture_path()` (отклоняет пустой `TABERNA_FIXTURE`), общий `_parse_retry_after()` и `Limited(retry_after=...)`; `offer_photos` сохраняет `settings.retry` при HTTP 429 и блокирует повторные запросы до истечения дедлайна без `curl`; таблица `settings` переведена на `db.read_access`/`db.set_access`, а `source.fetch()` не коммитит чужую транзакцию.
  - **Цена и провайдер (`market/pricing.py`, `crawl.py`)**: единый `sortable_price()` переиспользован в `catalog.py` и `market/selection.py`; `market_price()` и `sortable_price()` согласованно отбрасывают `arranged` с `price <= 1`; `provider` прокинут во все хелперы `crawl.py` (`_gaps`, `plan_summary`, `status`, `_select_run`, `_finish_run_if_done`), удалена ветка `if provider is OLX_KZ`.
  - **Параметризация `MarketProfile` и оптимизация `catalog.py`**: добавлены `is_unknown_city()`, `norm_repost_title()` (`evidence.py`) и `classify_offer()` (`selection.py`); `profile` прокинут через `ingest._alerts`, `selection._intent`/`_check_rules` и весь `catalog.py` (включая кэш `_assessment`, `order_pending` и `brief`); убраны захардкоженные `"Алматы"`/`"РК"` в `quote()` и `api.plan()`. В `offers_batch()` добавлен батчевый запрос `offer_ids` для out-of-scope ID вместо N+1; `offer_detail()` переиспользует один SQL-запрос по `seller_id` для `same_seller`, `same_seller_total` и `_find_reposts`; `snapshot()` больше не коммитит чужую транзакцию.
  - **Границы и очередь (`db.py`, `ops.py`, `api.py`, `app.py`, `market/queue.py`, `instructions.md`)**: `TABLES`, `JSON_COLUMNS` и `validate_schema()` вынесены в `db.py` (плюс `chmod 0o600` после инициализации БД); `SCOPE_FIELDS` и внутренние хелперы (`read_plan`, `run_sync`, `load_offer_photos`) вынесены в `api.py` (убраны прямые импорты `connect`/`plan_row`/`crawl`/`photos` из `app.py`); в `market/queue.py` мягкий штраф сервисных заголовков расширен на KK/EN (`жөндеу`, `қызмет`, `бөлшек`, `repair`, `service`, `parts`); сокращены повторы в `instructions.md`.

- Фиксы P0–P2 по итогам 4 живых `field-eval` прогонов на `olx.kz` (архивы в `.private/evals/`):
  - **P0.1 (`market/selection.py`)**: несовпадение необязательных `compare_keys` больше не исключает лот — такие расхождения переводятся в `check`; жёсткий `exclude` сохранён только для `required: true` правил и выведенных серий модели (`rules is None`).
  - **P0.2 (`catalog.py`)**: ограничена длина `comparison.examples` в `offer()` (`OFFER_LIST_LIMIT = 20`) и `offers()` (до 3 примеров) при сохранении полного `comparison.count`.
  - **P0.3 (`market/selection.py`)**: убран гейт `price_unit not in (None, "unknown")` перед `has_other_price()`, чтобы расхождение цены в поле и тексте переводило `match` в `check` даже без `unit_default`.
  - **P1.1 (`catalog.py`)**: `results(..., compact=true)` для групп `!= "pending"` теперь убирает пустые `None`-поля `resale` из `comparison`.
  - **P1.2 (`instructions.md`, `guides.py`, `schemas.py`)**: добавлены ограничения `mode: "personal" | "resale"`, лимит `extract.pattern` (200 символов) и совет по комбо-атрибутам, `conflict: bool`, порог ≥3 аналогов для `group="match"` vs `group="unpriced"`, и значение `price_type="arranged"`; синхронизировано описание `compare_keys` в `taberna://guide/rules`.
  - **P1.3 (`catalog.py`)**: ошибка `offer(plan_id, offer_id)` теперь подсказывает, в каких других планах существует этот `offer_id`.
  - **P2.1 (`scripts/client.py`)**: исправлен `--help` (код 0), добавлены `--resource <uri>` и `--save-images <dir>` с явным сообщением о том, что CLI не отображает изображения.
  - **P2.2 (`market/pricing.py`)**: в `comparison.reason` явно указан минимальный порог `(нужно ≥3)` / `Меньше 3 независимых аналогов`.

- MCP UX hardening для слабых моделей и lazy/codemode-харнессов: первые ≤120 символов docstring всех 13 инструментов в `api.py` теперь содержат обязательные аргументы, числовые лимиты, ключевые поля ответа и признак локальности/HTTP; в `instructions.md` расширены `Quick signatures` до всех 13 инструментов и добавлены правила по бюджету (`max_price` + `group="unpriced"`), дедупликации планов (`new_to_plan`) и запрету скрывать `remaining_items` / `unfinished_full` (синхронизировано с `guides.py`); в `scripts/gen_mcp_docs.py` экранирован `|` в описаниях инструментов; добавлен регрессионный тест префиксов `[:120]` в `tests/test_contract.py`.
- Многозначные цели (`goal` / `criteria` / `queries` / `ranked`) с правилами `ExtractRule` больше не теряются при извлечении целевых фактов (`requested_facts` возвращает кортежи значений, `_scope_matches` всегда разрешает `source="plan"`, а `selection.py` и `queue.py` поддерживают кортежи через `target_values`). Явные формулировки дефекта в тексте (`есть нюанс/минус/дефект/проблем`, `из минусов`) переводят `match` в `check` даже при `require_working=false`.
- MCP-сервер (`_StrictMCPServer` в `app.py`) теперь отклоняет неизвестные верхнеуровневые аргументы инструментов с `ToolError` и перечнем допустимых параметров, а в `input_schema` всех инструментов выставляется `additionalProperties: false`.
- Уточнены `instructions.md`, `guides.py` и docstrings `api.py`: `priority="sparse"` вместо `sparse lane` с перечнем полей компактной карточки, контракт `offer(scenario=...)` (`config.mode="resale"`, обязательный `resale_basis`, `bargain` как процент `0..<100`), предупреждения о голых словах аксессуаров и коротких токенах в `extract`, явная пометка о 0 HTTP-запросах для локальных чтений и памятка по сигнатурам `plan`/`sync`/`results`.

- Сортировка `sort="price_asc"` и `sort="price_desc"` в `catalog.py` теперь использует `_sortable_price()` поверх `MarketProfile` и опускает в конец нулевые цены, `arranged` с `price <= 1`, `exchange`, `None` и чужие валюты.
- Возвратная форма `«требуется ремонт»` (и её отрицание `«не требуется ремонт»`) теперь корректно распознаётся как сигнал неисправности в универсальных эвристиках `market/evidence.py`.
- `analysis["reason"]` при противоречиях теперь перечисляет конфликтующие ключи и уникальные значения в пределах 100 символов `queue.brief()`; при заданных `rules` нерелевантные ключи больше не попадают в `question` / `conflict_keys`.
- Задокументирована маршрутизация иногородних `match`-лотов без подтверждённой экономии в `group="check"` (`WORKFLOWS_GUIDE`, описание `ResultsOut.visible_decisions`) и расширены тесты граничных случаев порта `:443` для `offer_photos`.

## [0.2.0] - 2026-12-27

### При обновлении с 0.1.0

- В `results(group="pending")` по умолчанию 15 коротких карточек. Для ссылок, фактов и сравнения передавайте `compact=false`. Явный `limit` по-прежнему задаёт размер страницы. Получите новый курсор после обновления.
- Правило `exclude_text` проверяет заголовок и описание. Для структурированных полей используйте `exclude_params`. Категорийные правила задаются в `Config.rules`. Проверьте сохранённые планы на предмет жёстких фильтров.
- SQLite автоматически переходит с v1/v2 на v3 при первом открытии. Сначала [создайте резервную копию](README.md#служба-и-данные) старой версией.

### Добавлено

- Очередь первичного разбора с учётом релевантности, скидок, спорных сигналов, возраста карточек, разнообразия продавцов и подтверждённых разборов. Автоматические исключения доступны в конце, недоступные объявления остаются в истории.
- Пакетные `offers` и `review_batch`, режим `sync(mode="retry")`, фильтры и сортировка `results`, ресурсы и промпты MCP.
- Команда `taberna --version`, сверка версии пакета, CLI и MCP при сборке, генерация [справочника MCP](docs/MCP_REFERENCE.md) и снимка контракта.
- Офлайн-проверка `scripts.measure_queue` и [сравнение на 1 354 объявлениях](docs/QUEUE_EVALUATION.md).

### Изменено

- Приоритеты проекта закреплены в [ТЗ](docs/SPEC.md). Сначала учитывается охват, затем порядок разбора и его стоимость.
- Короткие опросы `fresh` чередуют сегменты и читают до пяти страниц каждого. Устаревшие разборы приоритетны в группе `check`.
- В личном поиске с `other_cities=true` при нехватке местных аналогов доступна медиана по Казахстану с предупреждением. Для перепродажи сохраняется ограничение по Алматы.
- Добавлены индексы SQLite v3. Выдача, схемы, разборы и логика сопоставления выделены в [отдельные модули](docs/ARCHITECTURE.md).

### Исправлено

- Сбор продолжает пагинацию при отдельных ошибках карточек. Уточнены обработка пустых страниц, перекрытие при отсутствии ссылки продолжения, разделение по ценам и повтор пропущенных сегментов после `fresh`.
- Упоминания гарантии, проверки дефектов, приёма старой техники, аренды с выкупом и обмена с возможной продажей чаще попадают на проверку.
- Уточнены извлечение модели и единицы цены, обработка смешанной письменности, отрицаний, рассрочки, фоновых сумм и договорных цен.

## [0.1.0] - 2026-12-26

### Добавлено
- Локальный поиск, сравнение цен и мониторинг объявлений OLX.kz через общий API для CLI и MCP stdio.
- Хранилище SQLite WAL v2 с FTS5-индексом, историей версий объявлений, привязкой решений к `(revision, version)` и очередью событий.
- Поддержка `ranked`-запросов, сравнения планов (`results(new_to_plan)`), одноразовых сценариев перепродажи (`offer(scenario=...)`) и явного учёта пробелов (`gaps`, `unresolved`).
- Команды `worker`, `doctor`, `export`, `backup` (атомарная публикация через жёсткую ссылку) и `restore` (проверка копии и сохранение ограничений доступа).
- CI на Python 3.13–3.15 с `uv lock --check`, `ruff`, `ty`, `coverage` ≥90% с ветвями и изолированным smoke-тестом `sdist → wheel`.
