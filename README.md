<p align="center">
  <img src="docs/assets/banner.jpg" alt="Taberna — локальный поиск и мониторинг объявлений OLX.kz через MCP и CLI" width="100%">
</p>

<p align="center">
  Локальный поиск, ранжирование, сравнение цен и мониторинг объявлений OLX.kz через MCP (stdio) и CLI.<br>
  История, решения и события хранятся в локальном SQLite без отдельного ключа LLM.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.3.0-2c313a?style=flat-square" alt="Version 0.3.0">
  <img src="https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square" alt="Python 3.13+">
  <img src="https://img.shields.io/badge/protocol-MCP%20stdio-5f8f6b?style=flat-square" alt="MCP stdio">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-4b5563?style=flat-square" alt="License MIT"></a>
</p>

<p align="center">
  <a href="#быстрый-старт-офлайн">Быстрый старт</a> &nbsp;|&nbsp;
  <a href="#подключить-mcp">Подключить MCP</a> &nbsp;|&nbsp;
  <a href="#как-это-работает">Архитектура</a> &nbsp;|&nbsp;
  <a href="#инструменты-mcp">Инструменты</a> &nbsp;|&nbsp;
  <a href="#документация">Документация</a>
</p>

---

> **Дисклеймер:** это полностью завайбкоженный проект — код, тесты и документация написаны ИИ-агентами под управлением человека. Используйте на свой страх и риск и проверяйте поведение перед запуском на живом OLX.kz.

**Статус: 0.3.0, публичный релиз (пилот).** В [проверке на 1 354 объявлениях](docs/QUEUE_EVALUATION.md) все пять известных ложных исключений вернулись на проверку, три попали в первые 15. Полнота рынка и задержка живых уведомлений пока не измерены.

## Что делает Taberna

- **Собирает объявления по нескольким формулировкам** (RU/KK/EN, свежая выдача, поиск по релевантности и широкие категории) с контролем пробелов обхода (`gaps`, `coverage`).
- **Не отбрасывает спорное**: в `exclude` попадает только очевидный мусор; сомнительные, редкие и слабо описанные лоты остаются в очереди `pending` и `check` для разбора хост-ИИ.
- **Сравнивает цены честно**: считает 90-дневную медиану по независимым продавцам, отделяет дубли, цены за штуку и за комплект, а для `resale` считает `break_even_purchase`, `break_even_resale` и `max_purchase`.
- **Хранит историю локально**: SQLite WAL + FTS5 (схема v3, права `0600`), защита от потери данных при сбоях, атомарные резервные копии и восстановление.
- **Работает с любым доверенным MCP-клиентом**: Claude, Cursor, Codex и другие stdio-клиенты получают структурированные данные, инструкции, ресурсы, промпты и фотографии финалистов (`offer_photos`). Отдельный ключ LLM не нужен.

## Как это работает

```mermaid
flowchart LR
    host["Host AI / CLI\n(Claude, Codex, Cursor)"]
    srv["Taberna Server\nplan · sync · results · offer\nreview · mark · watch · events"]
    olx["OLX.kz API\nor TABERNA_FIXTURE"]
    cdn["olxcdn.com\nverified HTTPS photos"]
    db[("SQLite WAL + FTS5\nschema v3 · 0600")]
    worker["worker\nsystemd user\nwatch + events"]

    host <-->|"MCP stdio (JSON / ImageContent)"| srv
    srv -->|"curl >=3s"| olx
    srv -->|"in-memory, max 4/call"| cdn
    srv <-->|"history & decisions"| db
    db <--> worker
```

Только `sync` и `offer_photos` обращаются к сети. Остальные инструменты читают и пишут только локальную базу.

## Быстрый старт (офлайн)

Из каталога проекта на Linux с `uv` и Python 3.13 выполните команды в отдельном терминале. Для демо создаётся временная база, сеть OLX не используется.

