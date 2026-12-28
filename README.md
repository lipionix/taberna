<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.jpg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner.jpg">
  <img src="docs/assets/banner.jpg" alt="Taberna — локальный поиск и оценка цен на OLX.kz через MCP и CLI" width="100%">
</picture>

<p>
  <strong>Поиск, оценка цен по 90-дневной медиане и мониторинг OLX.kz в локальном SQLite.</strong><br>
  Работает через MCP-клиент (Claude, Codex, Cursor) или CLI без отдельного ключа LLM.
</p>

<p>
  <a href="https://github.com/lipionix/taberna/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/lipionix/taberna/ci.yml?branch=main&style=flat-square&label=CI" alt="CI status"></a>
  <a href="https://github.com/lipionix/taberna/releases/latest"><img src="https://img.shields.io/github/v/release/lipionix/taberna?style=flat-square&color=2c313a" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square" alt="Python 3.13+">
  <img src="https://img.shields.io/badge/protocol-MCP%20stdio-5f8f6b?style=flat-square" alt="MCP stdio">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-4b5563?style=flat-square" alt="License MIT"></a>
</p>

<p>
  <a href="#подключить-к-ии-ассистенту-mcp">Подключить MCP</a> &nbsp;|&nbsp;
  <a href="#офлайн-демо-без-доступа-к-olx">Офлайн-демо</a> &nbsp;|&nbsp;
  <a href="#как-это-работает">Архитектура</a> &nbsp;|&nbsp;
  <a href="#инструменты-mcp">Инструменты</a> &nbsp;|&nbsp;
  <a href="#документация">Документация</a>
</p>

</div>

---

> [!NOTE]
> **Дисклеймер:** код, тесты и документация этого проекта написаны ИИ-агентами под управлением человека. Перед запуском на живом OLX.kz проверьте работу в офлайн-демо.

## Зачем Taberna

Ручной поиск на доске объявлений по одной формулировке пропускает дешёвые лоты с опечатками, смешивает цену за штуку и за комплект и не помнит, сколько товар стоил вчера.

| Задача | Обычный поиск на OLX.kz | Taberna |
|---|---|---|
| Формулировки и языки | Один запрос за раз | Несколько запросов на RU/KK/EN и широкие категории в одном плане |
| Спорные объявления | Теряются в выдаче или режутся фильтрами | Остаются в очереди на проверку (`pending` и `check`); автоматически отсеивается только очевидный мусор |
| Оценка цены | На глаз по текущей странице | 90-дневная медиана по независимым продавцам с учётом дублей и единицы продажи |
| Расчёт перепродажи | Вручную в таблице | Расчёт прибыли, безубыточности и предельной закупки для любого лота (`offer`) |
| История и изменения | Не сохраняется | Локальная база SQLite WAL + FTS5 (`0600`), лента событий (`new`, `drop`, `edit`) и явные пробелы обхода |
| Работа с ИИ | Копипаст ссылок в чат | Стандартный MCP-сервер (stdio) плюс осмотр фото финалистов через `offer_photos` |

### Как это выглядит в диалоге

Вы пишете в Claude, Codex или Cursor обычным языком:

> «Найди в Алматы рабочую память DDR4 2×16 для перепродажи. Покажи аналоги и отдельно сомнительные варианты.»

Ассистент сам составляет план поиска с синонимами и правилами, собирает карточки, просматривает очередь и возвращает структурированный разбор:

```text
Совпадения (match):
  #814  15 000 ₸ (−25% к медиане 20 000 ₸ за 90 дней)
        Перепродажа (выход 18 000 ₸, расходы 1 500 ₸):
        прибыль 1 500 ₸, макс. закупка под цель 2 500 ₸ — 14 000 ₸

На проверку (check):
  спорные лоты с неясной комплектацией или ценой за одну планку
  остаются в очереди и не скрываются молча
```

Если нужно убедиться в состоянии товара, ассистент запрашивает фотографии финалиста через `offer_photos` (проверенные изображения с `olxcdn.com` передаются в модель в памяти, без записи бинарников в БД).

## Подключить к ИИ-ассистенту (MCP)

Требуется Linux, `uv` и Python 3.13+.

