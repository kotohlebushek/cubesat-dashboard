# cubesat-dashboard

Веб-дашборд телеметрии CubeSat XXV (FastAPI + Jinja2) в стиле составного
дашборда Grafana (как `dashboard.sonik.space/d/mnIYz5ZYs/geoskan-2-rs92s2`).
Данные читаются из того же SQLite-архива (`telemetry.db`, таблица `packet`),
который ведёт консольный декодер (`decoder.py`).

## Составные панели (аналоги Grafana)

| Панель Grafana        | Реализация на дашборде                                             |
|-----------------------|--------------------------------------------------------------------|
| Row                   | секции «Обзор», «Температуры», «Timeseries», «BarGauge», «Table», «Hexdump» |
| Stat                  | счётчики пакетов, алармы перегрева/переохлаждения, T1–T6 с thresholds (−10 / 25 / 40 °C) |
| Gauge                 | состояние двигателя (смещение 28): НОРМА / ПЕРЕГРЕВ / ПЕРЕООХЛАЖДЕНИЕ |
| Timeseries            | динамика температур и проб барабанов по времени приёма (Plotly)    |
| BarGauge              | прогресс сборки изображений (уникальные фрагменты / всего)         |
| Table                 | журнал пакетов со статусными бейджами и ссылкой на разбор кадра    |
| Text/Hexdump          | побайтовый дамп 72-байтного кадра с подсветкой полей спецификации XXV |
| Dashboard time picker | селектор интервала (15 мин … 24 часа / всё) + фильтр по типу пакета |
| Auto-refresh          | `<meta http-equiv="refresh">`, интервал — переменная окружения      |

## Структура проекта

```
app.py               # FastAPI: маршруты /, /data.json, /ingest; рендер панелей (Plotly → HTML)
dashboard_data.py    # слой данных: агрегаты панелей поверх SQLite-архива декодера
decoder.py           # декодер кадров + модель БД (peewee), переиспользуется как библиотека
seed_data.py         # генератор демонстрационных кадров (XXV-01/02/03)
templates/dashboard.html
static/dashboard.css # тема Grafana Dark
static/plotly.min.js # локальная копия plotly (без CDN)
requirements.txt
```

## Запуск

```bash
pip install -r requirements.txt

# 1. наполнить архив демо-данными (последние 120 минут) — опционально
python seed_data.py 120

# 2. запустить дашборд
uvicorn app:app --host 0.0.0.0 --port 8000
# или: python app.py
```

Открыть http://localhost:8000

Переменные окружения:
* `TELEMETRY_DB` — путь к базе (по умолчанию `telemetry.db`);
* `DASHBOARD_REFRESH` — период автообновления в секундах (по умолчанию 5).

## Приём новых кадров

* через форму «Приём нового кадра» на дашборде (HEX → декодирование → SQLite);
* или консольным декодером:
  `python decoder.py decode --hex "..." --yes` — после этого страница обновится сама.

## JSON-API

`GET /data.json?minutes=60&type=XXV-01` — все данные панелей в виде JSON
(аналог `api/ds/query` в Grafana), удобно для внешних интеграций.