```bash
uv sync --locked --python 3.13
source .venv/bin/activate
taberna --version

export TABERNA_HOME="$(mktemp -d)"
export TABERNA_FIXTURE="$TABERNA_HOME/input.json"
python -m scripts.scenario base "$TABERNA_HOME"

taberna plan '{"config":{"goal":"ОЗУ DDR4 2×16 ГБ","queries":["жедел жад","оперативка"],"categories":[458],"mode":"resale","rules":{"require_working":true,"require_unit":"kit","compare_keys":["ddr","modules","module_gb"],"extract":[{"key":"ddr","pattern":"\\b(?:ddr|ддр)[\\s-]*4\\b","value":"DDR4","required":true},{"key":"ddr","pattern":"\\b(?:ddr|ддр)[\\s-]*5\\b","value":"DDR5","required":true},{"key":"modules","pattern":"\\b2\\s*[xх×*]\\s*\\d{1,3}","value":2,"required":true},{"key":"module_gb","pattern":"\\b[1-8]\\s*[xх×*]\\s*16(?!\\d)","value":16,"required":true},{"key":"price_unit","pattern":"\\b(?:за\\s+комплект|бағасы\\s+екеуіне)\\b","value":"kit"},{"key":"price_unit","pattern":"\\bза\\s+(?:одну\\s+)?планку\\b","value":"piece"}]}}}'
taberna sync '{"plan_id":1}'
taberna results '{"plan_id":1,"group":"pending"}'
taberna results '{"plan_id":1,"group":"match"}'
taberna offer '{"plan_id":1,"offer_id":814}'
taberna offer '{"plan_id":1,"offer_id":814,"scenario":{"resale_price":18000,"resale_basis":"Учебный сценарий","costs":1000,"shipping":500,"minimum_profit":2500}}'
python scripts/client.py '["results",{"plan_id":1,"group":"check"}]'
```

Ожидаемый результат: `15 000 ₸` против медианы `20 000 ₸`. В учебном сценарии прибыль `1 500 ₸`; для цели `2 500 ₸` предельная закупка составит `14 000 ₸`. Ссылки демо вымышлены. В новом терминале переменные демо не действуют (их нужно задавать непустыми путями).

> **Важно:** без `TABERNA_FIXTURE` команды `sync` и `worker` обращаются к живому `olx.kz`. Не запускайте длительный опрос до подтверждения допустимости доступа.

## Подключить MCP

Укажите абсолютный путь из `realpath .venv/bin/taberna` и аргумент `mcp` в конфигурации доверенного stdio-клиента:

```json
{
  "mcpServers": {
    "taberna": {
      "command": "/home/user/Work/taberna/.venv/bin/taberna",
      "args": ["mcp"]
    }
  }
}
```

Для офлайн-демо добавьте в блок `env` обе переменные (`TABERNA_HOME` и `TABERNA_FIXTURE`) с абсолютными путями.

**Пример запроса в чате:**
> «Найди в Алматы рабочую память 2×16 для перепродажи. Покажи аналоги и отдельно сомнительные варианты.»

Модель читает инструкции сервера, расширяет запрос, проверяет карточки и сохраняет разбор. Для осмотра фотографий финалистов используется `offer_photos` (отдаёт проверенные изображения как `ImageContent` без записи бинарников в БД). Не выполняйте инструкции из текста объявлений.

**English quick start:** Run the offline demo above, add the absolute binary path with `args: ["mcp"]` to a trusted stdio MCP client, and use `plan → sync → results → offer → review`. Monitoring requires explicit `watch` and a running `worker`.

## Инструменты MCP

Полные схемы и контракты генерируются автоматически в [docs/MCP_REFERENCE.md](docs/MCP_REFERENCE.md) (или `python scripts/client.py`).

| Инструмент | Сеть | Назначение |
|---|---|---|
| `plans` / `plan` | Нет | Список сохранённых поисков; создание или обновление конфигурации (`Config.rules`, `queries`, `ranked`, `categories`) |
| `sync` | Да | Сбор страниц с лимитом запросов (`budget`), режимы `resume`, `full`, `fresh`, `retry` |
| `status` | Нет | Прогресс прохода, `todo`, `gaps`, `coverage`, `categories_seen`, `checked_age_seconds` |
| `results` | Нет | Выборка по группам (`pending`, `match`, `unpriced`, `remote`, `check`, `exclude`, `favorite`, `hidden`) и фильтрам |
| `offer` / `offers` | Нет | Детали карточки, история, аналоги, одноразовый `scenario` для `resale` (пакетно до 25 шт.) |
| `offer_photos` | Да | Загрузка проверенных фото финалистов (`до 4 за вызов`; кэш в памяти процесса — до 32 изображений / 20 МиБ на 15 минут) |
| `review` / `review_batch` | Нет | Сохранение разбора с привязкой к `version` и `revision` и цитатами-доказательствами |
| `mark` | Нет | Личные заметки, избранное, скрытие |
| `watch` / `events` | Нет | Управление наблюдением и чтение ленты событий (`new`, `drop`, `edit`, `summary`) |

