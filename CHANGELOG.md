# Changelog

Все заметные изменения в Taberna фиксируются в этом файле.
Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), версионирование — [Semantic Versioning](https://semver.org/lang/ru/).

## [Unreleased]

### Добавлено
- Декларативные правила `Config.rules` (включая `scope`, фильтры параметров и категорий `exclude_title`/`exclude_text`/`require_text`/`extract`/`compare_keys`/`unit_default`) вместо встроенных эвристик категорий.
- Пакетные инструменты `offers` и `review_batch`, режим `sync(mode="retry")` для повтора `unresolved`-сегментов, фильтры и сортировка в `results` (`min_price`, `max_price`, `category_id`, `exclude_arranged`, `text`, `sort`), компактный режим `compact=true` по умолчанию.
- MCP-ресурсы (`taberna://plans`, `taberna://plan/{plan_id}`, `taberna://status/{plan_id}`, `taberna://guide/*`) и промпты через `guides.py`.
- Автогенерация `docs/MCP_REFERENCE.md` и снапшота `tests/mcp_contract.snapshot.json` (`scripts/gen_mcp_docs.py`, `make docs-sync`, `make docs-check`, `.githooks/pre-commit`).
- Проверка `shellcheck` в `Makefile` и CI, бэклог аудита `docs/FALSE_NEGATIVES_BACKLOG.md` и исторический отчёт `docs/LIVE_AUDIT.md`.

### Изменено
- Схема SQLite WAL обновлена до v3 (индексы `offers_seller`, `items_plan_scope`, `runs_plan_rev_mode`, `events_plan_seq`; авто-миграция v1→v2→v3).
- Модуль `api.py` разделён на тонкий фасад `api.py`, схемы `schemas.py`, разборы `reviews.py` и выдачу `catalog.py`; доменная логика вынесена в универсальный пакет `market/`.
- Усилены универсальные сигналы, интерливинг городов, обнаружение репостов и сообщения об ошибках MCP (`ToolError`, `ResourceNotFoundError`) и `plan(replace=...)`.
- Ужесточены выходные схемы MCP и обратные anti-drift проверки.

### Исправлено
- Сбор продолжает пагинацию при отдельных ошибках содержимого объявлений. Расширены ценовые диапазоны и устранён повтор бесполезного разделения при `retry`.
- Уточнены разбор модели, обработка обмена с признаками продажи и проверка города при отсутствии ID. Помесячная цена распознаётся также в записях «тг. в месяц» и «/месяц».
- Снижено число ложных исключений при упоминании графика работы, отрицании дефектов и поиске нового владельца.
- Уточнены единицы цены, распознавание рассрочки и сумм в описании. Договорные цены выше 1 ₸ учитываются при сортировке.
- Схема `OfferSummary` (`photos`, `seller_id`) для живых ответов OLX.kz.
- Проверка запрещённых символов в `scripts/service.sh` под `shellcheck`.

## [0.1.0] - 2026-12-26

### Добавлено
- Локальный поиск, сравнение цен и мониторинг объявлений OLX.kz через общий API для CLI и MCP stdio.
- Хранилище SQLite WAL v2 с FTS5-индексом, историей версий объявлений, привязкой решений к `(revision, version)` и очередью событий.
- Поддержка `ranked`-запросов, сравнения планов (`results(new_to_plan)`), одноразовых сценариев перепродажи (`offer(scenario=...)`) и явного учёта пробелов (`gaps`, `unresolved`).
- Команды `worker`, `doctor`, `export`, `backup` (атомарная публикация через жёсткую ссылку) и `restore` (проверка копии и сохранение ограничений доступа).
- CI на Python 3.13–3.15 с `uv lock --check`, `ruff`, `ty`, `coverage` ≥90% с ветвями и изолированным smoke-тестом `sdist → wheel`.