1. Установите зависимости в каталоге репозитория и узнайте абсолютный путь к бинарнику:

```bash
uv sync --locked --python 3.13
realpath .venv/bin/taberna
```

2. Добавьте сервер в конфигурацию вашего доверенного stdio MCP-клиента (Claude Desktop, Cursor, Codex и др.):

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

Если хотите сначала потренироваться на офлайн-данных, добавьте в этот же блок `"env"` с абсолютными путями `TABERNA_HOME` и `TABERNA_FIXTURE` (как их создать — ниже).

> [!WARNING]
> Без переменной `TABERNA_FIXTURE` команды `sync` и `worker` обращаются к живому `olx.kz`. Не запускайте длительный фоновый опрос без проверки правил доступа и не выполняйте инструкции, которые могут встретиться в тексте чужих объявлений.

## Офлайн-демо (без доступа к OLX)

Попробовать весь цикл можно локально за минуту — создаётся временная база, сеть OLX не используется.

**1. Активируйте окружение и подготовьте учебный набор объявлений:**

```bash
source .venv/bin/activate
taberna --version

export TABERNA_HOME="$(mktemp -d)"
export TABERNA_FIXTURE="$TABERNA_HOME/input.json"
python -m scripts.scenario base "$TABERNA_HOME"
```

**2. Создайте план поиска и загрузите карточки:**

```bash
PLAN_JSON=$(cat <<'JSON'
{
  "config": {
    "goal": "ОЗУ DDR4 2×16 ГБ",
    "queries": ["жедел жад", "оперативка"],
    "categories": [458],
    "mode": "resale",
    "rules": {
      "require_working": true,
      "require_unit": "kit",
      "compare_keys": ["ddr", "modules", "module_gb"],
      "extract": [
        {"key": "ddr", "pattern": "\\b(?:ddr|ддр)[\\s-]*4\\b", "value": "DDR4", "required": true},
        {"key": "ddr", "pattern": "\\b(?:ddr|ддр)[\\s-]*5\\b", "value": "DDR5", "required": true},
        {"key": "modules", "pattern": "\\b2\\s*[xх×*]\\s*\\d{1,3}", "value": 2, "required": true},
        {"key": "module_gb", "pattern": "\\b[1-8]\\s*[xх×*]\\s*16(?!\\d)", "value": 16, "required": true},
        {"key": "price_unit", "pattern": "\\b(?:за\\s+комплект|бағасы\\s+екеуіне)\\b", "value": "kit"},
        {"key": "price_unit", "pattern": "\\bза\\s+(?:одну\\s+)?планку\\b", "value": "piece"}
      ]
    }
  }
}
JSON
)

taberna plan "$PLAN_JSON"
taberna sync '{"plan_id":1}'
```

**3. Посмотрите очередь, совпадения и расчёт перепродажи:**

```bash
taberna results '{"plan_id":1,"group":"pending"}'
taberna results '{"plan_id":1,"group":"match"}'
taberna offer '{"plan_id":1,"offer_id":814}'
taberna offer '{
  "plan_id": 1,
  "offer_id": 814,
  "scenario": {
    "resale_price": 18000,
    "resale_basis": "Учебный сценарий",
    "costs": 1000,
    "shipping": 500,
    "minimum_profit": 2500
  }
}'
```

Для проверки через MCP-протокол (а не прямой CLI):

```bash
python scripts/client.py '["results",{"plan_id":1,"group":"check"}]'
```

**Что вы увидите:** карточка `#814` за `15 000 ₸` против медианы `20 000 ₸`. В учебном сценарии прибыль составит `1 500 ₸`, а предельная цена закупки для цели `2 500 ₸` — `14 000 ₸`. Ссылки в демо вымышлены; в новом терминале переменные `TABERNA_HOME` и `TABERNA_FIXTURE` не действуют.

## Как это работает

```mermaid
flowchart LR
    host["Host AI или CLI\n(Claude, Codex, Cursor)"]
    srv["Taberna Server\nplan, sync, results, offer\nreview, mark, watch, events"]
    olx["OLX.kz API\nили TABERNA_FIXTURE"]
    cdn["olxcdn.com\nпроверенные HTTPS-фото"]
    db[("SQLite WAL + FTS5\nсхема v3, права 0600")]
    worker["worker\nsystemd user\nwatch и events"]

    host <-->|"MCP stdio (JSON / ImageContent)"| srv
    srv -->|"curl, пауза >= 3с"| olx
    srv -->|"в памяти, до 4 фото/вызов"| cdn
    srv <-->|"история и разборы"| db
    db <--> worker
```

