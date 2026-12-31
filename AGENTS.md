# AGENTS.md — Taberna

Статус: [PROJECT_STATE.md](PROJECT_STATE.md) · Архитектура/БД: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Команды: `make help`.

## Правила работы
- **Минимализм**: не добавляй лишних абстракций, DSL, обёрток и зависимостей без явной необходимости. Всю смысловую фильтрацию делает хост-ИИ; ядро отвечает за сбор, SQLite/FTS5, медиану цен и фото.
- **Приватность и сеть**: не коммить `.private/`, `.vendor/`, `data/`, `.env*`, `*.sqlite*`, `*.db*`. Тесты запускаются только офлайн (`TABERNA_FIXTURE` + временный `TABERNA_HOME`); живой `olx.kz` — только по явному запросу.
- **Проверка**: `make check` (`ruff`, `ty`, `pytest`). После правок `src/taberna/` напомнить перезапустить `taberna` MCP в IDE.
