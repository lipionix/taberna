# Taberna — состояние проекта

Стабильные правила, карта модулей, плейбуки и команды — в [AGENTS.md](AGENTS.md). Архитектура — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

- **Стек**: Python 3.13+, `uv.lock`, Pydantic v2, MCP SDK v2 (stdio), SQLite WAL + FTS5, Linux systemd user.
- **Статус**: `0.2.0` (`taberna --version`, совпадает с версией MCP) + `offer_photos` в `Unreleased`. Локальная приёмка Ф1–Ф6 пройдена из установленного wheel.
- **CI**: `.github/workflows/ci.yml` (Python 3.13, 3.14, 3.15, pinned SHA, без systemd).
- **Быстрая проверка**: `make test-fast` и `make mcp-smoke`.
- **Полная проверка**: `make check` (`lock-check`, `docs-check`, `lint`, `format-check`, `typecheck`, `shellcheck`, `test` ≥90% с ветвями, `build`, `smoke`) и локально `make smoke-systemd`. Первичная настройка окружения и хуков: `make setup`.
- **База**: v3 (индексы для `offers.seller_id`, `items(plan,scope)`, `runs(plan,revision,mode,id)`, `events(plan,seq)`; авто-миграция v1→v2→v3, до первого открытия старой базы сделать backup).
- **Сравнение и сигналы**: `results(new_to_plan)` сравнивает ID текущих редакций; аналоги берутся из всего читаемого плана. В пилоте 0.1.0 `alert_checks=false` пропустил 13 из 35 подходящих на сохранённых выборках.
- **Запросы и сбои**: системный `curl` (путь в `doctor`). После 3 ошибок страницы при частичном успехе сегмент `unresolved`; повтор через `sync mode="retry"` (или `full`). Запрет доступа и 429 не пропускаются. `offer_photos` грузит проверенные фото `apollo.olxcdn.com` по запросу (`ImageContent` в MCP, метаданные в CLI) без записи бинарников в БД.
- **Пробелы охвата**: отдельные ошибки содержимого учитываются в `skipped_malformed`. Ценовые диапазоны делятся до 10 млн ₸. `retry` пропускает родительский сегмент с ограничением по лотам без цены и обменам.
- **Повтор и свежие лоты**: `fresh` начинает с непройденных сегментов предыдущего опроса и идёт до первой известной страницы или пяти страниц на сегмент. После него `retry` сохраняет приоритет пробелов последнего полного обхода и его повторов. Worker сначала завершает очередь проверок карточек.
- **География аналогов**: в personal с `other_cities=true` при нехватке трёх аналогов Алматы допускается медиана по РК с предупреждением. Перепродажа только в Алматы.
- **Backup/Restore**: жёсткая ссылка при публикации; restore проверяет копию, сбрасывает `views` и сохраняет наиболее строгие ограничения доступа.
- **Первичный разбор**: `results(group="pending")` выдаёт 15 компактных карточек, `compact=false` возвращает полные. Порядок из `market/queue.py` независим от допуска к ценам. Автоматические исключения доступны в конце.
- **Пилот и архивы**: [офлайн-сравнение](docs/QUEUE_EVALUATION.md) по 1 354 ID (`scripts.measure_queue`), закрытый бэклог P0–P2 и ранний аудит перенесены в [docs/archive/](docs/archive/FALSE_NEGATIVES_BACKLOG.md). Офлайн-оценка: `scripts.replay --labels` и `scripts.measure --windows` на приватных снимках (см. `docs/ACCEPTANCE.md` и `docs/PILOT.md`). Перенос на независимую выборку, польза по §7 и реальная задержка пока не подтверждены; постоянная служба не включена.

## Эстафета

- **Активный план**: нет (`docs/plans/field-eval-fixes.md` реализован и удалён).
- **Последний подтверждённый этап**: исправления P0–P2 по итогам полевой оценки `field-eval` (multi-value цели и `target_values`, мягкий `check` при фразах дефекта, строгие верхнеуровневые аргументы MCP и `additionalProperties: false`, `OfferSummary.photos_total`, `StatusOut.items_in_scope`/`pending_reviews`, уточнения `instructions.md`, `guides.py` и `api.py`).
- **Следующий шаг**: перезапустить MCP-сервер `taberna` в IDE перед ручной проверкой; при необходимости провести независимую пилотную выборку и `make smoke-systemd`.
- **Непроверенный скоуп**: независимая выборка пилота и `make smoke-systemd`.
