# План правок по итогам живого QA и ревью Gemini Neon (Medium)

Основание: живые симуляции `olx.kz` / `apollo.olxcdn.com` и read-only ревью старшей модели Gemini Neon (Medium) на `HEAD` (`39f0d96`). P0-блокеров не осталось (порт `:443` исправлен в `bb44e5e` и проверен на 3/3 живых `image/webp`; ссылки `docs/archive/` починены в `39f0d96`).

## Цель и скоуп

Устранить 2 подтверждённых P1-дефекта и внести 2 точечных P2-улучшения без изменения схемы SQLite и без добавления новых зависимостей:

- **P1-1**: исправить универсальный regex неисправности (`"требуется ремонт"` / `"не требуется ремонт"`).
- **P1-2**: сделать `analysis["reason"]` информативным при конфликтах (показывать конфликтующие ключи и значения в пределах 100 символов `brief()`) и отфильтровать нерелевантные ключи из `_question()` при заданных `rules`.
- **P2-1**: задокументировать маршрутизацию иногородних `match → check` (при неподтверждённой экономии с доставкой) в `WORKFLOWS_GUIDE` и добавить описание поля `ResultsOut.visible_decisions`.
- **P2-2**: расширить тесты граничных случаев порта `:443` в `tests/test_photos.py`.

**Явно вне скоупа (не менять по итогам ревью):**
- Не менять `_classify()` в `src/taberna/catalog.py`: перевод иногородних `match` без подтверждённой экономии в `group="check"` — корректное поведение.
- Не исключать автоматически объявления с противоречивыми сигналами (`working` + `faulty`) — остаётся `check` («охват > фильтрация»).
- Не расширять `_MIXED` / `_PLAIN_MODEL` на произвольную кириллицу+цифры (риск ложных совпадений моделей на `к2`, `в12`, `д1`).
- Не менять `src/taberna/photos.py`, `source.py`, `app.py`, `api.py` (логика и безопасность `offer_photos` признаны чистыми).

## Инварианты

- Универсальное ядро `src/taberna/` без зашитых категорийных словарей/брендов.
- Охват > фильтрация: противоречия остаются в `check`.
- Без новых зависимостей и изменений схемы SQLite.
- Без живых запросов к `olx.kz` в тестах (`TABERNA_FIXTURE` и временный `TABERNA_HOME`).
- Ветвящееся покрытие ≥ 90%.

## Пошаговый план

### Батч 1 — P1 (универсальные сигналы и прозрачность конфликтов)

1. **`src/taberna/market/evidence.py`** (P1-1 — `"требуется ремонт"`):
   - Строка ~107 (`_FAULT`): заменить `требует\s+ремонт\w*` → `требует(?:ся)?\s+ремонт\w*`.
   - Строка ~130 (`_DIRECT_FAULT`): заменить `требует\s+ремонта` → `требует(?:ся)?\s+ремонта?`.
   - Строка ~179 (снятие отрицаний перед `_FAULT`): заменить `требует\s+ремонт\w*` → `требует(?:ся)?\s+ремонт\w*`.

2. **`src/taberna/market/selection.py`** (P1-2 — информативный `reason` конфликта и согласованный `relevant`):
   - В `assess()` (~строки 372–383) вычислить:
     ```python
     conflict_keys = [
         k
         for k, entries in evidence.items()
         if facts.get(k) is None and (rules is None or k in relevant)
     ]
     ```
     (проверить точное условие для `relevant` в `assess()`, чтобы не расходилось с флагом `conflict`).
   - Передать `conflict_keys` в `_check_rules(...)`.
   - В `_check_rules()` (~строки 249–254):
     - вместо статичной строки `"Характеристики в объявлении противоречат друг другу"` сформировать компактную строку, хорошо помещающуюся в лимит 100 символов `queue.brief()`, например:
       `"Противоречие: model (A7III / FX30)"` (показывать по 2–3 уникальных значения на конфликтующий ключ, при необходимости аккуратно обрезая).
     - передавать в `_question(...)` именно `conflict_keys`, а не все `k for k in evidence if facts.get(k) is None`.
   - Полные цитаты и источники остаются в `offer.analysis.evidence[key]`.

### Батч 2 — P2 (документация схемы и тесты `:443`)

3. **`src/taberna/guides.py`** (строка ~103, `WORKFLOWS_GUIDE`):
   - Добавить одно предложение о том, что иногородние `match`-лоты без подтверждённой экономии с доставкой маршрутизируются в `group="check"`, поэтому `group="check"` может превышать `visible_decisions.check`.
4. **`src/taberna/schemas.py`** (строка ~507, `ResultsOut.visible_decisions`):
   - Заменить `visible_decisions: dict[str, int]` на `Annotated[dict[str, int], Field(description="Pre-classification analysis decision counts (before unpriced and non-Almaty shipping-check routing).")]`.
5. **`tests/test_photos.py`** (строки ~147–188):
   - Добавить в `ok`: `"HTTPS://FRANKFURT.APOLLO.OLXCDN.COM:443/v1/files/b-KZ/image"`.
   - Добавить в `bad_urls`:
     - `"https://ireland.apollo.olxcdn.com:0443/v1/files/a/image"`
     - `"https://user@ireland.apollo.olxcdn.com:443/v1/files/a/image"`
     - `"https://ireland.apollo.olxcdn.com:/v1/files/a/image"`

## Тесты и проверки

1. **`tests/test_selection.py`**:
   - `"Кофеварка Kitfort KT-781 требуется ремонт"` (без заявления об исправности) → `decision == "exclude"`, `facts["condition"] == "faulty"`.
   - `"Отличное состояние, не требуется ремонт"` → не `exclude`, `facts["condition"] != "faulty"`.
   - `"Двигатель работает, требуется ремонт"` → `decision == "check"`, `conflict is True`.
   - Конфликт нескольких моделей или `working`+`faulty` → в `analysis["reason"]` есть имя конфликтующего ключа и уникальные значения.
   - При заданных `rules` нерелевантные ключи не попадают в `question` / `conflict_keys`.
2. **`tests/test_queue.py`**:
   - `brief(card)["reason"]` сохраняет конфликтующее поле и значения без потери из-за обрезки до 100 символов.
3. **`tests/test_photos.py`**:
   - Новые `:443` кейсы (регистр схемы/хоста, `:0443`, `user@host:443`, пустой порт `:`).
4. Обязательные команды:
   ```bash
   make docs-sync
   make test-fast
   make check
   ```

## Definition of Done

1. Выполнены **все** пункты (`P1-1`, `P1-2`, `P2-1`, `P2-2`) и добавлены регрессионные тесты.
2. Обновлён `CHANGELOG.md` (`## [Unreleased]`), `PROJECT_STATE.md` (очищена секция `## Эстафета` или указано завершение).
3. Удалён этот файл плана `docs/plans/live-qa-fixes.md`.
4. Пройден `make check` (`docs-check`, `lint`, `format-check`, `typecheck`, `test` ≥90% с ветвями, `build`, `smoke`).
5. Сделан аккуратный коммит без `Co-authored-by`/трейлеров; `git status` чистый.
