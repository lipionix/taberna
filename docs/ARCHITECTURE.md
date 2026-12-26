# Архитектура Taberna

Короткая карта модулей, потока данных и схемы SQLite для быстрой ориентации. Правила работы — в [AGENTS.md](../AGENTS.md).

## Поток данных

```mermaid
flowchart LR
    CLI["CLI / MCP stdio (app.py)"] --> API["api.py (TOOLS, Pydantic)"]
    API --> CRAWL["crawl.py (сегменты, бюджет)"]
    CRAWL --> SRC["source.py (fixture / curl)"]
    CRAWL --> ING["ingest.py (версии, FTS5, events)"]
    ING --> DB["db.py (SQLite WAL v3)"]
    API --> CAT["catalog.py (выдача, курсоры)"]
    CAT --> DB
    CAT --> MKT["market/ (evidence, selection, pricing)"]
    OPS["ops.py (worker, backup/restore)"] --> CRAWL
    OPS --> DB
```

## Границы ответственности

- **`app.py`** — только CLI-парсинг, запуск MCP stdio-сервера, загрузка инструкций из `instructions.md`, регистрация ресурсов/промптов и форматирование ошибок в JSON.
- **`guides.py`** — тексты MCP-ресурсов (`taberna://guide/*`) и шаблоны промптов для ИИ-хоста.
- **`api.py`** — тонкий фасад экспортируемых инструментов `TOOLS` для CLI и MCP.
- **`schemas.py`** — Pydantic v2-модели, общие алиасы параметров и `TypedDict`-контракты ответов.
- **`reviews.py`** — валидация и сохранение версионированных разборов (`review`, `review_batch`).
- **`source.py`** — единственный модуль, делающий внешние HTTP-запросы (системный `curl` без редиректов, cookies и автоповторов) или читающий `TABERNA_FIXTURE`.
- **`crawl.py`** — планировщик обхода: строит сегменты поиска (`queries`, `ranked`, `categories`), делит переполненные сегменты, учитывает бюджет запросов, `unresolved` и `coverage`.
- **`ingest.py`** — нормализует сырой ответ OLX, пишет версии в `offers`/`history`, обновляет FTS5-индекс `search`, генерирует события (`new`, `drop`, `edit`, `summary`, `gap`).
- **`catalog.py`** — собирает локальную выдачу из базы (только `items.scope = plans.revision`), карточки `offer`/`offers`, курсоры `views`, считает перекрытие `new_to_plan`, сортирует и фильтрует.
- **`market/`** — полностью универсальные чистые функции без I/O, SQLite и встроенных категорий; категорийные фильтры и экстракторы приходят декларативно из `plan.config.rules`:
  - `evidence.py` — нормализация текста (RU/KK/EN, смешанная латиница/кириллица), универсальные сигналы (покупка, аренда, состояние, единица цены, модели) и выполнение декларативных `rules.extract`.
  - `selection.py` — предварительный отбор (`match`/`check`/`exclude`/`unpriced`/`remote`) по универсальным сигналам и `rules`, вопросы продавцу и порядок вывода.
  - `pricing.py` — подбор сопоставимых аналогов за 90 дней по `rules.compare_keys` (или `model`), медиана, скидка и расчёт resale-сценария.
- **`ops.py`** — фоновый `worker` (чередует `fresh` и `full`), `doctor`, `export`, `backup`, `restore`.
- **`db.py`** — единственная точка подключения к SQLite, миграции `user_version`, блокировки `database.lock` (shared) и `collector.lock` (exclusive в `crawl.py`).

## Схема SQLite (v3)

| Таблица | Назначение |
|---|---|
| `plans` | Конфигурация поиска, `revision`, состояние (`once`/`active`/`paused`/`deleted`), метки `baseline`/`checked`/`full`/`paused`. |
| `offers` | Актуальная версия каждого объявления (`id`, `version`, `first_seen`, `last_seen`, `body`). |
| `history` | История всех версий объявлений `(id, version)`. |
| `search` | FTS5-индекс по нормализованному тексту объявлений. |
| `updates` | Журнал обновлений карточки (`refresh`/`push`). |
| `items` | Привязка объявления к плану `(plan, id)`, заметки, `favorite`/`hidden`, `scope` (равен `plans.revision` для текущей выборки). |
| `reviews` | Разборы модели, привязанные к `(plan, id, revision, version)`. |
| `runs` | Проходы сбора (`mode`, `requests`, `todo`, `segments`, `error`). |
| `hits` | Попадания ID в сегменты конкретного прохода `(run, id, segment)`. |
| `events` | Очередь событий, уникальная по `(plan, id, version, kind)`. |
| `views` | Временные снимки для пагинации `results(cursor=...)` (TTL 15 мин). |
| `settings` | Служебные флаги доступа: `last`, `retry` (HTTP 429), `blocked` (HTTP 401/403/451/редирект). |

## Жизненный цикл прохода и воркера

1. `plan` создаёт запись с `state='once'`, `revision=1`.
2. `sync` берёт `collector.lock`, продолжает незавершённый проход (`resume`) или стартует новый (`full`/`fresh`).
3. При частичном успехе после 3 ошибок одной страницы сегмент помечается `unresolved`; ошибки доступа (`403`/`429`) не расходуют эти попытки. Повторить только `unresolved`-сегменты можно через `sync(mode="retry")`.
4. `watch(action='start')` переводит план в `active`; `worker` вызывает `tick()`, чередуя `fresh`-проверки и незаконченный `full`-обход.
