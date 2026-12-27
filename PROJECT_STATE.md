# Taberna — состояние проекта

Правила — в [AGENTS.md](AGENTS.md), архитектура и поведение — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), команды — `make help`.

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5 (схема v3), Linux systemd user. Точки входа: `taberna` → `src/taberna/app.py`, контракт `TOOLS` в `src/taberna/api.py`.
- **Статус**: `0.2.0` (+ изменения в `Unreleased`). Приёмка Ф1–Ф6 пройдена из установленного wheel.
- **CI**: `.github/workflows/ci.yml` — Python 3.13/3.14/3.15, без systemd и без OLX.
- **Быстро**: `make test-fast`, `make mcp-smoke`. **Полно**: `make check`; локально ещё `make smoke-systemd`. Настройка: `make setup`.
- **Gotchas**: до первого открытия базы v1/v2 сделать backup (авто-миграция до v3); живые запросы — только системный `curl`; после правок `src/taberna/` перезапускать `taberna` MCP в IDE.
- **Оценка**: офлайн `scripts.replay --labels`, `scripts.measure --windows`, `scripts.measure_queue` на приватных снимках ([QUEUE_EVALUATION](docs/QUEUE_EVALUATION.md), [ACCEPTANCE](docs/ACCEPTANCE.md), [PILOT](docs/PILOT.md)). Архивы полевых прогонов: `scripts.eval_archive` в `.private/evals/`.

## Эстафета

- **Активный план**: [docs/plans/audit-0.3-roadmap.md](docs/plans/audit-0.3-roadmap.md) (фокус на интерактивный поиск и историю; Батч 1 выполнен, далее Батчи 2–3 без смены контракта MCP, Батчи 4–6 — контракт MCP и 0.3.0).
- **Последний этап**: Батч 1 — разгрузка `market/` до чистого каскада (удалены `has_other_price`, авто-`model`, description-only NLP, мёртвые `signal`/`ambiguous`/`clip_quote`); `make check` прошёл (206 тестов, 322 подтеста, покрытие 97,4%, wheel smoke).
- **Следующий шаг**: Батч 2 (`stale`/`reviewed` vs `exclude`, `_queue_missing_details`, ценовые фильтры `sortable_price`, сохранение `coverage` при `plan(replace)`, `mark`/`doctor`/`_compile_safe_regex`) и Батч 3, либо согласование пунктов Батча 4.
- **Не проверены**: живой OLX после Батча 1, независимая выборка пилота, `make smoke-systemd`.
