# AGENTS.md — Taberna

Инструкции для ИИ-агентов и разработчиков. Текущий статус пилота и открытые вопросы — в [PROJECT_STATE.md](PROJECT_STATE.md), архитектура — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Правила работы

- **Без живого OLX по умолчанию**: для тестов, демо и smoke всегда задавайте `TABERNA_FIXTURE` и временный `TABERNA_HOME`. Не запускайте `sync`/`worker` против `olx.kz` без явного запроса.
- **Приватность**: никогда не добавляйте в Git или `sdist` файлы `.private/`, `*.sqlite*`, `*.db`, `sample.jsonl`, экспорты и секреты. Не удаляйте и не перемещайте `.private/` без подтверждения.
- **Контракты MCP и CLI**: `TOOLS` в `src/taberna/api.py` — единый источник правды. Не меняйте имена, аргументы и типы инструментов без явного решения; после изменений должен проходить `tests/test_contract.py`.
- **Зависимости**: не добавляйте новые зависимости без согласования. Любое изменение `pyproject.toml` должно сопровождаться обновлённым `uv.lock`.
- **Минимальные изменения**: сохраняйте существующее разделение модулей, не ослабляйте тесты и порог покрытия (`fail_under = 90` с ветвями).
- **Коммиты**: после завершения задачи и успешного `make check` делайте аккуратный коммит без `Co-authored-by`/трейлеров (если пользователь не просил оставить изменения незакоммиченными). Перед `git add` проверяйте `git status` на отсутствие приватных файлов и артефактов сборки.

## Карта модулей (`src/taberna/`)

| Модуль | Ответственность |
|---|---|
| `app.py` | Точка входа CLI и MCP stdio; загружает инструкции из `instructions.md`. |
| `api.py` | Общий интерфейс (`TOOLS`), Pydantic-валидация планов, сценариев и ответов. |
| `catalog.py` | Сборка локальной выдачи, карточек, фильтров, курсоров и сравнений. |
| `ingest.py` | Нормализация объявлений, версий, FTS5-индекса и событий. |
| `crawl.py` | Сегменты поиска, пагинация, бюджет запросов и покрытие проходов. |
| `db.py` | Схема SQLite WAL (v2), `fcntl`-блокировки, миграции и транзакции. |
| `ops.py` | `worker`, `doctor`, `export`, `backup` и `restore`. |
| `source.py` | Чтение фикстуры или публичного API через системный `curl`. |
| `market/` | Чистая доменная логика без I/O: `evidence.py`, `selection.py`, `pricing.py`. |

## Ключевые инварианты

- База v2: текущая выдача требует `items.scope = plans.revision`; история доступна через `offer(in_scope=false)`.
- `pending_detail` исключает лот из аналогов до прямой проверки карточки.
- События уникальны по `(plan, id, version, kind)`.
- `coverage` относится к конкретному проходу, `results` — к текущей выборке.
- Цены объявлений не равны ценам сделок; отсутствие в поиске не равно продаже; пустая очередь не гарантирует полный охват.
- `offer(scenario=...)` не меняет план и редакцию.

## Команды проверки

```bash
make test-fast      # Быстрая проверка (market, pilot, release, contract)
make lint           # ruff check src scripts tests
make format-check   # ruff format --check src scripts tests
make typecheck      # ty check
make test           # unittest + coverage с ветвями (>=90%)
make check          # Полная проверка перед коммитом (включая build и smoke)
make smoke-systemd  # Локальный smoke с временным systemd user unit
```

Для проверки протокола MCP Ф1–Ф6:
```bash
uv run --locked python -m unittest tests.test_acceptance
```
