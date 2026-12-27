---
name: field-eval
description: Run black-box human-style field simulations against a fresh Taberna MCP stdio server on live olx.kz, collect subagent debriefs, and escalate prioritization to a stronger model before coding.
---

# Field Eval (Black-Box симуляция MCP)

Используй только когда пользователь явно просит полевую симуляцию / проверку реального UX через ИИ-хоста.

## 1. Подготовка (обязательные правила)

1. **Свежий MCP-процесс и трасса**: никогда не используй долгоживущий MCP-процесс IDE — он может крутиться на старом коммите и сам по себе не трассируется (если не обернуть его запуск через `scripts/mcp_tap.py`). Каждый прогон запускает свежий `uv run --locked python -m taberna.app mcp` через `scripts/mcp_tap.py` (или `scripts/client.py --trace`).
2. **Автоматическое архивирование по умолчанию**: архивирование выполняется **автоматически** в каждой полевой симуляции (пользователю не нужно отдельно напоминать про сбор логов или трасс).
3. **Изоляция и лимиты**: оркестратор (а не чёрный ящик субагента) создаёт на каждый сценарий отдельный `TABERNA_HOME=$(mktemp -d)` и отдельный путь трассы `TRACE=$(mktemp -t mcp-trace-XXXXXX.jsonl)`, без `TABERNA_FIXTURE`. Бюджет на кейс — не более 15–20 запросов, пауза ≥2–3 с между шагами, без запуска постоянного `worker`. Для длинных экспериментов (>15 запросов или >2 мин) сначала сформулируй матрицу гипотез, бюджет и критерий остановки.
4. **Разнообразие категорий**: выбирай 2 не задокументированные ранее категории (например, ноутбуки, смартфоны, видеокарты, процессоры, велосипеды, аудио, инструменты), чтобы проверять универсальность ядра.

## 2. Шаблон оркестратора (3 шага)

```bash
# 1. Подготовка и запуск через прозрачный прокси трассировки
HOME_DIR=$(mktemp -d)
TRACE=$(mktemp -t mcp-trace-XXXXXX.jsonl)
STDERR_LOG=$(mktemp -t mcp-stderr-XXXXXX.log)
TABERNA_HOME="$HOME_DIR" uv run --locked python -m scripts.mcp_tap \
  --trace "$TRACE" --stderr-log "$STDERR_LOG" -- \
  uv run --locked python -m taberna.app mcp
# Альтернатива для scripts/client.py:
# TABERNA_HOME="$HOME_DIR" uv run --locked python -m scripts.client --trace "$TRACE" ...

# 2. Упаковка прогона в .private/evals/<run_id>/ (после debrief можно добавить --report report.md)
#    При обрыве или сбое передавай --status incomplete или --status failed
uv run --locked python -m scripts.eval_archive pack \
  --home "$HOME_DIR" --trace "$TRACE" --stderr-log "$STDERR_LOG" \
  --slug "<slug>" --category "<cat>" --scenario-id "<id>" \
  --model "<model>" --prompt "<prompt>" --status completed

# 3. Удалять временные файлы ТОЛЬКО после успешного pack
rm -rf "$HOME_DIR" "$TRACE" "$STDERR_LOG"

# Разбор архивов
uv run --locked python -m scripts.eval_archive list --last 10   # также: show <run_id>, compare <a> <b>, unpack <run_id> <dir>
```

> **Приватность и граница реплея**: архивы хранятся строго в `.private/evals/` (вне Git и `sdist`; запрещено коммитить, вставлять в PR/issues или передавать в `free-agent`). Снимок `db.sqlite.gz` воспроизводит пост-состояние БД для офлайн-проверок `catalog` / `market` / `review` / `scripts/measure_queue.py`, но **не** сырые HTTP-ответы `crawl` / `ingest` / `offer_photos` (для них нужен `scripts/replay.py`).

## 3. Прогон «как обычный человек»

1. Запусти 2 независимых недорогих субагента-пользователя (в Antigravity — `flash` / `Helium Low`, в Codex — `gpt-6-luna`; максимум 2 параллельно).
2. **Человеческий стиль запроса**: не давай субагенту готовые regex или технические термины Taberna. Ставь короткую, слегка неточную бытовую задачу (как реальный покупатель или перекуп) и при необходимости отвечай интерактивно, если агент уточняет детали.
3. Субагент обязан опираться только на `instructions.md`, `taberna://guide/*`, схемы инструментов и ответы MCP — **не читать исходники `src/taberna/`**.

## 4. Обязательный Debrief и эскалация сильной модели

1. В конце симуляции задай каждому субагенту 3 вопроса как проверяющий:
   - Где возникли ошибки валидации, непонятные поля или лишние вызовы?
   - Какие объявления могли быть потеряны (false negatives) и почему?
   - Чего не хватило в `instructions.md` / `guides.py` / ответах инструментов?
2. Собери компактную сводку фактов (без сырых JSON-дампов) и передай её на разбор сильной модели (`Gemini Neon Medium` в Antigravity или `GPT-6.3 Astra Medium/High` в Codex) для классификации дефектов по приоритетам `P0 / P1 / P2`.
3. Все предложенные правки проверяй на главный инвариант: **универсальное ядро и охват > фильтрация** (никаких словарей под конкретные категории).
4. Выдай пользователю короткий отчёт: результаты по кейсам, найденные проблемы `P0/P1/P2` и предложение реализовать пакет целиком.