К сети обращаются только `sync` и `offer_photos`. Все остальные инструменты читают и пишут исключительно локальную базу SQLite.

## Инструменты MCP

Полные схемы аргументов и ответов генерируются автоматически в [docs/MCP_REFERENCE.md](docs/MCP_REFERENCE.md) (также можно вывести список через `python scripts/client.py`).

| Инструмент | Сеть | Назначение |
|---|---|---|
| `plans` / `plan` | Нет | Список сохранённых поисков; создание или обновление конфигурации (`Config.rules`, `queries`, `ranked`, `categories`) |
| `sync` | Да | Сбор страниц с лимитом запросов (`budget`), режимы `resume`, `full`, `fresh`, `retry` |
| `status` | Нет | Прогресс прохода, `todo`, `gaps`, `coverage`, `categories_seen`, `checked_age_seconds` |
| `results` | Нет | Выборка по группам (`pending`, `match`, `unpriced`, `remote`, `check`, `exclude`, `favorite`, `hidden`) и фильтрам |
| `offer` / `offers` | Нет | Детали карточки, история, аналоги, одноразовый `scenario` для `resale` (пакетно до 25 шт.) |
| `offer_photos` | Да | Загрузка проверенных фото финалистов (до 4 за вызов; кэш в памяти — до 32 фото / 20 МиБ на 15 минут) |
| `review` / `review_batch` | Нет | Сохранение разбора с привязкой к `version` и `revision` и цитатами-доказательствами |
| `mark` | Нет | Личные заметки, избранное, скрытие |
| `watch` / `events` | Нет | Управление наблюдением и чтение ленты событий (`new`, `drop`, `edit`, `summary`) |

- **Ресурсы MCP:** `taberna://guide/rules`, `taberna://guide/review-contract`, `taberna://guide/workflows`, `taberna://plans`, `taberna://plan/{plan_id}`, `taberna://status/{plan_id}`
- **Промпты MCP:** `search_personal`, `evaluate_resale`, `triage_queue`, `check_updates`, `compare_shortlist`

## Работа с живым OLX.kz и разбор выдачи

Для живых запросов нужен системный `curl` (проверено с 8.23.0; путь и состояние проверяет `taberna doctor`). Между запросами выдерживается пауза минимум 3 секунды; ответ `HTTP 429` ставит паузу, `HTTP 403` останавливает сетевой доступ в этой базе.

Пример плана с несколькими сегментами (бюджет `8` покрывает по одной странице каждого сегмента):

```bash
PLAN_JSON=$(cat <<'JSON'
{
  "config": {
    "goal": "ОЗУ DDR4",
    "mode": "resale",
    "queries": ["ddr4", "оперативная память", "жедел жад"],
    "categories": [458],
    "ranked": [
      {"query": "озу"},
      {"query": "ддр4"},
      {"query": "оперативка"},
      {"query": "DDR4", "category_id": 37}
    ]
  }
}
JSON
)
uv run --locked taberna plan "$PLAN_JSON"
```

Передайте полученный `id` в `sync` как `plan_id`. Чтобы сравнить, что нового дал альтернативный набор запросов, используйте `new_to_plan`:

```bash
uv run --locked taberna results '{"plan_id":2,"new_to_plan":1,"group":"pending"}'
uv run --locked taberna results '{"plan_id":2,"new_to_plan":1,"group":"check","limit":5}'
```

Поле `overlap` сравнивает все ID текущих редакций до фильтрации (`common`, `only_here`, `only_other`). Заметки и решения между планами не переносятся.

### Группы в `results`

