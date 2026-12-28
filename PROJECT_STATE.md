# Taberna — состояние проекта

Правила — в [AGENTS.md](AGENTS.md), архитектура и поведение — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), команды — `make help`.

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5 (схема v3), Linux systemd user. Точки входа: `taberna` → `src/taberna/app.py`, контракт `TOOLS` в `src/taberna/api.py`.
- **Статус**: `0.3.0` (опубликован на GitHub). Приёмка Ф1–Ф6 и `make smoke-systemd` пройдены из установленного wheel.
- **CI**: `.github/workflows/ci.yml` — Python 3.13/3.14/3.15, без systemd и без OLX.
- **Быстро**: `make test-fast`, `make mcp-smoke`. **Полно**: `make check`; локально ещё `make smoke-systemd`. Настройка: `make setup`.
- **Gotchas**: до первого открытия базы v1/v2 сделать backup (авто-миграция до v3); живые запросы — только системный `curl`; после правок `src/taberna/` перезапускать `taberna` MCP в IDE.
- **Оценка**: офлайн `scripts.replay --labels`, `scripts.measure --windows`, `scripts.measure_queue` на приватных снимках ([QUEUE_EVALUATION](docs/QUEUE_EVALUATION.md), [ACCEPTANCE](docs/ACCEPTANCE.md), [PILOT](docs/PILOT.md)). Архивы полевых прогонов: `scripts.eval_archive` в `.private/evals/`.

## Эстафета

- **Активный план**: [docs/plans/audit-0.3-roadmap.md](docs/plans/audit-0.3-roadmap.md). Выполнены батчи 1–2 и пункт 4.1.
- **Последний этап**: краткий просмотр через `results(view="brief")` во всех группах, `seen_ids` для пересекающихся запросов. Прежний формат сохранён. Метрики и границы проверки — [QUEUE_EVALUATION](docs/QUEUE_EVALUATION.md).
- **Следующий шаг**: батч 3 (оценка регрессий и производительность). Для оставшихся изменений контракта в батчах 4–6 требуется согласование.
- **Не проверены**: повторный живой OLX после батча 2, перенос результатов офлайн-пилота на новые выборки.
