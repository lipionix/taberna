---
name: project-hygiene
description: Synchronize docs, CHANGELOG.md, PROJECT_STATE.md, module maps, git hooks, and clean up completed plans before committing.
---

# Project Hygiene (Актуализация проекта)

Используй по запросу «актуализируй проект» и перед закрытием крупной серии коммитов или релиза. Базовый чеклист — **Definition of Done** и таблица **Anti-drift** в `AGENTS.md`; здесь только дополнительные шаги.

1. **Ревизия**: `git status`, `git log -n 15 --oneline` → сверить с `CHANGELOG.md` (`## [Unreleased]`).
2. **Планы и архивы**: удалить реализованные планы из `docs/plans/` (остаётся только `README.md`); закрытые аудиты — в `docs/archive/`, ссылки на них актуальны. Неотслеживаемые черновики без ссылок — удалить. `.private/` не трогать.
3. **Единые источники правды** (не дублировать):
   - карта модулей — только `docs/ARCHITECTURE.md`;
   - команды — только `make help` (описания `## ...` в `Makefile`);
   - `PROJECT_STATE.md` — ≤60 строк: стек, команды, gotchas, `## Эстафета`; без истории изменений и описаний поведения.
   - `AGENTS.md` грузится в каждый ход — держать коротким, детали выносить по ссылкам.
4. **Контракты**: при изменении `api.py`, `schemas.py`, `app.py`, `guides.py`, `instructions.md` → `make docs-sync`. Хуки: `git config core.hooksPath` = `.githooks` (иначе `make setup`).
5. **Финал**: `make mcp-smoke`, `make check`, чистый `git status`, коммит без трейлеров.
