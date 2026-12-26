# Taberna — состояние проекта

Стабильные правила, карта модулей и команды — в [AGENTS.md](AGENTS.md). Архитектура — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5, Linux systemd user.
- **Статус**: кандидат `0.1.0`. Локальная приёмка Ф1–Ф6 пройдена из установленного wheel.
- **CI**: `.github/workflows/ci.yml` (Python 3.13, 3.14, 3.15, pinned SHA, без systemd).
- **Быстрая проверка**: `make test-fast`.
- **Полная проверка**: `make check` (`lock-check`, `docs-check`, `lint`, `format-check`, `typecheck`, `shellcheck`, `test` ≥90% с ветвями, `build`, `smoke`) и локально `make smoke-systemd`.
- **База**: v3 (добавлены индексы для `offers.seller_id`, `items(plan,scope)`, `runs(plan,revision,mode,id)`, `events(plan,seq)`; авто-миграция v1→v2→v3, до первого открытия старой базы сделать backup).
- **Сравнение и сигналы**: `results(new_to_plan)` сравнивает ID текущих редакций; аналоги берутся из всего читаемого плана. `alert_checks=false` теряет 13 из 35 подходящих на сохранённых выборках.
- **Запросы и сбои**: системный `curl` (путь в `doctor`). После 3 ошибок страницы при частичном успехе сегмент `unresolved`; повтор через `sync mode="retry"` (или `full`). Запрет доступа и 429 не пропускаются.
- **Пробелы охвата**: отдельные ошибки содержимого учитываются в `skipped_malformed`. Ценовые диапазоны делятся до 10 млн ₸. `retry` пропускает родительский сегмент с ограничением по лотам без цены и обменам.
- **Backup/Restore**: жёсткая ссылка при публикации; restore проверяет копию, сбрасывает `views` и сохраняет наиболее строгие ограничения доступа.
- **Открытый пилот**: из 766 ID в `check` осталось 156. Полевая польза по §7 и задержка новых событий на площадке не подтверждены. Постоянная служба не включена.
- **Офлайн-оценка**: `scripts.replay --labels` и `scripts.measure --windows` на приватных снимках (см. `docs/ACCEPTANCE.md` и `docs/PILOT.md`).
- **Бэклог false negatives**: приоритизированный список задач по сбору, сигналам, фильтрации и ценам — в [docs/FALSE_NEGATIVES_BACKLOG.md](docs/FALSE_NEGATIVES_BACKLOG.md).
