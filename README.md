<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.jpg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner.jpg">
  <img src="docs/assets/banner.jpg" alt="Taberna — локальный поиск и оценка цен на OLX.kz через MCP и CLI" width="100%">
</picture>

<p>
  <strong>Минималистичный локальный поиск и оценка цен на OLX.kz в SQLite + FTS5.</strong><br>
  Работает через MCP-клиент (Claude, Codex, Cursor) или CLI без отдельного ключа LLM.
</p>

</div>

---

## Зачем Taberna

Ручной поиск на OLX.kz по одной формулировке пропускает лоты с опечатками и разными языками, не помнит прошлых цен и не показывает медиану рынка. Taberna собирает объявления в локальный SQLite + FTS5, считает скоупленную 90-дневную медиану по независимым продавцам, хранит историю цен, умеет проверять актуальность лотов и отдаёт фото финалистов в ИИ-ассистент через MCP.

## Установка и подключение MCP

Требуется Linux, `uv`, Python 3.13+ и системный `curl >= 7.83` (для живых запросов).

```bash
uv sync --locked --python 3.13
realpath .venv/bin/taberna
```

Добавьте сервер в конфигурацию вашего stdio MCP-клиента:

```json
{
  "mcpServers": {
    "taberna": {
      "command": "/path/to/taberna/.venv/bin/taberna",
      "args": ["mcp"]
    }
  }
}
```

## Инструменты (8 штук)

К сети обращаются только `sync` и `photos`. Остальные работают локально по SQLite (0 HTTP).

| Инструмент | Сеть | Назначение |
|---|---|---|
| `plans` | Нет | Список сохранённых поисков, счётчики и прогресс синка |
| `plan` | Нет | Создать или обновить план (`goal`, `queries`, `categories`, `city_id`/`region_id`/`district_id`/`distance`, `other_cities`) |
| `delete_plan` | Нет | Удалить план, его разметку и осиротевшие объявления (`destructive_hint=true`) |
| `sync` | Да | Догрузить до `budget` страниц OLX.kz или проверить актуальность `verify_ids` (`GET /offers/{id}/`) |
| `search` | Нет | Поиск и фильтрация в SQLite/FTS5 (`query`/`queries`, KZT-цены, город, категория, `decision`, `sort`, `limit`/`offset`) + скоупленная медиана |
| `offers` | Нет | Карточки (1–25 шт.): описание (с лимитом длины), `params`, история цен, аналоги и расчёт перепродажи с ROI/маржой |
| `photos` | Да | Загрузить до 4 проверенных фото с `apollo.olxcdn.com` в память (`ImageContent` в MCP, `--save-dir` в CLI) |
| `review` | Нет | Пакетно сохранить решения (`match`/`check`/`exclude`/`pending`), заметки, избранное, скрытие, `unit`, `duplicate_of` |

## CLI

Все 8 инструментов доступны напрямую из терминала, плюс `mcp`, `doctor`, `unblock`, `watch` и `backup`:

```bash
taberna doctor
taberna plan '{"goal":"ОЗУ DDR4 2x16","queries":["ddr4 32","оперативка ddr4"],"categories":[458],"city_id":1}'
taberna sync '{"plan_id":1,"budget":10}'
taberna sync '{"plan_id":1,"verify_ids":[101,102]}'
taberna search '{"plan_id":1,"city":"алматы","sort":"price_asc","limit":15}'
taberna offers '{"plan_id":1,"offer_ids":[101],"resale_price":20000,"costs":1000}'
taberna photos '{"plan_id":1,"offer_id":101}' --save-dir ./photos
taberna watch '{"plan_id":1,"interval":300,"budget":5}'
taberna unblock
taberna backup ~/taberna-backup.sqlite
```

Для офлайн-проверок задайте `TABERNA_HOME` (временная папка) и `TABERNA_FIXTURE` (путь к JSON-фикстуре).

## Разработка

```bash
make check   # ruff + ty + pytest
```

Документация: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/OLX-KZ-API.md](docs/OLX-KZ-API.md) · [CHANGELOG.md](CHANGELOG.md).

## Лицензия

[MIT](LICENSE)