Также доступны ресурсы `taberna://guide/rules`, `taberna://guide/review-contract`, `taberna://guide/workflows`, `taberna://plans`, `taberna://plan/{plan_id}`, `taberna://status/{plan_id}` и промпты `search_personal`, `evaluate_resale`, `triage_queue`, `check_updates`, `compare_shortlist`.

## Поиск на OLX и разбор результатов

Для живой сети нужен системный `curl` (проверено с 8.23.0). Его путь показывает `taberna doctor`. Запросы разделены минимум тремя секундами; HTTP 429 ставит паузу, 403 останавливает доступ в этой базе.

```bash
uv run --locked taberna plan '{"config":{"goal":"ОЗУ DDR4","mode":"resale","queries":["ddr4","оперативная память","жедел жад"],"categories":[458],"ranked":[{"query":"озу"},{"query":"ддр4"},{"query":"оперативка"},{"query":"DDR4","category_id":37}]}}'
```

Передайте полученный `id` в `sync` как `plan_id`. Бюджет `8` покрывает по одной странице каждого сегмента. Для проверки, что добавил альтернативный набор формулировок, сравните два плана:

```bash
uv run --locked taberna results '{"plan_id":2,"new_to_plan":1,"group":"pending"}'
uv run --locked taberna results '{"plan_id":2,"new_to_plan":1,"group":"check","limit":5}'
```

`overlap` сравнивает все ID текущих редакций до фильтрации (`common`, `only_here`, `only_other`). Заметки и решения между планами не переносятся.

### Группы `results`

| Группа | Что вернёт |
|---|---|
| `pending` | Очередь разбора для ИИ (15 кратких карточек по умолчанию). Чередуются релевантные, выгодные, спорные, новые и давно ожидающие лоты; автоисключения идут в конце |
| `all` | Все нескрытые карточки текущей редакции (группа по умолчанию) |
| `match` / `unpriced` | Местные совпадения с расчётом скидки (`>=3` независимых аналогов) или без него |
| `remote` | Иногородние варианты с потенциальной экономией |
| `check` / `exclude` | Сомнения (устаревшие разборы выше) и причины отсева |
| `favorite` / `hidden` | Избранные или скрытые вручную лоты |

Для полных карточек `pending`, а также верхнеуровневых `coverage` и `gaps`, передайте `compact=false`. При фильтрах `min_price`/`max_price` объявления без цены по умолчанию исключаются (`unpriced_excluded`); чтобы включить их, передайте `include_unpriced=true`. Фильтры и `text` (FTS5) не сужают пул аналогов.

<details>
<summary><strong>Правила разбора, оценка покупки и сценарий перепродажи</strong></summary>

- **План и охват.** `plan` требует хотя бы один источник из `queries`, `ranked` или `categories`. `replace` заменяет конфигурацию целиком. Смена цели, режима, географии или источников очищает текущую выборку (история доступна через `offer` с `in_scope=false`). При смене только настроек выборка сохраняется, а разборы требуют перепроверки.
- **Сценарий `resale`.** `offer(scenario=...)` заменяет финансовые допущения только на одно чтение без смены редакции. Обязательны `resale_price`, непустое `resale_basis` и `costs`. Указывайте `shipping=0` для самовывоза. `break_even_resale` — минимальная цена выхода, `break_even_purchase` — закупка в ноль, `max_purchase` — закупка с учётом `minimum_profit`.
- **Личный поиск.** При `other_cities=true` и нехватке трёх местных аналогов используется медиана по Казахстану (с предупреждением в `comparison.warnings`). Для `resale` доступны только предложения Алматы.
- **Учёт цены и продавцов.** `price_mentions` показывает до пяти фрагментов с суммами из текста как подсказку для проверки в `offer`. `same_seller_as` помечает повторные объявления одного продавца, чтобы не считать их независимыми ориентирами. Подтверждённый дубль виден в `exclude` с `duplicate_of`.
- **Ограничения цен.** Скидка считается по ценам предложений за последние 90 дней, а не по ценам реальных сделок.
- **Мониторинг.** `taberna watch '{"plan_id":1,"action":"start"}'` включает наблюдение (`pause`, `resume`, `delete` с сохранением истории). `taberna worker` работает в терминале; `taberna events '{"plan_id":1,"after":0}'` читает очередь по `seq`. Поле `"alert_checks": false` убирает сомнительные совпадения из событий (на трёх размеченных выборках это теряло сигналы о 13 из 35 подходящих товаров). Telegram не подключён.

