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

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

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


def _fig_to_html(figure: "go.Figure", div_id: str) -> str:
    """HTML-фрагмент графика Plotly.

    Контейнер всегда имеет стабильный div_id, а его содержимое (div + inline-скрипт
    Plotly.newPlot) завёрнуто в <template>. После любой замены фрагментов UI
    (автообновление / выбор пакета) скрипт onDashboardRefresh заново вставляет
    содержимое шаблона в контейнер — графики перерисовываются и не «пропадают».
    Для первоначальной загрузки страницы добавлен инлайновый вызов: он разворачивает
    шаблон сразу при парсинге HTML (до объявления функции onDashboardRefresh,
    которая определена в нижнем <script> документа). При последующих частичных
    обновлениях UI графики разворачивает и перерисовывает onDashboardRefresh.
    """
    inner = figure.to_html(include_plotlyjs=False, full_html=False, div_id=div_id)
    bootstrap = (
        f'<script>(function(){{var h=document.getElementById("{div_id}-holder");'
        "if(window.__plotsBooted&&window.onDashboardRefresh){window.onDashboardRefresh(h);}"
        "else{var t=h.querySelector('template');if(t){h.innerHTML='';h.appendChild(t.content.cloneNode(true));}}})();</script>"
    )
    return f'<div id="{div_id}-holder" class="plot-holder"><template>{inner}</template>{bootstrap}</div>'


def render_timeseries_html(
    series_list: list[dict],
    ytitle: str,
    only_names: set[str] | None = None,
    value_suffix: str = "",
) -> str:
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
    return _fig_to_html(figure, "ts-" + _slug(ytitle))


def render_bargauge_html(images: list[dict]) -> str:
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
    return _fig_to_html(figure, "image-bargauge")


def render_engine_state_html(stats: dict) -> str:
    """Плитка состояния двигателя (как раньше — вместо gauge-панели)."""
    if stats.get("engine_overheat"):
        cls, label = "status-bad", "перегрев"
    elif stats.get("engine_undercool"):
        cls, label = "status-warn", "переохлаждение"
    else:
        cls, label = "status-ok", "в норме"
    state = stats.get("engine_state")
    unit = f'<div class="unit">состояние 0x{state:02X}</div>' if isinstance(state, int) else ""
    return f'<div class="stat"><div class="value {cls}" style="font-size:22px;">{label}</div><div class="label">Двигатель</div>{unit}</div>'


def render_avg_temperature_html(timeseries: dict) -> str:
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
    return _fig_to_html(figure, "avg-temp")


def render_avg_temperature_tile_html(timeseries: dict) -> str:
    """Квадратная мини-плитка средней температуры для обзора сеанса: число + спарклайн."""
    series = timeseries.get("avgTempSeries") or {}
    points = series.get("points") or []
    if not points:
        return '<div class="stat"><div class="value status-neutral">—</div><div class="label">Средняя температура, °C</div></div>'
    last_value = points[-1]["y"]
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    width, height = 200, 46
    min_y, max_y = min(ys), max(ys)
    span = (max_y - min_y) or 1.0
    min_x, max_x = min(xs), max(xs)
    xspan = (max_x - min_x) or 1.0
    coords = " ".join(
        f"{(x - min_x) / xspan * (width - 4) + 2:.1f},{height - 4 - (y - min_y) / span * (height - 8):.1f}"
        for x, y in zip(xs, ys)
    )
    color = series.get("color", "#73bf69")
    sparkline = (
        f'<svg class="sparkline" viewBox="0 0 {width} {height}" preserveAspectRatio="none">'
        f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"/></svg>'
    )
    cls = "status-ok" if isinstance(last_value, (int, float)) and last_value >= 0 else "status-info"
    return (
        f'<div class="stat">'
        f'<div class="value {cls}" style="font-size:26px;">{last_value}</div>'
        f'<div class="label">Средняя температура, °C</div>'
        f"{sparkline}</div>"
    )


def render_temperatures_html(timeseries: dict) -> str:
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
    return _fig_to_html(figure, "temps-overview")