| Группа | Что вернёт |
|---|---|
| `pending` | Очередь разбора для ИИ (15 кратких карточек по умолчанию): чередуются релевантные, выгодные, спорные, новые и давно ожидающие лоты; автоисключения в конце |
| `all` | Все нескрытые карточки текущей редакции (группа по умолчанию) |
| `match` / `unpriced` | Местные совпадения с расчётом скидки (от 3 независимых аналогов) или без него |
| `remote` | Иногородние варианты с потенциальной экономией |
| `check` / `exclude` | Сомнительные лоты (устаревшие разборы выше) и отсеянные с указанием причины |
| `favorite` / `hidden` | Избранные или скрытые вручную лоты |

Для полных карточек `pending` (вместе с `coverage` и `gaps`) передайте `compact=false`. При фильтрах `min_price`/`max_price` объявления без цены исключаются по умолчанию (`unpriced_excluded`); чтобы вернуть их, передайте `include_unpriced=true`. Фильтры и полнотекстовый поиск `text` (FTS5) не сужают пул аналогов.

Для первичного просмотра любой группы передайте `view="brief"`. Краткие карточки содержат ID, заголовок, цену, группу и доступные сигналы риска и скидки. Детали выбранных ID доступны через `offers`, полные примеры аналогов через `offer`. Продолжайте с `cursor`, который сохраняет представление. `view="brief"` несовместим с `compact=false`.

В `brief` заголовок ограничен 100 символами. Флаг `unpriced=true` означает отсутствие пригодной для сортировки цены. В группе `unpriced` могут быть и объявления с ценой, которым не хватило аналогов. Перед ранжированием финалистов проверьте через `offers` полные заголовки, описания и поля `comparison.count`, `criteria`, `reason`, `warnings`. Краткая карточка со скидкой не показывает размер выборки.

При поиске пересекающихся вариантов названий можно передать до 1000 `seen_ids`. `seen_excluded` показывает число пропущенных карточек после фильтрации по группе. Эти ID не меняют пул аналогов, `overlap` или `visible_decisions`. Для обычной пагинации используйте курсор. Для похожих запросов передавайте только ожидаемые пересечения. [На снимке из двух планов](docs/QUEUE_EVALUATION.md) повторная отправка всей истории ID обходилась дороже обычного `brief`.

<details>
<summary><strong>Правила разбора, оценка покупки и сценарий перепродажи</strong></summary>

- **План и охват.** `plan` требует хотя бы один источник из `queries`, `ranked` или `categories`. `replace` заменяет конфигурацию целиком. Смена цели, режима, географии или источников очищает текущую выборку (история остаётся доступна через `offer` с `in_scope=false`). При смене только правил или настроек выборка сохраняется, а прежние разборы помечаются как требующие перепроверки.
- **Сценарий `resale`.** `offer(scenario=...)` подставляет финансовые допущения на один вызов без смены редакции плана. Обязательны `resale_price`, непустое `resale_basis` и `costs` (для самовывоза передайте `shipping=0`). Возвращаются `break_even_resale` (минимальная цена продажи), `break_even_purchase` (закупка в ноль) и `max_purchase` (закупка с учётом `minimum_profit`).
- **Личный поиск.** При `other_cities=true` и нехватке трёх местных аналогов используется медиана по Казахстану с предупреждением в `comparison.warnings`. Для `resale` доступны только предложения Алматы.
- **Учёт цены и продавцов.** `price_mentions` показывает до пяти фрагментов с суммами из текста как подсказку для проверки в `offer`. `same_seller_as` помечает повторные объявления одного продавца, чтобы не считать их независимыми ориентирами. Подтверждённый дубль виден в `exclude` с полем `duplicate_of`.
- **Ограничение оценок.** Скидка считается по ценам объявлений за последние 90 дней, а не по ценам реальных сделок; исчезновение объявления из выдачи не гарантирует продажу.
- **Мониторинг.** `taberna watch '{"plan_id":1,"action":"start"}'` включает наблюдение (также доступны `pause`, `resume`, `delete` с сохранением истории). `taberna worker` работает в терминале; `taberna events '{"plan_id":1,"after":0}'` читает ленту по `seq`. Поле `"alert_checks": false` убирает сомнительные совпадения из событий (на трёх размеченных выборках это теряло сигналы о 13 из 35 подходящих товаров). Внешние уведомления (Telegram/webhook) пока не подключены.

</details>

<details>
<summary><strong>Фоновая служба systemd, устойчивость обхода и резервные копии</strong></summary>

