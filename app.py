#!/usr/bin/env python3
"""Веб-дашборд телеметрии CubeSat XXV (FastAPI + Jinja2).

Визуальная модель повторяет составные панели Grafana: строки row-панелей,
Stat/Gauge-плитки, Timeseries, BarGauge, Table с раскраской по порогам и
Hexdump-разбор кадра. Данные читаются из SQLite-архива, который ведёт
decoder.py (таблица packet).

Запуск:
    uvicorn app:app --reload            # или: python app.py
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import plotly.graph_objects as go
from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from dashboard_data import (
    build_hexdump,
    build_images,
    build_stats,
    build_table,
    build_timeseries,
    fetch_packets,
    ingest_hex,
)

BASE_DIR = Path(__file__).parent

DATABASE_PATH = Path(os.environ.get("TELEMETRY_DB", "telemetry.db"))
REFRESH_SECONDS = int(os.environ.get("DASHBOARD_REFRESH", "5"))


def load_packets(minutes: int | None, packet_type: str | None) -> list[dict[str, Any]]:
    """Читает пакеты из SQLite-архива декодера (таблица packet)."""
    return fetch_packets(DATABASE_PATH, minutes=minutes, packet_type=packet_type)


app = FastAPI(title="CubeSat XXV Telemetry Dashboard")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

PLOTLY_TEMPLATE = "plotly_dark"
PAPER_BG = "#1a1c20"
PLOT_BG = "#1a1c20"
GRID_COLOR = "#2d3139"


def _base_layout(height: int = 340) -> go.Layout:
    """Общая тёмная тема графиков в духе Grafana Dark."""
    return go.Layout(
        template=PLOTLY_TEMPLATE,
        height=height,
        margin=dict(l=55, r=15, t=25, b=40),
        paper_bgcolor=PAPER_BG,
        plot_bgcolor=PLOT_BG,
        font=dict(color="#d1d5da", size=12),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, bgcolor="rgba(0,0,0,0)"),
        xaxis=dict(gridcolor=GRID_COLOR, zeroline=False),
        yaxis=dict(gridcolor=GRID_COLOR, zeroline=False),
        hovermode="x unified",
    )


def _slug(text: str) -> str:
    """Стабильный ASCII-идентификатор из русского заголовка (для div_id графика)."""
    TRANSLIT = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
        "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
        "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
        "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    }
    latin = "".join(TRANSLIT.get(ch, ch) for ch in text.lower())
    cleaned = "".join(ch if ch.isalnum() else "-" for ch in latin)
    return re.sub(r"-+", "-", cleaned).strip("-")


def chart_payload(figure: "go.Figure", div_id: str) -> dict[str, Any]:
    """Данные графика Plotly в JSON-виде для клиента (static/dashboard.js).

    Клиент рисует график стабильным Plotly.newPlot/Plotly.react в контейнере с этим
    div_id; сервер больше не отдаёт инлайновые <script>/<template> с графиками —
    при автообновлении DOM-контейнеры графиков вообще не заменяются, поэтому
    графики не могут «пропасть».
    """
    spec = json.loads(figure.to_json())
    return {
        "id": div_id,
        "data": spec.get("data", []),
        "layout": spec.get("layout", {}),
        "config": {"responsive": True},
    }


def build_timeseries_figure(
    series_list: list[dict],
    ytitle: str,
    only_names: set[str] | None = None,
    value_suffix: str = "",
) -> "go.Figure":
    """Timeseries-панель (Grafana): линии по времени приёма + легенда с текущими значениями.

    only_names — если задано, в график попадают только ряды с такими именами
    (например, лишь T1–T6 без средней, когда средняя выведена отдельной панелью).
    """
    figure = go.Figure(layout=_base_layout())
    for series in series_list:
        if only_names is not None and series["name"] not in only_names:
            continue
        points = series["points"]
        if not points:
            continue
        last_value = points[-1]["y"]
        figure.add_trace(
            go.Scatter(
                x=[p["x"] for p in points],
                y=[p["y"] for p in points],
                name=f'{series["name"]} &nbsp;<b>{last_value}{value_suffix}</b>',
                mode="lines+markers",
                line=dict(color=series["color"], width=2),
                marker=dict(size=5, color=series["color"]),
            )
        )
    figure.update_yaxes(title_text=ytitle)
    figure.update_xaxes(title_text="Время приёма (UTC)", type="date", tickformat="%H:%M:%S")
    return figure


def timeseries_chart_payload(
    series_list: list[dict],
    ytitle: str,
    only_names: set[str] | None = None,
    value_suffix: str = "",
) -> dict[str, Any]:
    return chart_payload(build_timeseries_figure(series_list, ytitle, only_names, value_suffix),
                         "ts-" + _slug(ytitle))


def build_bargauge_figure(images: list[dict]) -> "go.Figure":
    """BarGauge-панель (Grafana): прогресс сборки каждого изображения в процентах."""
    figure = go.Figure(layout=_base_layout(height=max(220, 70 * len(images) + 90)))
    if images:
        figure.add_trace(
            go.Bar(
                y=[f'Изображение #{item["image_id"]}' for item in images][::-1],
                x=[item["percent"] for item in images][::-1],
                orientation="h",
                customdata=[[item["received"], item["total"]] for item in images][::-1],
                hovertemplate="%{y}: %{x:.1f}% (%{customdata[0]}/%{customdata[1]} фрагментов)<extra></extra>",
                marker=dict(
                    color=[item["percent"] for item in images][::-1],
                    colorscale=[[0.0, "#f2495c"], [0.6, "#ffcb57"], [1.0, "#73bf69"]],
                    cmin=0,
                    cmax=100,
                    showscale=False,
                ),
                texttemplate="%{x:.1f}%",
                textposition="outside",
            )
        )
        figure.update_xaxes(range=[0, 110], title_text="Собрано, %", gridcolor=GRID_COLOR)
        figure.update_yaxes(gridcolor="rgba(0,0,0,0)")
    figure.update_layout(bargap=0.35)
    return figure


def bargauge_chart_payload(images: list[dict]) -> dict[str, Any]:
    return chart_payload(build_bargauge_figure(images), "image-bargauge")


def engine_state_payload(stats: dict) -> dict[str, Any]:
    """Плитка состояния двигателя (для серверного HTML и для JSON-API — один источник)."""
    if stats.get("engine_overheat"):
        cls, label = "status-bad", "перегрев"
    elif stats.get("engine_undercool"):
        cls, label = "status-warn", "переохлаждение"
    else:
        cls, label = "status-ok", "в норме"
    state = stats.get("engine_state")
    return {"cls": cls, "label": label, "state_hex": f"0x{state:02X}" if isinstance(state, int) else None}


def build_avg_temperature_figure(timeseries: dict) -> "go.Figure":
    """График среднеарифметической температуры по сеансу (аналог прежней панели двигателя)."""
    series = timeseries.get("avgTempSeries") or {}
    points = series.get("points") or []
    figure = go.Figure(layout=_base_layout(height=300))
    if points:
        last_value = points[-1]["y"]
        figure.add_trace(
            go.Scatter(
                x=[p["x"] for p in points],
                y=[p["y"] for p in points],
                name=f'Средняя &nbsp;<b>{last_value} °C</b>',
                mode="lines+markers",
                line=dict(color=series["color"], width=2, shape="spline", smoothing=0.3),
                marker=dict(size=6, color=series["color"]),
                fill="tozeroy",
                fillcolor="rgba(115, 191, 105, 0.12)",
                hovertemplate="%{y:.1f} °C<extra>Средняя</extra>",
            )
        )
    else:
        figure.add_annotation(text="Нет научных пакетов в выборке", showarrow=False, font=dict(color="#8d9aa4"))
    figure.update_yaxes(title_text="Температура, °C", gridcolor=GRID_COLOR, zeroline=False, rangemode="tozero")
    figure.update_xaxes(title_text="Время приёма (UTC)", type="date", tickformat="%H:%M", gridcolor=GRID_COLOR)
    figure.update_layout(hovermode="x unified")
    return figure


def avg_temperature_chart_payload(timeseries: dict) -> dict[str, Any]:
    return chart_payload(build_avg_temperature_figure(timeseries), "avg-temp")


def avg_temp_tile_payload(timeseries: dict) -> dict[str, Any]:
    """Мини-плитка средней температуры для обзора сеанса: число + спарклайн (данные для JS)."""
    series = timeseries.get("avgTempSeries") or {}
    points = series.get("points") or []
    if not points:
        return {"empty": True}
    ys = [p["y"] for p in points]
    min_y, max_y = min(ys), max(ys)
    span = (max_y - min_y) or 1.0
    values = [round((y - min_y) / span, 4) for y in ys]
    last_value = points[-1]["y"]
    cls = "status-ok" if isinstance(last_value, (int, float)) and last_value >= 0 else "status-info"
    return {
        "empty": False,
        "value": last_value,
        "cls": cls,
        "color": series.get("color", "#73bf69"),
        "spark": values,
    }


def build_temperatures_figure(timeseries: dict) -> "go.Figure":
    """Сглаженная кривая температур T1–T6 по последнему сеансу (для строки обзора)."""
    series_list = timeseries.get("tempSeries") or []
    figure = go.Figure(layout=_base_layout(height=300))
    has_points = False
    for series in series_list:
        points = series["points"]
        if not points:
            continue
        has_points = True
        last_value = points[-1]["y"]
        value_text = f"{last_value:+d} °C" if isinstance(last_value, int) else f"{last_value} °C"
        figure.add_trace(
            go.Scatter(
                x=[p["x"] for p in points],
                y=[p["y"] for p in points],
                name=f'{series["name"]} &nbsp;<b>{value_text}</b>',
                mode="lines",
                line=dict(color=series["color"], width=2, shape="spline", smoothing=0.3),
                hovertemplate="%{y} °C<extra>" + series["name"] + "</extra>",
            )
        )
    figure.update_yaxes(title_text="Температура, °C", gridcolor=GRID_COLOR, zeroline=False)
    figure.update_xaxes(title_text="Время приёма (UTC)", type="date", tickformat="%H:%M", gridcolor=GRID_COLOR)
    figure.update_layout(showlegend=has_points, hovermode="x unified")
    return figure


def temperatures_chart_payload(timeseries: dict) -> dict[str, Any]:
    return chart_payload(build_temperatures_figure(timeseries), "temps-overview")


def _collect_dashboard_data(minutes: int | None, packet_type: str | None, selected_id: int | None) -> dict[str, Any]:
    """Единый источник данных дашборда: используется и для серверного HTML, и для JSON-API."""
    packets = load_packets(minutes, packet_type)
    stats = build_stats(packets)
    timeseries = build_timeseries(packets)
    images = build_images(packets)
    table_rows = build_table(packets)

    selected = None
    if selected_id is not None:
        selected = next((p for p in packets if p.get("record_id") == selected_id), None)
    if selected is None and packets:
        selected = packets[-1]
    hexdump = build_hexdump(selected) if selected else None

    return {
        "packets": packets,
        "stats": stats,
        "timeseries": timeseries,
        "images": images,
        "table_rows": table_rows,
        "selected": selected,
        "hexdump": hexdump,
    }


def dashboard_context(
    request: Request,
    minutes: int | None = None,
    packet_type: str | None = None,
    selected_id: int | None = None,
) -> dict[str, Any]:
    data = _collect_dashboard_data(minutes, packet_type, selected_id)

    charts = {
        "temps": timeseries_chart_payload(
            data["timeseries"]["tempSeries"], "Температура, °C",
            only_names={"T1", "T2", "T3", "T4", "T5", "T6"}, value_suffix=" °C",
        ),
        "drums": timeseries_chart_payload(data["timeseries"]["drumSeries"], "Пробы барабанов, отсчёты"),
        "images": bargauge_chart_payload(data["images"]),
        "engine_state": engine_state_payload(data["stats"]),
        "avg_temp": avg_temperature_chart_payload(data["timeseries"]),
        "avg_temp_tile": avg_temp_tile_payload(data["timeseries"]),
        "temps_overview": temperatures_chart_payload(data["timeseries"]),
    }

    return {
        "request": request,
        "refresh_seconds": REFRESH_SECONDS,
        "minutes": minutes if minutes is not None else 0,
        "packet_type": packet_type or "",
        "stats": data["stats"],
        "timeseries": data["timeseries"],
        "images": data["images"],
        "table_rows": data["table_rows"],
        "selected": data["selected"],
        "hexdump": data["hexdump"],
        "charts": charts,
    }


@app.get("/", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    minutes: int = Query(0, ge=0, description="Интервал времени в минутах (0 = всё)"),
    type: str = Query("", description="Фильтр по типу пакета"),
    packet: int | None = Query(None, description="ID записи для hexdump-панели"),
    error: str = Query("", description="Сообщение об ошибке приёма кадра"),
):
    return render_dashboard(request, minutes=minutes, type_=type, packet=packet, error=error)


def _normalize_params(minutes: Any = 0, type_: Any = "", packet: Any = None) -> tuple[int, str, int | None]:
    """Приводит параметры из query-строки (всегда строки) к типам в API дашборда."""
    try:
        minutes_int = int(minutes or 0)
    except (TypeError, ValueError):
        minutes_int = 0
    if isinstance(packet, str) and packet.isdigit():
        packet_int: int | None = int(packet)
    elif isinstance(packet, int):
        packet_int = packet
    else:
        packet_int = None
    return minutes_int, ("" if type_ is None else str(type_)), packet_int


def render_dashboard(
    request: Request,
    minutes: Any = 0,
    type_: Any = "",
    packet: Any = None,
    error: Any = "",
) -> HTMLResponse:
    """Рендер полной страницы дашборда.

    Частичное обновление UI больше НЕ передаётся как HTML через параметры запроса:
    страница раз в REFRESH секунд опрашивает JSON-эндпоинт /api/dashboard и сама
    перерисовывает панели и графики на клиенте (см. static/dashboard.js).
    """
    minutes, type_, packet = _normalize_params(minutes, type_, packet)
    data = _collect_dashboard_data(minutes if minutes else None, type_ or None, packet)
    payload = _dashboard_payload(minutes, type_, packet)
    context = {
        "request": request,
        "refresh_seconds": REFRESH_SECONDS,
        "minutes": minutes,
        "packet_type": type_,
        "stats": data["stats"],
        "timeseries": data["timeseries"],
        "images": data["images"],
        "selected": data["selected"],
        "hexdump": data["hexdump"],
        "ingest_error": "" if error is None else str(error),
        # Клиентское состояние для static/dashboard.js: те же данные, что отдаёт /api/dashboard.
        "dashboard_state": payload,
    }
    return templates.TemplateResponse(request, "dashboard.html", context)


def _dashboard_payload(minutes: int, type_: str, packet: int | None) -> dict[str, Any]:
    """Собирает данные дашборда в виде JSON-структуры (без HTML графиков)."""
    data = _collect_dashboard_data(minutes if minutes else None, type_ or None, packet)
    stats, timeseries, images, table_rows, selected, hexdump = (
        data["stats"], data["timeseries"], data["images"], data["table_rows"], data["selected"], data["hexdump"]
    )

    charts = {
        "temps": timeseries_chart_payload(timeseries["tempSeries"], "Температура, °C",
                                          only_names={"T1", "T2", "T3", "T4", "T5", "T6"}, value_suffix=" °C"),
        "drums": timeseries_chart_payload(timeseries["drumSeries"], "Пробы барабанов, отсчёты"),
        "images": bargauge_chart_payload(images),
        "avg_temp": avg_temperature_chart_payload(timeseries),
        "temps_overview": temperatures_chart_payload(timeseries),
        "engine_state": engine_state_payload(stats),
        "avg_temp_tile": avg_temp_tile_payload(timeseries),
    }

    # Полный HTML «Журнала пакетов» — генерируется тем же Jinja-шаблоном, что и при
    # серверном рендере; JS заменяет им только <section id="log-section">, поэтому
    # графики (находящиеся вне этого блока) при автообновлении не затрагиваются.
    log_html = templates.env.get_template("_log_table.html").render(
        minutes=minutes, packet_type=type_, table_rows=table_rows
    ).strip()

    # Побайтовый разбор выбранного кадра (bytes + fields уже JSON-пригодны).
    hexdump_payload = None
    if hexdump is not None:
        hexdump_payload = {"bytes": hexdump["bytes"], "fields": hexdump["fields"]}

    selected_payload = None
    if selected is not None:
        selected_payload = {
            "record_id": selected.get("record_id"),
            "packet_type": selected.get("packet_type"),
            "time": selected.get("_time"),
            "has_raw_hex": bool(selected.get("raw_hex")),
            "destination": selected.get("destination"),
            "destination_ssid": selected.get("destination_ssid"),
            "source": selected.get("source"),
            "source_ssid": selected.get("source_ssid"),
            "control": selected.get("control"),
            "pid": selected.get("pid"),
            "dataset_id": selected.get("dataset_id"),
            "packet_num": selected.get("packet_num"),
            "packet_total": selected.get("packet_total"),
            "image_id": selected.get("image_id"),
            "fragment_num": selected.get("fragment_num"),
            "fragment_total": selected.get("fragment_total"),
        }

    return {
        "refresh_seconds": REFRESH_SECONDS,
        "minutes": minutes,
        "packet_type": type_,
        "stats": stats,
        "timeseries": timeseries,
        "images": images,
        "log_html": log_html,
        "selected": selected_payload,
        "hexdump": hexdump_payload,
        "charts": charts,
    }


@app.get("/api/dashboard")
def api_dashboard(
    minutes: int = Query(0, ge=0),
    type: str = Query(""),
    packet: int | None = Query(None),
):
    """JSON-данные всех панелей дашборда — источник частичного обновления UI.

    Клиент (static/dashboard.js) получает этот ответ и перерисовывает панели и
    графики Plotly без перезагрузки страницы и без HTML-фрагментов в URL.
    """
    minutes, type_, packet = _normalize_params(minutes, type, packet)
    return JSONResponse(_dashboard_payload(minutes, type_, packet))


@app.get("/data.json")
def data_json(
    minutes: int = Query(0, ge=0),
    type: str = Query(""),
):
    """JSON-эндпоинт в стиле Grafana /api/ds/query — тот же набор панелей."""
    packets = load_packets(minutes if minutes else None, type or None)
    return JSONResponse(
        {
            "stats": build_stats(packets),
            "timeseries": build_timeseries(packets),
            "images": build_images(packets),
            "table": build_table(packets),
        }
    )


@app.post("/ingest")
def ingest(request: Request, hex_code: str = Form("")):
    """Приём нового 72-байтового кадра в HEX-виде: декодирование + запись в архив.

    Обновление UI делает страница (автообновление через /api/dashboard), поэтому здесь —
    только редирект на дашборд с выбранным пакетом; никаких partial-HTML ответов.
    """
    try:
        result = ingest_hex(hex_code.strip(), DATABASE_PATH)
        target = result.get("record_id")
    except ValueError as error:
        return RedirectResponse(f"/?error={quote(str(error))}", status_code=303)
    query = {"minutes": request.query_params.get("minutes", "0"),
             "type": request.query_params.get("type", ""),
             "packet": target}
    query = {k: v for k, v in query.items() if v not in ("", None)}
    return RedirectResponse(f"/?{urlencode(query)}#packet-{target}", status_code=303)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
