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


def render_timeseries_html(series_list: list[dict], ytitle: str) -> str:
    """Timeseries-панель (Grafana): линии по времени приёма + легенда с текущими значениями."""
    figure = go.Figure(layout=_base_layout())
    for series in series_list:
        points = series["points"]
        if not points:
            continue
        last_value = points[-1]["y"]
        figure.add_trace(
            go.Scatter(
                x=[p["x"] for p in points],
                y=[p["y"] for p in points],
                name=f'{series["name"]} &nbsp;<b>{last_value}</b>',
                mode="lines+markers",
                line=dict(color=series["color"], width=2),
                marker=dict(size=5, color=series["color"]),
            )
        )
    figure.update_yaxes(title_text=ytitle)
    figure.update_xaxes(title_text="Время приёма (UTC)", type="date", tickformat="%H:%M:%S")
    return figure.to_html(include_plotlyjs=False, full_html=False, div_id=f"ts{abs(hash(ytitle))}")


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
    return figure.to_html(include_plotlyjs=False, full_html=False, div_id="image-bargauge")


def render_gauge_html(stats: dict) -> str:
    """Gauge-панель (Grafana): состояние двигателя по последнему научному пакету."""
    state = stats.get("engine_state")
    if stats.get("engine_overheat"):
        value, label = 100, "ПЕРЕГРЕВ"
    elif stats.get("engine_undercool"):
        value, label = 0, "ПЕРЕООХЛАЖДЕНИЕ"
    else:
        value, label = 50, "НОРМА"
    figure = go.Figure(
        go.Indicator(
            mode="gauge",
            value=value,
            gauge={
                "axis": {"range": [0, 100], "tickwidth": 1, "tickvals": [0, 50, 100], "ticktext": ["ХОЛОД", "НОРМА", "ЖАР"]},
                "bar": {"color": "#d1d5da", "thickness": 0.25},
                "bgcolor": "#1a1c20",
                "borderwidth": 0,
                "steps": [
                    {"range": [0, 33], "color": "#2a3f5f"},
                    {"range": [33, 66], "color": "#2e3832"},
                    {"range": [66, 100], "color": "#4d2a2e"},
                ],
                "threshold": {
                    "line": {"color": "#d1d5da", "width": 3},
                    "thickness": 0.85,
                    "value": value,
                },
            },
            title={"text": f"Двигатель: {label}<br><span style='font-size:11px;color:#8d9aa4'>состояние 0x{state:02X}</span>" if isinstance(state, int) else f"Двигатель: {label}"},
        )
    )
    figure.update_layout(template=PLOTLY_TEMPLATE, height=230, margin=dict(l=30, r=30, t=70, b=20), paper_bgcolor=PAPER_BG)
    return figure.to_html(include_plotlyjs=False, full_html=False, div_id="engine-gauge")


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
        figure.add_trace(
            go.Scatter(
                x=[p["x"] for p in points],
                y=[p["y"] for p in points],
                name=f'{series["name"]} &nbsp;<b>{last_value:+d} °C</b>',
                mode="lines",
                line=dict(color=series["color"], width=2, shape="spline", smoothing=0.3),
                hovertemplate="%{y:+d} °C<extra>" + series["name"] + "</extra>",
            )
        )
    figure.update_yaxes(title_text="Температура, °C", gridcolor=GRID_COLOR, zeroline=False)
    figure.update_xaxes(title_text="Время приёма (UTC)", type="date", tickformat="%H:%M", gridcolor=GRID_COLOR)
    figure.update_layout(showlegend=has_points, hovermode="x unified")
    return figure.to_html(include_plotlyjs=False, full_html=False, div_id="temps-overview")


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
        "temps": render_timeseries_html(timeseries["tempSeries"], "Температура, °C"),
        "drums": render_timeseries_html(timeseries["drumSeries"], "Пробы барабанов, отсчёты"),
        "images": render_bargauge_html(images),
        "gauge": render_gauge_html(stats),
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
def dashboard(
    request: Request,
    minutes: int = Query(0, ge=0, description="Интервал времени в минутах (0 = всё)"),
    type: str = Query("", description="Фильтр по типу пакета"),
    packet: int | None = Query(None, description="ID записи для hexdump-панели"),
    error: str = Query("", description="Сообщение об ошибке приёма кадра"),
):
    context = dashboard_context(
        request,
        minutes=minutes if minutes else None,
        packet_type=type or None,
        selected_id=packet,
    )
    context["ingest_error"] = error
    # Частичный запрос: отдаём только фрагмент UI (для HTMX-обновления без перезагрузки страницы)
    if _is_partial(request):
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
    try:
        decode_frame_result = ingest_hex(hex_code.strip(), DATABASE_PATH)
        target = decode_frame_result.get("record_id")
    except ValueError as error:
        if _is_partial(request):
            return dashboard(_as_partial_get(request, error=str(error)))
        return RedirectResponse(f"/?error={error}", status_code=303)
    if _is_partial(request):
        params["packet"] = target
        return dashboard(_as_partial_get(request, packet=target))
    query = {k: v for k, v in params.items() if v not in ("", None)}
    query["packet"] = target
    return RedirectResponse(f"/?{urlencode(query)}#packet-{target}", status_code=303)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