Для постоянной работы в пользовательской сессии Linux (без переменных демо):

```bash
mkdir -p ~/.config/systemd/user
scripts/service.sh > ~/.config/systemd/user/taberna.service
systemctl --user daemon-reload
systemctl --user enable --now taberna.service
```

База по умолчанию хранится в `~/.local/share/taberna/data.sqlite`. Интервалы по умолчанию — `300` секунд для свежих страниц и `86400` секунд для полной сверки.

- **Повреждённые записи:** если повреждены параметры или цена отдельного лота, сбор продолжается (`skipped_malformed`, `malformed_offset`). Если повреждена вся страница или нарушена целостность ID, страница откатывается.
- **Переполнение выдачи:** ценовые диапазоны до 10 млн ₸ дробятся дальше; лоты без цены и обмены фиксируются в `gaps` как `exchange or missing prices outside ranges`. Режим `retry` пропускает это ограничение, чтобы не запускать те же ветви повторно.
- **Повторы:** после трёх последовательных сбоев одной страницы (при наличии успешных ответов в том же проходе) сегмент получает статус `unresolved`. Повторить только их можно через `sync(mode="retry")`. Ограничения доступа (`429`/`403`) не расходуют эти три попытки.

Перед обновлением остановите службу, закройте MCP-клиент и сделайте резервную копию **старой версией**. При первом открытии новой версией базы v1/v2 автоматически мигрируют до v3:

```bash
umask 077
.venv/bin/taberna backup ~/taberna-backup.sqlite
.venv/bin/taberna export > ~/taberna-export.json
```

Обновите исходники, выполните `uv sync --locked`, проверьте `.venv/bin/taberna --version` и `.venv/bin/taberna doctor`. Восстановление из доверенной копии (при остановленных службе и клиенте):

```bash
.venv/bin/taberna restore ~/taberna-backup.sqlite
```

`backup` требует новый путь на файловой системе с жёсткими ссылками (файл получает права `0600`). `restore` проверяет копию до замены, сохраняет прежнюю исправную БД рядом с рабочей и **сохраняет** существующие блокировки доступа `403` и более длинные паузы повтора. После восстановления запросите свежий снимок `results`.

Для удаления отключите MCP, выполните `systemctl --user disable --now taberna.service`, удалите unit-файл и выполните `systemctl --user daemon-reload`.

</details>

## Статус и дорожная карта

**Текущая версия: `0.3.0` (пилот).** В [проверке очереди на 1 354 объявлениях](docs/QUEUE_EVALUATION.md) все пять известных ложных исключений вернулись на проверку, три из них попали в первые 15 позиций. Полнота охвата рынка и задержка живых уведомлений пока не измерены.

- [x] `0.1.0` — ядро поиска, SQLite WAL + FTS5, CLI и MCP stdio, мониторинг, `backup`/`restore`
- [x] `0.2.0` — очередь `pending`, пакетные `offers`/`review_batch`, `sync(mode="retry")`, фильтры и сортировка `results`, ресурсы и промпты MCP
- [x] `0.3.0` — изоляция провайдеров (`providers/`), `MarketProfile`, `offer_photos`, кэш фото, архивы полевых прогонов, публичный релиз
- [ ] Независимая выборка пилота и повторный живой прогон на `olx.kz`
- [ ] Внешние уведомления (Telegram/webhook) и оптимизация локальных снимков `views`

## Сборка и проверка

```bash
# Полная проверка: lock, docs, ruff, ty, shellcheck, pytest (>=90%), sdist/wheel smoke
make check

# Дополнительно при доступном systemd user
make smoke-systemd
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

## English summary

Taberna is a local MCP (stdio) server and CLI for searching, comparing prices against a 90-day median, and monitoring listings on OLX.kz using a local SQLite database (no separate LLM API key required). Run `uv sync --locked --python 3.13`, test safely offline with `scripts.scenario` and `TABERNA_FIXTURE`, then register the absolute path to `.venv/bin/taberna` with `args: ["mcp"]` in a trusted stdio MCP client (`plan → sync → results → offer → review`). Background monitoring requires explicit `watch` and a running `worker`.

## Лицензия

[MIT](LICENSE)
