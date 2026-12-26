# AGENTS.md — Taberna

Инструкции для ИИ-агентов и разработчиков. Текущий статус пилота и открытые вопросы — в [PROJECT_STATE.md](PROJECT_STATE.md), архитектура — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Правила работы

- **Без живого OLX по умолчанию**: для тестов, демо и smoke всегда задавайте `TABERNA_FIXTURE` и временный `TABERNA_HOME`. Не запускайте `sync`/`worker` против `olx.kz` без явного запроса.
- **Приватность**: никогда не добавляйте в Git или `sdist` файлы `.private/`, `*.sqlite*`, `*.db`, `sample.jsonl`, экспорты и секреты. Не удаляйте и не перемещайте `.private/` без подтверждения.
- **Контракты MCP и CLI**: `TOOLS` в `src/taberna/api.py` — единый источник правды. Не меняйте имена, аргументы и типы инструментов без явного решения; после изменений должен проходить `tests/test_contract.py`.
- **Зависимости**: не добавляйте новые зависимости без согласования. Любое изменение `pyproject.toml` должно сопровождаться обновлённым `uv.lock`.
- **Универсальное ядро без встроенных категорий**:
  - `src/taberna/` не содержит зашитых словарей и эвристик под конкретные категории или товары (`ram`, `camera`, `shirt`, `speakers`, `Sony`, `PlayStation`, `FortiGate` и т. п.).
  - Категорийные фильтры и извлечение полей передаются хост-агентом декларативно через `Config.rules` (`exclude_title`, `exclude_text`, `require_text`, `require_working`, `extract`, `compare_keys`, `unit_default`) при вызове `plan(...)`.
  - Ядро отвечает за максимальный охват OLX.kz, историю, события, универсальные сигналы (куплю/ищу, аренда/прокат, неисправность, суммы в тексте, город, конфликты фактов) и безопасное сравнение цен. Неоднозначные лоты честно остаются в `check` для разбора через `offer()` + `review()`.
- **Минимальные изменения**: сохраняйте существующее разделение модулей, не ослабляйте тесты и порог покрытия (`fail_under = 90` с ветвями).
- **Коммиты**: после завершения задачи и успешного `make check` делайте аккуратный коммит без `Co-authored-by`/трейлеров (если пользователь не просил оставить изменения незакоммиченными). Перед `git add` проверяйте `git status` на отсутствие приватных файлов и артефактов сборки.

## Карта модулей (`src/taberna/`)

| Модуль | Ответственность |
|---|---|
| `app.py` | Точка входа CLI и MCP stdio; загружает инструкции из `instructions.md`, регистрирует инструменты, ресурсы и промпты. |
| `guides.py` | MCP-ресурсы (`taberna://guide/*`) и шаблоны промптов для ИИ-хоста. |
| `api.py` | Тонкий фасад общего интерфейса (`TOOLS`) для CLI и MCP. |
| `schemas.py` | Общие Pydantic-схемы, алиасы параметров и `TypedDict`-контракты ответов. |
| `reviews.py` | Валидация и сохранение версионированных разборов (`review`, `review_batch`). |
| `photos.py` | Загрузка фотографий объявлений по запросу (`offer_photos`) без хранения бинарников в SQLite. |
| `catalog.py` | Сборка локальной выдачи, карточек (`offer`, `offers`), фильтров, курсоров (`views`) и сравнений. |
| `ingest.py` | Нормализация объявлений, версий, FTS5-индекса и событий. |
| `crawl.py` | Сегменты поиска, пагинация, бюджет запросов и покрытие проходов. |
| `db.py` | Схема SQLite WAL (v3), декларативные миграции, `fcntl`-блокировки и транзакции. |
| `ops.py` | `worker` (`_decide_tick`), `doctor`, `export`, `backup` и `restore`. |
| `source.py` | Чтение фикстуры или публичного API через системный `curl`; исключения `Limited`, `MalformedResponse`. |
| `types.py` | Общие `TypedDict` внутренних записей (`PlanRow`, `RunState`, `AccessState`). |
| `market/` | Чистая доменная логика без I/O: `evidence.py`, `selection.py`, `queue.py`, `pricing.py`. |

## Ключевые инварианты

- База v2+: текущая выдача требует `items.scope = plans.revision`; история сохраняется и помечается в ответе `offer` полем `in_scope: false`.
- `pending_detail` исключает лот из аналогов до прямой проверки карточки.
- События уникальны по `(plan, id, version, kind)`.
- `coverage` относится к конкретному проходу, `results` — к текущей выборке.
- Цены объявлений не равны ценам сделок; отсутствие в поиске не равно продаже; пустая очередь не гарантирует полный охват.
- `offer(scenario=...)` не меняет план и редакцию.

## Обновление документации (anti-drift)

- Изменил `api.py`, `schemas.py`, `app.py` или `guides.py` → обнови `src/taberna/instructions.md` (и ресурсы/промпты, если затронут сценарий), выполни `make docs-sync` (обновит `docs/MCP_REFERENCE.md` и `tests/mcp_contract.snapshot.json`).
- Изменил схему БД в `db.py` → обнови `docs/ARCHITECTURE.md` и `PROJECT_STATE.md`.
- Изменил поведение `crawl.py` или `ops.py` → проверь `README.md` и `PROJECT_STATE.md`.

## Команды проверки

```bash
make docs-sync      # Обновить docs/MCP_REFERENCE.md и tests/mcp_contract.snapshot.json
make docs-check     # Проверить синхронность MCP-справочника и снапшота
make test-fast      # Быстрая проверка (market, photos, pilot, queue, release, contract)
make lint           # ruff check src scripts tests
make format-check   # ruff format --check src scripts tests
make typecheck      # ty check
make test           # pytest + coverage с ветвями (>=90%)
make check          # Полная проверка перед коммитом (включая build и smoke)
make smoke-systemd  # Локальный smoke с временным systemd user unit
```

Для проверки протокола MCP Ф1–Ф6:
```bash
uv run --locked pytest tests/test_acceptance.py
```
