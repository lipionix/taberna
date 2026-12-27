# Taberna — состояние проекта

Правила — в [AGENTS.md](AGENTS.md), архитектура и поведение — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), команды — `make help`.

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5 (схема v3), Linux systemd user. Точки входа: `taberna` → `src/taberna/app.py`, контракт `TOOLS` в `src/taberna/api.py`.
- **Статус**: `0.2.0` (+ изменения в `Unreleased`). Приёмка Ф1–Ф6 пройдена из установленного wheel.
- **CI**: `.github/workflows/ci.yml` — Python 3.13/3.14/3.15, без systemd и без OLX.
- **Быстро**: `make test-fast`, `make mcp-smoke`. **Полно**: `make check`; локально ещё `make smoke-systemd`. Настройка: `make setup`.
- **Gotchas**: до первого открытия базы v1/v2 сделать backup (авто-миграция до v3); живые запросы — только системный `curl`; после правок `src/taberna/` перезапускать `taberna` MCP в IDE.
- **Оценка**: офлайн `scripts.replay --labels`, `scripts.measure --windows`, `scripts.measure_queue` на приватных снимках ([QUEUE_EVALUATION](docs/QUEUE_EVALUATION.md), [ACCEPTANCE](docs/ACCEPTANCE.md), [PILOT](docs/PILOT.md)). Архивы полевых прогонов: `scripts.eval_archive` в `.private/evals/`.

## Эстафета

- **Активный план**: [docs/plans/audit-0.3-roadmap.md](docs/plans/audit-0.3-roadmap.md) (фокус на интерактивный поиск и историю; Батчи 1–2 выполнены, далее Батч 3 без смены контракта MCP, Батчи 4–6 — контракт MCP и 0.3.0).
- **Последний этап**: Батч 2 + исправления по итогам полевых симуляций (3D-принтер + металлоискатель на живом `olx.kz`): `stale`/`reviewed` vs `exclude`, `_queue_missing_details` по всем `UNAVAILABLE`, `sortable_price` в ценовых фильтрах и точный `unpriced_excluded`, сохранение `coverage`/`checked`/`full`/`baseline` при `plan(replace)` без смены `SCOPE_FIELDS`, фикс WAL `database is locked` в `results()`, гео-поля `region`/`district` в `results`/`offers`, `mark`/`doctor`/`_compile_safe_regex`, обновлённые `instructions.md`/`guides.py`.
- **Следующий шаг**: Батч 3 (`scripts/eval_diff.py`, оптимизация `catalog.py`/`views`), либо согласование контрактных пунктов Батча 4.
- **Не проверены**: повторный живой OLX после Батча 2, независимая выборка пилота, `make smoke-systemd`.
