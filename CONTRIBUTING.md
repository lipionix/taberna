# Разработка Taberna

## Окружение

Нужны Linux, `uv` и Python 3.13 (версия зафиксирована в `.python-version`). Для живых запросов к OLX нужен системный `curl`; для тестов и демо используется `TABERNA_FIXTURE` без сети.

```bash
make setup
```

Команда установит зависимости (`uv sync --locked`), подключит локальные git-хуки (`.githooks`) и проверит наличие `curl` и `shellcheck`.

## Структура проекта

- `src/taberna/` — исходники пакета (подробная карта модулей и схема БД v3 — в [AGENTS.md](AGENTS.md) и [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).
- `scripts/` — тонкий MCP-клиент (`client.py`), трассировка и архивы полевых симуляций (`mcp_tap.py`, `eval_archive.py`), генератор MCP-справочника и снапшота (`gen_mcp_docs.py`), сценарии (`pilot.py`, `scenario.py`), офлайн-оценка (`replay.py`, `measure.py`, `measure_queue.py`), генератор unit (`service.sh`) и smoke-проверка (`smoke.sh`).
- `tests/` — автономные модульные тесты, сквозная приёмка MCP (`test_acceptance.py`) и проверка восстановления (`test_recovery.py`).
- `.agents/skills/` — проектные плейбуки для ИИ-агентов (Antigravity и Codex): `plan-handoff`, `field-eval`, `audit-backlog`, `project-hygiene`.
- `docs/` — ТЗ (`SPEC.md`), архитектура (`ARCHITECTURE.md`), автогенерируемый справочник MCP (`MCP_REFERENCE.md`), протокол приёмки (`ACCEPTANCE.md`), план пилота (`PILOT.md`), заметки об API (`OLX-KZ-API.md`), временные планы задач (`docs/plans/`) и архив закрытых аудитов (`docs/archive/`).

## Проверки

Основные команды собраны в `Makefile`:

```bash
make setup          # установить зависимости, включить .githooks и проверить curl/shellcheck
make lock-check     # uv.lock согласован с pyproject.toml
make docs-sync      # перегенерировать docs/MCP_REFERENCE.md и tests/mcp_contract.snapshot.json
make docs-check     # проверить актуальность MCP-справочника и снапшота
make mcp-smoke      # проверить свежий stdio-сервер MCP (версия, инструменты, ресурсы, ошибки)
make lint           # ruff check src scripts tests
make format-check   # ruff format --check src scripts tests
make typecheck      # ty check
make test-fast      # Быстрая проверка (contract, market, photos, pilot, queue, release)
make test           # pytest с покрытием (порог 90% с ветвями)
make build          # сборка sdist и wheel через uv build --no-sources
make smoke          # чистая установка wheel из sdist, CLI/MCP и backup/restore
make smoke-systemd  # то же в офлайн-режиме + запуск временного systemd user unit
make check          # полный набор проверок без systemd
```

В CI (`.github/workflows/ci.yml`) те же проверки выполняются на Python 3.13, 3.14 и 3.15 без доступа к OLX.

## Подготовка версии

1. Обновите `project.version` в `pyproject.toml` и выполните `uv lock --offline`. Проверьте изменения в `uv.lock`.
2. Перенесите изменения из Unreleased в раздел версии в [CHANGELOG.md](CHANGELOG.md). Сверьте README и PROJECT_STATE.md. При изменениях ранжирования обновите [оценку очереди](docs/QUEUE_EVALUATION.md).
3. Выполните `make docs-sync`, проверьте `uv run --locked taberna --version` и запустите `make check`. Контрактный тест сверяет версию проекта с CLI и MCP, включая проверку установленного пакета.

## Инварианты и границы изменений

- База и снимки пользователя остаются приватными: не добавляйте `.sqlite*`, `.private/`, `sample.jsonl`, экспорты и секреты в Git или `sdist`.
- Новые зависимости согласовывайте заранее и обновляйте `uv.lock`.
- Не ломайте схему MCP-инструментов и формат ответов без явного решения; после разделения модулей сравнивайте вывод `python scripts/client.py`.
- Тесты и smoke-проверка всегда используют `TABERNA_FIXTURE` и временный `TABERNA_HOME`.
- Перед коммитом убедитесь, что `make check` проходит и в `git diff` нет посторонних изменений.