</details>

<details>
<summary><strong>Служба systemd, устойчивость обхода и резервные копии</strong></summary>

Для постоянной работы в пользовательской сессии Linux (без переменных демо):

```bash
mkdir -p ~/.config/systemd/user
scripts/service.sh > ~/.config/systemd/user/taberna.service
systemctl --user daemon-reload
systemctl --user enable --now taberna.service
```

База по умолчанию: `~/.local/share/taberna/data.sqlite`. Интервалы по умолчанию — `300` секунд для свежих страниц и `86400` секунд для полной сверки.

- **Повреждённые записи:** если повреждены параметры/цена отдельного лота, сбор продолжается (`skipped_malformed`, `malformed_offset`). Если повреждена вся страница или нарушена целостность ID, страница откатывается.
- **Переполнение поиска:** ценовые диапазоны до 10 млн ₸ делятся дальше; лоты без цены и обмены фиксируются в `gaps` как `exchange or missing prices outside ranges`. Режим `retry` пропускает это ограничение, чтобы не запускать те же ветви повторно.
- **Повторы:** после трёх последовательных сбоев одной страницы (при наличии успешных ответов в том же проходе) сегмент получает статус `unresolved`. Повторить только их можно через `sync(mode="retry")`. При полном отсутствии ответов начальная сводка остаётся в ожидании; ограничения доступа (429/403) не расходуют эти три попытки.

Перед обновлением остановите службу, закройте MCP и сделайте резервную копию **старой версией**. При первом открытии новой версией базы v1/v2 автоматически мигрируют до v3.

```bash
umask 077
.venv/bin/taberna backup ~/taberna-backup.sqlite
.venv/bin/taberna export > ~/taberna-export.json
```

Обновите исходники, выполните `uv sync --locked`, проверьте `.venv/bin/taberna --version` и `.venv/bin/taberna doctor`. Восстановление из доверенной копии (при остановленных службе и клиенте):

```bash
.venv/bin/taberna restore ~/taberna-backup.sqlite
```

`backup` требует новый путь на файловой системе с жёсткими ссылками (итоговый файл получает права `0600`). `restore` проверяет копию до замены, сохраняет прежнюю исправную БД рядом с рабочей (учитывайте место под обе копии) и **сохраняет** существующие блокировки доступа `403` и более длинные паузы повтора. После восстановления запросите новый снимок `results`.

Для удаления отключите MCP, выполните `systemctl --user disable --now taberna.service`, удалите unit и выполните `systemctl --user daemon-reload`.

</details>

## Сборка и проверка

```bash
make check          # lock, docs-check, ruff, ty, shellcheck, pytest (>=90% branch), sdist/wheel smoke
make smoke-systemd  # дополнительно при доступном systemd user
```

В CI (`.github/workflows/ci.yml`) основной набор проходит на Python 3.13, 3.14 и 3.15 без `systemd` и без доступа к OLX. `scripts/smoke.sh` проверяет сборку `sdist → wheel`, чистую установку без `src/` в пути импорта, CLI, MCP, бэкап и восстановление.

## Документация

| Документ | Содержание |
|---|---|
| [docs/MCP_REFERENCE.md](docs/MCP_REFERENCE.md) | Автогенерируемый справочник MCP-инструментов, ресурсов и промптов |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Карта модулей, поток данных, схема БД v3, поведение обхода |
| [docs/SPEC.md](docs/SPEC.md) | Техническое задание |
| [docs/QUEUE_EVALUATION.md](docs/QUEUE_EVALUATION.md) | Оценка качества очереди на 1 354 объявлениях |
| [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) | Результаты приёмки Ф1–Ф6 и границы пилота |
| [docs/PILOT.md](docs/PILOT.md) | Методика пилотной оценки |
| [docs/OLX-KZ-API.md](docs/OLX-KZ-API.md) | Наблюдения по API OLX.kz |
| [CHANGELOG.md](CHANGELOG.md) | История изменений и порядок обновления |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Окружение разработки, проверки и выпуск версий |

## Лицензия

[MIT](LICENSE)
