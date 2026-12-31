# Taberna — состояние проекта

- **Версия**: `0.4.0` (минималистичная архитектура).
- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5 (`v5`, с авто-миграцией `v4 → v5`), системный `curl` (`>= 7.83`, HTTP/2 + compression).
- **Модули**: `db.py`, `olx.py`, `crawl.py`, `catalog.py`, `tools.py`, `app.py` (8 MCP-инструментов + CLI `mcp`, `doctor`, `unblock`, `watch`, `backup`).
- **Проверки**: `make check` (`ruff`, `ty`, `pytest`).
