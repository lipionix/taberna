# Taberna — состояние проекта

Правила — в [AGENTS.md](AGENTS.md), архитектура и поведение — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), команды — `make help`.

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5 (схема v3), Linux systemd user. Точки входа: `taberna` → `src/taberna/app.py`, контракт `TOOLS` в `src/taberna/api.py`.
- **Статус**: `0.2.0` (+ изменения в `Unreleased`). Приёмка Ф1–Ф6 пройдена из установленного wheel.
- **CI**: `.github/workflows/ci.yml` — Python 3.13/3.14/3.15, без systemd и без OLX.
- **Быстро**: `make test-fast`, `make mcp-smoke`. **Полно**: `make check`; локально ещё `make smoke-systemd`. Настройка: `make setup`.
- **Gotchas**: до первого открытия базы v1/v2 сделать backup (авто-миграция до v3); живые запросы — только системный `curl`; после правок `src/taberna/` перезапускать `taberna` MCP в IDE.
- **Оценка**: офлайн `scripts.replay --labels`, `scripts.measure --windows`, `scripts.measure_queue` на приватных снимках ([QUEUE_EVALUATION](docs/QUEUE_EVALUATION.md), [ACCEPTANCE](docs/ACCEPTANCE.md), [PILOT](docs/PILOT.md)). Архивы полевых прогонов: `scripts.eval_archive` в `.private/evals/`.

## Эстафета

- **Активный план**: нет.
- **Последний этап**: ветка `chore/organize-token-efficiency` — реорганизация агентных доков (единые источники правды, лёгкий `AGENTS.md`), тихий вывод проверок.
- **Следующий шаг**: слить ветку в `main`; при необходимости повторная полевая симуляция (`field-eval`) на свежем `HEAD`.
- **Не проверены**: живой OLX после последних правок `src/taberna/`, независимая выборка пилота, `make smoke-systemd`.
