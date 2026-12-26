---
name: project-hygiene
description: Synchronize docs, CHANGELOG.md, PROJECT_STATE.md, module maps, git hooks, and clean up completed plans before committing.
---

# Project Hygiene (Актуализация проекта)

Используй по запросу «актуализируй проект» и как финальный чеклист перед закрытием крупной серии коммитов или релиза.

## Чеклист (выполнять целиком)

1. **Ревизия изменений**: посмотри `git status` и `git log -n 15 --oneline`, сопоставь с `CHANGELOG.md` (`## [Unreleased]`).
2. **Временные планы и архивы**:
   - Проверь `docs/plans/`: удали все уже реализованные планы.
   - Убедись, что закрытые исторические аудиты лежат в `docs/archive/`, а ссылки на них в `PROJECT_STATE.md`, `CONTRIBUTING.md`, `README.md` и внутри самих файлов актуальны.
   - Удали неотслеживаемые черновики/скрипты, если на них нет ссылок и они не нужны. Не трогай `.private/`.
3. **Синхронизация документации**:
   - `AGENTS.md` и `docs/ARCHITECTURE.md`: все модули `src/taberna/` перечислены, описание `make test-fast` совпадает с `Makefile`.
   - `CONTRIBUTING.md`: команды и структура каталогов актуальны.
   - `PROJECT_STATE.md`: ≤60 строк, актуальный статус, команды и секция `## Эстафета`.
   - `CHANGELOG.md`: все заметные изменения после последнего тега отражены в `## [Unreleased]`.
4. **Контракты и проверки**:
   - Если менялись `api.py`, `schemas.py`, `app.py`, `guides.py`, `instructions.md` → `make docs-sync`.
   - Проверь, что хуки активны (`git config core.hooksPath` → `.githooks`), при необходимости выполни `make setup`.
   - Прогони `make mcp-smoke` и полный `make check`.
5. **Коммит и напоминание**:
   - Проверь `git status` (никаких `.private/`, `*.sqlite*`, артефактов сборки).
   - Сделай аккуратный коммит без трейлеров (`Co-authored-by`).
   - Если в сессии менялся `src/taberna/`, напомни пользователю перезапустить `taberna` MCP в IDE.
