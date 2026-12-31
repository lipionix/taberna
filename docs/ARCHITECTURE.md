# Архитектура Taberna

Минималистичная архитектура локального поиска и оценки цен на OLX.kz через MCP и CLI.

## Модули (`src/taberna/`)

| Модуль | Ответственность |
|---|---|
| `db.py` | SQLite WAL + FTS5 (6 таблиц, `user_version = 5`, авто-миграция `v4 → v5`, `PRAGMA foreign_keys = ON`), нормализация текста (RU/KK/EN) и лёгкий стемминг RU, блокировки, очистка сирот и `backup`. |
| `olx.py` | Запросы к OLX.kz через системный `curl` (`--http2`, `--compressed`, браузерные заголовки, `TABERNA_FIXTURE`), география (`city_id`/`region_id`/`district_id`/`distance`), неперекрывающееся дробление сегментов (`offset > 1000`), проверка одиночных объявлений (`GET /offers/{id}/`), нормализация карточек (включая `created_time`, `last_refresh_time`, `previous_price`, `region`/`district`, `promoted`), загрузка и кэширование фото с `apollo.olxcdn.com` в памяти. |
| `crawl.py` | Бюджетный возобновляемый обход (`sync_plan`) с ретраем сетевых сбоев и проактивным дроблением, живая проверка статуса (`verify_offers`), сохранение версий в `offers`/`history` (включая смену фото) и индексация в `search` (FTS5). |
| `catalog.py` | SQL/FTS5-поиск (`JOIN search` без лимита переменных, кириллический `city_norm`, фильтр валют/`price_type`), скоупленная 90-дневная медиана (медиана по продавцу, не `min`), расчёт перепродажи (с ROI/маржой), ограниченные по длине детали карточек и пакетное сохранение решений. |
| `tools.py` | 8 инструментов с Pydantic v2-валидацией: `plans`, `plan`, `delete_plan`, `sync`, `search`, `offers`, `photos`, `review`. |
| `app.py` | MCP stdio-сервер (`MCPServer`, `structured_output=False`, `ImageContent` для `photos`, корректные `ToolAnnotations`) и CLI (`mcp`, `doctor`, `unblock`, `watch`, `backup`, 8 инструментов, `--save-dir` для `photos`). |

## Схема SQLite (`v5`)

- **`plans`** — сохранённые поиски (`goal`, `queries`, `categories`, `other_cities`, `city_id`, `region_id`, `district_id`, `distance`, `crawl_state`).
- **`offers`** — нормализованные поля объявлений (индексированные `price`, `city_id`, `city_norm`, `seller_id`, `created_ts`, плюс `previous_price`, `region`, `district`, `promoted`, `created_time`, `last_refresh_time`, `photos`/`params` в JSON).
- **`history`** — история изменений цены, заголовка и статуса `(offer_id, version)`.
- **`search`** — FTS5-индекс по нормализованному тексту.
- **`plan_items`** — привязка объявления к плану (`ON DELETE CASCADE`) и результат разбора (`decision`, `note`, `favorite`, `hidden`, `unit`, `duplicate_of`, `reviewed_version`).
- **`settings`** — служебные метки rate-limit (`last`, `retry`, `blocked`).
