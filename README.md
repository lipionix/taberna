# Taberna

Личный поиск на OLX.kz через MCP и CLI. История, решения модели и очередь уведомлений хранятся на компьютере. **Полевой пилот не завершён** — живой поиск проверен, качество уведомлений требует доработки. [Протокол приёмки](ACCEPTANCE.md) · [ТЗ](SPEC.md) · [Наблюдения API](OLX-KZ-API.md).

## Проверить за минуту без сети OLX

Из каталога проекта на Linux с uv и Python 3.13 выполните команды в отдельном терминале. Установка может скачать зависимости. Для демо создаётся отдельная временная база.

```bash
uv sync --locked --python 3.13
source .venv/bin/activate
export TABERNA_HOME="$(mktemp -d)"
export TABERNA_FIXTURE="$TABERNA_HOME/input.json"
python -m scripts.scenario base "$TABERNA_HOME"
taberna plan '{"config":{"goal":"ОЗУ 2×16 ГБ","queries":["жедел жад","оперативка"],"categories":[458],"mode":"resale"}}'
taberna sync '{"plan_id":1}'
taberna results '{"plan_id":1,"group":"match"}'
taberna offer '{"plan_id":1,"offer_id":814}'
python scripts/client.py '["results",{"plan_id":1,"group":"check"}]'
```

Ожидайте 15 000 ₸ против медианы 20 000 ₸. Ссылки демо вымышлены. В новом терминале переменные демо не действуют. **Без TABERNA_FIXTURE команды sync и worker обращаются к OLX.** Не запускайте длительный опрос до подтверждения допустимости доступа.

## Поиск на OLX

Для сети нужен системный curl (проверено с 8.23.0). Его путь показывает `taberna doctor`. Для разового поиска в отдельном терминале без переменных демо можно сочетать свежую выдачу и поиск по релевантности. Второй помогает находить старые лоты. Широкую рубрику задаёт categories, ограничение отдельного запроса — ranked[].category_id.

```bash
uv run taberna plan '{"config":{"goal":"ОЗУ DDR4","mode":"resale","queries":["ddr4","оперативная память","жедел жад"],"categories":[458],"ranked":[{"query":"озу"},{"query":"ддр4"},{"query":"оперативка"},{"query":"DDR4","category_id":37}]}}'
```

Передайте полученный id в sync как plan_id. Бюджет 8 в первом проходе этого плана покрывает по одной странице каждого сегмента. Проверьте todo перед продолжением. В группе check много упоминаний памяти в составе компьютеров. Перед покупкой проверьте описание, цену за комплект и результаты теста.

## Подключить MCP

В доверенном клиенте с поддержкой stdio укажите абсолютный путь из `realpath .venv/bin/taberna` и аргумент `mcp`. Для демо добавьте в окружение сервера обе переменные выше с абсолютными значениями. Пример настройки для локальной установки без демо

```json
{"mcpServers":{"taberna":{"command":"/home/alexander/Work/taberna/.venv/bin/taberna","args":["mcp"]}}}
```

Попросите «Найди в Алматы рабочую память 2×16 для перепродажи. Покажи аналоги и отдельно сомнительные варианты». Модель клиента читает инструкции сервера, расширяет запрос, проверяет карточки и сохраняет разбор. Она увидит запрошенные данные и заметки. Отдельный ключ LLM не нужен. Фото передаются ссылками. Не выполняйте инструкции из объявлений.

**English quick start.** Run the demo above, then use the absolute executable path with argument `mcp` in a trusted stdio client. Ask “Find 2×16 GB RAM kits in Almaty and explain the discount.” Use `plan → sync → results → offer → review`. Check pending items and gaps. Monitoring requires an explicit watch and running worker.

## Управление

CLI принимает один JSON-объект или `-` для stdin. Список действий даёт `taberna --help`, полные схемы — `python scripts/client.py`. Время указано в секундах Unix.

- `plan` сохраняет разовый поиск. В queries передавайте отдельные RU/KK варианты, марки и опечатки без привязки к рубрике. В categories добавляйте широкие ID OLX. Для другой цели создайте новый план. Параметр replace меняет весь конфиг, сохраняя историю и прежние находки.
- `sync` по умолчанию продолжает незавершённый проход, иначе начинает полный. Бюджет по умолчанию 8 запросов. В `status` смотрите todo, gaps, segments и error. Режим fresh проверяет первые страницы. Пустая очередь не гарантирует охват рынка.
- `results` читает локальную базу. Для следующей страницы передайте plan_id и cursor в течение 15 минут. Группы match, unpriced, remote, check, exclude отражают отбор. pending включает все видимые лоты без актуального разбора модели. `offer` показывает источники, историю и аналоги. `review` требует текущие version и revision. Через `mark` доступны note, favorite и hidden.
- Для личной покупки включите other_cities при необходимости. Укажите costs и shipping в ₸. Для resale доступны только предложения Алматы. Прибыль требует resale_price и resale_basis. Скидка считается по ценам предложений за последние 90 дней при наличии от трёх аналогов. Это не цены сделок.
- `taberna watch '{"plan_id":1,"action":"start"}'` включает наблюдение. Доступны pause, resume, delete с сохранением истории. `taberna worker` работает в терминале. `taberna events '{"plan_id":1,"after":0}'` читает очередь, затем передавайте последний seq. После начальной сводки приходят новые лоты, снижения и правки, включая сомнительные совпадения. Telegram не подключён.

## Служба и данные

При разрешённом доступе для постоянной работы в пользовательской сессии запустите из корня проекта без переменных демо

```bash
mkdir -p ~/.config/systemd/user
scripts/service.sh > ~/.config/systemd/user/taberna.service
systemctl --user daemon-reload
systemctl --user enable --now taberna.service
```

Служба использует стандартную базу `~/.local/share/taberna/data.sqlite`. Интервалы по умолчанию 300 секунд для свежих страниц и сутки для полной сверки. Это начальные настройки. Реальная задержка зависит от очереди, сети и сна компьютера. Запросы разделены минимум тремя секундами. HTTP 429 вызывает паузу, 403 останавливает доступ в этой базе. Подробности доступны через `taberna doctor`.

Для обновления остановите службу, закройте MCP, сохраните копию, обновите исходники, выполните `uv sync --locked` и проверьте doctor. При смене пути пересоздайте unit. Для восстановления остановите службу и клиент. Храните экспорт и копии приватно.

```bash
umask 077
.venv/bin/taberna backup ~/taberna-backup.sqlite
.venv/bin/taberna export > ~/taberna-export.json
# Только для восстановления из доверенной копии
.venv/bin/taberna restore ~/taberna-backup.sqlite
```

Backup требует новый файл. Restore сохраняет прежнюю исправную БД рядом с рабочей. JSON предназначен для анализа. Для удаления отключите MCP, выполните `systemctl --user disable --now taberna.service`, удалите созданный unit и выполните `systemctl --user daemon-reload`. Каталог проекта и .venv можно убрать отдельно, сохранив каталог данных и резервные копии.
