# Changelog

Все заметные изменения в Taberna фиксируются в этом файле.
Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), версионирование — [Semantic Versioning](https://semver.org/lang/ru/).

## [0.1.0] - 2026-12-26

### Добавлено
- Локальный поиск, сравнение цен и мониторинг объявлений OLX.kz через общий API для CLI и MCP stdio.
- Хранилище SQLite WAL v2 с FTS5-индексом, историей версий объявлений, привязкой решений к `(revision, version)` и очередью событий.
- Поддержка `ranked`-запросов, сравнения планов (`results(new_to_plan)`), одноразовых сценариев перепродажи (`offer(scenario=...)`) и явного учёта пробелов (`gaps`, `unresolved`).
- Команды `worker`, `doctor`, `export`, `backup` (атомарная публикация через жёсткую ссылку) и `restore` (проверка копии и сохранение ограничений доступа).
- CI на Python 3.13–3.15 с `uv lock --check`, `ruff`, `ty`, `coverage` ≥90% с ветвями и изолированным smoke-тестом `sdist → wheel`.