def dashboard_context(
    request: Request,
    minutes: int | None = None,
    packet_type: str | None = None,
    selected_id: int | None = None,
) -> dict[str, Any]:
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

    charts = {
        "temps": render_timeseries_html(
            timeseries["tempSeries"], "Температура, °C",
            only_names={"T1", "T2", "T3", "T4", "T5", "T6"}, value_suffix=" °C",
        ),
        "drums": render_timeseries_html(timeseries["drumSeries"], "Пробы барабанов, отсчёты"),
        "images": render_bargauge_html(images),
        "engine_state": render_engine_state_html(stats),
        "avg_temp": render_avg_temperature_html(timeseries),
        "avg_temp_tile": render_avg_temperature_tile_html(timeseries),
        "temps_overview": render_temperatures_html(timeseries),
    }

    return {
        "request": request,
        "refresh_seconds": REFRESH_SECONDS,
        "minutes": minutes if minutes is not None else 0,
        "packet_type": packet_type or "",
        "stats": stats,
        "timeseries": timeseries,
        "images": images,
        "table_rows": table_rows,
        "selected": selected,
        "hexdump": hexdump,
        "charts": charts,
    }


def _is_partial(request: Request) -> bool:
    """Частичный (без перезагрузки страницы) запрос — по заголовку HTMX или ?partial=1."""
    return request.headers.get("HX-Request") == "true" or request.query_params.get("partial") == "1"


def _as_partial_get(request: Request, **overrides: Any) -> Request:
    """Превращает POST-запрос в «GET-подобный» для повторного рендера фрагмента UI тем же обработчиком."""
    params = {
        "minutes": request.query_params.get("minutes", "0"),
        "type": request.query_params.get("type", ""),
        "partial": "1",
    }
    params.update({k: str(v) for k, v in overrides.items() if v is not None})
    scope = dict(request.scope)
    scope["method"] = "GET"
    scope["query_string"] = urlencode(params).encode()
    return Request(scope)


@app.get("/", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    minutes: int = Query(0, ge=0, description="Интервал времени в минутах (0 = всё)"),
    type: str = Query("", description="Фильтр по типу пакета"),
    packet: int | None = Query(None, description="ID записи для hexdump-панели"),
    error: str = Query("", description="Сообщение об ошибке приёма кадра"),
):
    return render_dashboard(request, minutes=minutes, type_=type, packet=packet, error=error)


def render_dashboard(
    request: Request,
    minutes: Any = 0,
    type_: Any = "",
    packet: Any = None,
    error: Any = "",
) -> HTMLResponse:
    """Рендер дашборда: полная страница либо фрагмент UI (только для HTMX-запросов).

    Вызывается и напрямую из POST /ingest — поэтому параметры принимаются «как есть»
    (строки из query_string допустимы) и нормализуются внутри функции.
    """
    try:
        minutes = int(minutes or 0)
    except (TypeError, ValueError):
        minutes = 0
    if isinstance(packet, str) and packet.isdigit():
        packet = int(packet)
    elif not isinstance(packet, int):
        packet = None
    type_ = "" if type_ is None else str(type_)
    error = "" if error is None else str(error)
    context = dashboard_context(
        request,
        minutes=minutes if minutes else None,
        packet_type=type_ or None,
        selected_id=packet,
    )
    context["ingest_error"] = error
    # Частичный запрос — ТОЛЬКО от HTMX (заголовок HX-Request): отдаём один фрагмент UI.
    # Обычная навигация браузера с ?partial=1 в адресной строке (например, сохранённый или
    # скопированный URL) возвращает полноценную страницу: иначе браузер получил бы HTML-фрагмент
    # без <head>, plotly.min.js и скриптов обновления — Plotly не определён и графики «пропадают».
    if request.headers.get("HX-Request") == "true":
        return templates.TemplateResponse(request, "_dashboard_content.html", context)
    return templates.TemplateResponse(request, "dashboard.html", context)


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

    Для частичного (HTMX) запроса возвращает обновлённый фрагмент UI без перезагрузки страницы.
    """
    params: dict[str, Any] = {"minutes": request.query_params.get("minutes", "0"),
                              "type": request.query_params.get("type", "")}
    # Фрагмент отдаём только реальному HTMX-запросу (HX-Request): при обычной отправке формы
    # браузер должен получить полноценную страницу (иначе вместо неё отрисуется голый
    # HTML-фрагмент без Plotly — «графики пропадут»).
    is_htmx = request.headers.get("HX-Request") == "true"
    try:
        decode_frame_result = ingest_hex(hex_code.strip(), DATABASE_PATH)
        target = decode_frame_result.get("record_id")
    except ValueError as error:
        if is_htmx:
            return render_dashboard(_as_partial_get(request, error=str(error)))
        return RedirectResponse(f"/?error={error}", status_code=303)
    if is_htmx:
        params["packet"] = target
        return render_dashboard(_as_partial_get(request, packet=target))
    query = {k: v for k, v in params.items() if v not in ("", None)}
    query["packet"] = target
    return RedirectResponse(f"/?{urlencode(query)}#packet-{target}", status_code=303)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
