# Разработка Taberna

## Окружение

Нужны Linux, `uv` и Python 3.13 (версия зафиксирована в `.python-version`). Для живых запросов к OLX нужен системный `curl`; для тестов и демо используется `TABERNA_FIXTURE` без сети.

```bash
uv sync --locked --python 3.13
```

## Структура проекта

- `src/taberna/` — исходники пакета:
  - `app.py` — точка входа CLI и MCP stdio.
  - `api.py` — общий программный интерфейс и валидация планов/сценариев.
  - `catalog.py` — сборка локальной выдачи, карточек, курсоров и сравнений.
  - `ingest.py` — запись объявлений, версий, FTS5-индекса и событий.
  - `crawl.py` — сегменты поиска, пагинация, бюджет и покрытие проходов.
  - `db.py` — схема SQLite WAL (v2), блокировки, миграции и транзакции.
  - `ops.py` — worker, doctor, export, backup и restore.
  - `source.py` — чтение фикстуры или публичного API через системный `curl`.
  - `market/` — извлечение характеристик (`evidence.py`), отбор (`selection.py`) и расчёт цен (`pricing.py`).
- `scripts/` — тонкий MCP-клиент (`client.py`), сценарии, офлайн-оценка (`replay.py`, `measure.py`), генератор unit (`service.sh`) и smoke-проверка (`smoke.sh`).
- `tests/` — автономные модульные тесты, сквозная приёмка MCP (`test_acceptance.py`) и проверка восстановления (`test_recovery.py`).
- `docs/` — ТЗ (`SPEC.md`), протокол приёмки (`ACCEPTANCE.md`), план пилота (`PILOT.md`) и заметки об API (`OLX-KZ-API.md`).

## Проверки

Основные команды собраны в `Makefile`:

```bash
make lock-check     # uv.lock согласован с pyproject.toml
make lint           # ruff check src scripts tests
make format-check   # ruff format --check src scripts tests
make typecheck      # ty check
make test           # unittest с покрытием (порог 90% с ветвями)
make build          # сборка sdist и wheel через uv build --no-sources
make smoke          # чистая установка wheel из sdist, CLI/MCP и backup/restore
make smoke-systemd  # то же в офлайн-режиме + запуск временного systemd user unit
make check          # полный набор проверок без systemd
```

В CI (`.github/workflows/ci.yml`) те же проверки выполняются на Python 3.13, 3.14 и 3.15 без доступа к OLX.

## Инварианты и границы изменений

- База и снимки пользователя остаются приватными: не добавляйте `.sqlite*`, `.private/`, `sample.jsonl`, экспорты и секреты в Git или `sdist`.
- Новые зависимости согласовывайте заранее и обновляйте `uv.lock`.
- Не ломайте схему MCP-инструментов и формат ответов без явного решения; после разделения модулей сравнивайте вывод `python scripts/client.py`.
- Тесты и smoke-проверка всегда используют `TABERNA_FIXTURE` и временный `TABERNA_HOME`.
- Перед коммитом убедитесь, что `make check` проходит и в `git diff` нет посторонних изменений.
