# Разработка Taberna

## Окружение

Нужны Linux, `uv` и Python 3.13 (версия зафиксирована в `.python-version`). Для живых запросов к OLX нужен системный `curl`; для тестов и демо используется `TABERNA_FIXTURE` без сети.

```bash
make setup
```

Команда установит зависимости (`uv sync --locked`), подключит локальные git-хуки (`.githooks`) и проверит наличие `curl` и `shellcheck`.

## Структура проекта

- `src/taberna/` — пакет; карта модулей, схема БД и поведение сбора — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
- `scripts/` — MCP-клиент (`client.py`), трассировка и архивы полевых прогонов (`mcp_tap.py`, `eval_archive.py`), генератор MCP-справочника (`gen_mcp_docs.py`), сценарии (`pilot.py`, `scenario.py`), офлайн-оценка (`replay.py`, `measure.py`, `measure_queue.py`), `service.sh`, `smoke.sh`.
- `tests/` — модульные тесты, общие фикстуры (`sample.py`), приёмка MCP (`test_acceptance.py`), восстановление (`test_recovery.py`).
- `.agents/skills/` — плейбуки ИИ-агентов; правила — в [AGENTS.md](AGENTS.md).
- `docs/` — ТЗ (`SPEC.md`), архитектура, генерируемый `MCP_REFERENCE.md`, приёмка, пилот, заметки об API; `docs/plans/` — временные планы, `docs/archive/` — закрытые аудиты.

## Проверки

Список целей с описаниями — `make help` (единственный источник; описания задаются комментарием `## ...` у цели в `Makefile`). Основное:

```bash
make test-fast   # быстрый цикл правок
make mcp-smoke   # свежий stdio-сервер MCP
make docs-sync   # после изменения контракта MCP
make check       # полный набор перед коммитом (без systemd)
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
