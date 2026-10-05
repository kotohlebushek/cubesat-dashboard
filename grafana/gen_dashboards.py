#!/usr/bin/env python3
"""Генерирует РЕАЛЬНЫЕ dashboard JSON Grafana для CubeSat XXV.

Дашборды построены поверх встроенного datasource «SQLite» (grafana-sqlite-datasource)
и читают архив telemetry.db: таблицу packet и представление packet_flat
(создаётся grafana-provision.py через json_extract из decoded_json).

Результат — файлы в grafana/dashboards/, которые grafana-provision.py
импортирует через /api/dashboards/db. Их можно открыть в UI Grafana,
экспортировать и встроить iframe-ами в FastAPI-дашборд.

    python grafana/gen_dashboards.py
"""

from __future__ import annotations

import json
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "dashboards"
DS_SQLITE = {"type": "frser-sqlite-datasource", "uid": "cubesat-sqlite"}

# Палитра и пороги в стиле Grafana Dark (совпадают с локальным дашбордом).
GREEN, YELLOW, ORANGE, RED, BLUE, PURPLE, CYAN = (
    "#73bf69", "#ffcb57", "#ffa65c", "#f2495c", "#5794f2", "#b877d9", "#56a6c4",
)
TEMP_THRESHOLDS = {
    "mode": "absolute",
    "steps": [
        {"color": BLUE, "value": None},
        {"color": GREEN, "value": -10},
        {"color": ORANGE, "value": 25},
        {"color": RED, "value": 40},
    ],
}


def sql_target(query: str, ref_id: str = "A") -> dict:
    return {"target": query, "refId": ref_id, "format": "table"}


def panel(panel_id: int, title: str, typ: str, grid: dict, targets: list[dict],
          field_config: dict | None = None, options: dict | None = None,
          description: str = "") -> dict:
    return {
        "id": panel_id,
        "title": title,
        "type": typ,
        "gridPos": grid,
        "datasource": DS_SQLITE,
        "targets": targets,
        "description": description,
        "fieldConfig": field_config or {"defaults": {}, "overrides": []},
        "options": options or {},
    }


def row(title: str, collapsed: bool = False, panels: list | None = None) -> dict:
    return {"collapsed": collapsed, "panels": panels or [], "title": title, "type": "row", "gridPos": {"h": 1, "w": 24, "x": 0, "y": 0}}


def stat_last(field: str, where: str = "packet_type IN ('XXV-01','XXV-02')") -> dict:
    query = f"SELECT {field} AS value FROM packet_flat WHERE {where} ORDER BY received_at DESC, record_id DESC LIMIT 1"
    return sql_target(query)


# ─────────────────────────── ОБОЗРЕНИЕ ───────────────────────────
def overview_dashboard() -> dict:
    stats_row = [
        panel(1, "Пакетов всего", "stat", {"h": 4, "w": 4, "x": 0, "y": 1},
              [sql_target("SELECT COUNT(*) AS value FROM packet")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": BLUE, "value": None}]}, "unit": "short"}, "overrides": []}),
        panel(2, "Научных пакетов", "stat", {"h": 4, "w": 4, "x": 4, "y": 1},
              [sql_target("SELECT COUNT(*) AS value FROM packet WHERE packet_type IN ('XXV-01','XXV-02')")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": GREEN, "value": None}]}}}),
        panel(3, "Пакетов изображений", "stat", {"h": 4, "w": 4, "x": 8, "y": 1},
              [sql_target("SELECT COUNT(*) AS value FROM packet WHERE packet_type = 'XXV-03'")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": PURPLE, "value": None}]}}}),
        panel(4, "Перегрев (пакетов)", "stat", {"h": 4, "w": 4, "x": 12, "y": 1},
              [sql_target("SELECT SUM(engine_overheat) AS value FROM packet_flat WHERE engine_overheat = 1")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": GREEN, "value": None}, {"color": RED, "value": 1}]}}}),
        panel(5, "Переохлаждение", "stat", {"h": 4, "w": 4, "x": 16, "y": 1},
              [sql_target("SELECT SUM(engine_undercool) AS value FROM packet_flat WHERE engine_undercool = 1")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": GREEN, "value": None}, {"color": BLUE, "value": 1}]}}}),
        panel(6, "Последний приём", "stat", {"h": 4, "w": 4, "x": 20, "y": 1},
              [sql_target("SELECT received_at AS value FROM packet ORDER BY received_at DESC, id DESC LIMIT 1")],
              field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": "text", "value": None}]}}}),
    ]

    temps_panels = []
    for index in range(6):
        field = f"t{index + 1}"
        temps_panels.append(
            panel(10 + index, f"Температура T{index + 1}", "stat",
                  {"h": 4, "w": 4, "x": (index % 3) * 8, "y": 5 + (index // 3) * 4},
                  [stat_last(field)],
                  field_config={"defaults": {"unit": "celsius", "decimals": 0, "thresholds": TEMP_THRESHOLDS}},
                  options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                           "colorMode": "value", "graphMode": "area", "textMode": "auto"},
                  description="Последнее значение по спецификации XXV (смещение 22–27 кадра)."))

    gauge = panel(
        20, "Состояние двигателя (последний научный пакет)", "gauge",
        {"h": 8, "w": 8, "x": 0, "y": 13},
        [sql_target("SELECT CASE WHEN engine_overheat = 1 THEN 100 WHEN engine_undercool = 1 THEN 0 ELSE 50 END AS value FROM packet_flat WHERE packet_type IN ('XXV-01','XXV-02') ORDER BY received_at DESC, record_id DESC LIMIT 1")],
        field_config={"defaults": {"min": 0, "max": 100, "thresholds": {"mode": "absolute",
                    "steps": [{"color": BLUE, "value": None}, {"color": GREEN, "value": 33}, {"color": RED, "value": 67}]}}},
        options={"showThresholdLabels": False, "showThresholdMarkers": True},
    )

    engine_bits = panel(
        21, "Флаги двигателя", "stat", {"h": 8, "w": 8, "x": 8, "y": 13},
        [sql_target("SELECT 'state 0x' || upper(hex(engine_state)) || CASE WHEN engine_overheat = 1 THEN ' · ПЕРЕГРЕВ' ELSE '' END || CASE WHEN engine_undercool = 1 THEN ' · ХОЛОД' ELSE '' END AS value FROM packet_flat WHERE packet_type IN ('XXV-01','XXV-02') ORDER BY received_at DESC, record_id DESC LIMIT 1")],
        field_config={"defaults": {"thresholds": {"mode": "absolute", "steps": [{"color": "text", "value": None}]}}},
    )

    log_table = panel(
        22, "Журнал пакетов (последние 50)", "table", {"h": 8, "w": 8, "x": 16, "y": 13},
        [sql_target("SELECT record_id AS ID, strftime('%Y-%m-%d %H:%M:%S', received_at) AS Время, packet_type AS Тип, source AS Источник FROM packet_flat ORDER BY received_at DESC, id DESC LIMIT 50")],
    )

    return {
        "uid": "cubesat-overview",
        "title": "CubeSat XXV · Обозрение",
        "tags": ["cubesat", "xxv"],
        "timezone": "utc",
        "editable": True,
        "refresh": "5s",
        "time": {"from": "now-7d", "to": "now"},
        "schemaVersion": 39,
        "version": 1,
        "templating": {"list": []},
        "annotations": {"list": []},
        "panels": [row("Обзор · Stat")] + stats_row +
                  [row("Температуры T1–T6 · thresholds <−10 / <25 / <40 / ≥40")] + temps_panels +
                  [row("Двигатель и журнал")] + [gauge, engine_bits, log_table],
    }


# ─────────────────────────── ТЕМПЕРАТУРЫ ───────────────────────────
def temperatures_dashboard() -> dict:
    timeseries = panel(
        1, "Температуры T1–T6 по времени приёма", "timeseries",
        {"h": 12, "w": 24, "x": 0, "y": 1},
        [sql_target(
            "SELECT unixepoch(received_at) AS time, "
            "t1 AS T1, t2 AS T2, t3 AS T3, t4 AS T4, t5 AS T5, t6 AS T6 "
            "FROM packet_flat WHERE packet_type IN ('XXV-01','XXV-02') AND $__timeFilter(received_at) "
            "ORDER BY received_at ASC")],
        field_config={
            "defaults": {"unit": "celsius", "custom": {"drawStyle": "line", "lineWidth": 2, "showPoints": "auto",
                        "pointSize": 5, "spanNulls": True, "fillOpacity": 8,
                        "thresholdsStyle": {"mode": "off"}},
                        "thresholds": TEMP_THRESHOLDS},
            "overrides": [
                {"matcher": {"id": "byName", "options": "T1"}, "properties": [{"id": "color", "value": {"fixedColor": BLUE, "mode": "fixed"}}]},
                {"matcher": {"id": "byName", "options": "T2"}, "properties": [{"id": "color", "value": {"fixedColor": GREEN, "mode": "fixed"}}]},
                {"matcher": {"id": "byName", "options": "T3"}, "properties": [{"id": "color", "value": {"fixedColor": ORANGE, "mode": "fixed"}}]},
                {"matcher": {"id": "byName", "options": "T4"}, "properties": [{"id": "color", "value": {"fixedColor": YELLOW, "mode": "fixed"}}]},
                {"matcher": {"id": "byName", "options": "T5"}, "properties": [{"id": "color", "value": {"fixedColor": PURPLE, "mode": "fixed"}}]},
                {"matcher": {"id": "byName", "options": "T6"}, "properties": [{"id": "color", "value": {"fixedColor": CYAN, "mode": "fixed"}}]},
            ],
        },
        options={"legend": {"displayMode": "list", "placement": "bottom",
                            "calcs": ["mean", "min", "max", "lastNotNull"]},
                 "tooltip": {"mode": "multi", "sort": "desc"}},
    )

    hist = panel(
        2, "Распределение средних температур", "histogram", {"h": 8, "w": 12, "x": 0, "y": 13},
        [sql_target("SELECT (t1+t2+t3+t4+t5+t6)/6.0 AS avg_temp FROM packet_flat WHERE packet_type IN ('XXV-01','XXV-02') AND t1 IS NOT NULL")],
        field_config={"defaults": {"unit": "celsius", "custom": {"fillOpacity": 60}}},
        options={"bucketOffset": 0, "combine": False},
    )

    stats = panel(
        3, "Сводка T̄ / макс / мин (в окне)", "stat", {"h": 8, "w": 12, "x": 12, "y": 13},
        [sql_target("SELECT ROUND(AVG((t1+t2+t3+t4+t5+t6)/6.0),1) AS Среднее, MAX(t1) AS Макс_из_T1 FROM packet_flat WHERE packet_type IN ('XXV-01','XXV-02')")],
        field_config={"defaults": {"unit": "celsius", "thresholds": TEMP_THRESHOLDS}},
        options={"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "none"},
    )

    return {
        "uid": "cubesat-temperatures",
        "title": "CubeSat XXV · Температуры",
        "tags": ["cubesat", "xxv", "temperatures"],
        "timezone": "utc",
        "editable": True,
        "refresh": "10s",
        "time": {"from": "now-7d", "to": "now"},
        "schemaVersion": 39,
        "version": 1,
        "templating": {"list": []},
        "annotations": {"list": []},
        "panels": [row("Timeseries")] + [timeseries] + [row("Статистика")] + [hist, stats],
    }


# ─────────────────────────── БАРАБАНЫ ───────────────────────────
def drums_dashboard() -> dict:
    """Три timeseries-панели по представлениям drum_1/2/3_samples (по 10 проб)."""
    panels = []
    for drum_index in range(1, 4):
        columns = ", ".join(f"s{i} AS sample_{i + 1}" for i in range(10))
        query = (
            f"SELECT unixepoch(received_at) AS time, {columns} FROM drum_{drum_index}_samples "
            f"WHERE $__timeFilter(received_at) ORDER BY received_at ASC"
        )
        panels.append(
            panel(
                drum_index, f"Барабан №{drum_index} · 10 проб по времени приёма", "timeseries",
                {"h": 9, "w": 24, "x": 0, "y": 1 + (drum_index - 1) * 9},
                [sql_target(query)],
                field_config={
                    "defaults": {"min": 0, "max": 4095, "unit": "none",
                                 "custom": {"drawStyle": "line", "lineWidth": 1, "showPoints": "never",
                                            "spanNulls": True, "fillOpacity": 10},
                                 "thresholds": {"mode": "absolute",
                                                "steps": [{"color": BLUE, "value": None},
                                                          {"color": GREEN, "value": 2000},
                                                          {"color": RED, "value": 3500}]}},
                    "overrides": [],
                },
                options={"legend": {"displayMode": "table", "placement": "right",
                                    "calcs": ["mean", "min", "max", "lastNotNull"]},
                         "tooltip": {"mode": "multi", "sort": "desc"}},
            )
        )

    table = panel(
        10, "Полные данные барабанов (raw JSON из decoded_json)", "table",
        {"h": 8, "w": 24, "x": 0, "y": 28},
        [sql_target("SELECT f.record_id AS ID, strftime('%Y-%m-%d %H:%M:%S', f.received_at) AS Время, f.packet_type AS Тип, json_extract(p.decoded_json,'$.drums') AS Барабаны FROM packet_flat f JOIN packet p ON p.id = f.record_id WHERE json_extract(p.decoded_json,'$.drums') IS NOT NULL ORDER BY f.received_at DESC LIMIT 30")],
    )

    return {
        "uid": "cubesat-drums",
        "title": "CubeSat XXV · Барабаны",
        "tags": ["cubesat", "xxv", "drums"],
        "timezone": "utc",
        "editable": True,
        "refresh": "10s",
        "time": {"from": "now-24h", "to": "now"},
        "schemaVersion": 39,
        "version": 1,
        "templating": {"list": []},
        "annotations": {"list": []},
        "panels": [row("Пробы барабанов (10×2 байта на пакет)")] + panels + [row("Журнал проб")] + [table],
    }


# ─────────────────────────── ИЗОБРАЖЕНИЯ ───────────────────────────
def images_dashboard() -> dict:
    progress = panel(
        1, "Прогресс сборки изображений (уникальные фрагменты / всего)", "bargauge",
        {"h": 10, "w": 12, "x": 0, "y": 1},
        [sql_target(
            "SELECT image_id, COUNT(DISTINCT fragment_num) AS Собрано FROM packet_flat "
            "WHERE packet_type = 'XXV-03' GROUP BY image_id ORDER BY image_id")],
        field_config={"defaults": {"min": 0, "max": 12, "unit": "none",
                    "thresholds": {"mode": "absolute",
                                   "steps": [{"color": RED, "value": None},
                                             {"color": YELLOW, "value": 7},
                                             {"color": GREEN, "value": 12}]}}},
        options={"displayMode": "gradient", "orientation": "horizontal",
                 "reduceOptions": {"calcs": ["lastNotNull"]}, "showUnfilled": True},
        description="Максимум фрагментов на изображение по спецификации — 12.",
    )

    fragments = panel(
        2, "Фрагменты по изображениям", "timeseries", {"h": 10, "w": 12, "x": 12, "y": 1},
        [sql_target(
            "SELECT unixepoch(received_at) AS time, "
            "image_id AS \"Изображение\", fragment_num + 1 AS Фрагмент "
            "FROM packet_flat WHERE packet_type = 'XXV-03' AND $__timeFilter(received_at) ORDER BY received_at ASC")],
        field_config={"defaults": {"custom": {"drawStyle": "points", "showPoints": "always", "pointSize": 7,
                    "lineWidth": 1}, "min": 0, "max": 12,
                    "thresholds": {"mode": "absolute", "steps": [{"color": PURPLE, "value": None}]}}},
        options={"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "table"}},
    )

    detail = panel(
        3, "Журнал пакетов XXV-03", "table", {"h": 10, "w": 24, "x": 0, "y": 11},
        [sql_target(
            "SELECT f.record_id AS ID, strftime('%Y-%m-%d %H:%M:%S', f.received_at) AS Время, "
            "f.image_id AS Изображение, f.fragment_num + 1 AS \"Фрагмент №\", f.fragment_total AS \"Всего\", "
            "substr(json_extract(p.decoded_json, '$.raw_hex'), 49, 20) AS \"Данные (hex)…\" "
            "FROM packet p JOIN packet_flat f ON f.record_id = p.id "
            "WHERE f.packet_type = 'XXV-03' ORDER BY f.received_at DESC, f.record_id DESC LIMIT 40")],
    )

    return {
        "uid": "cubesat-images",
        "title": "CubeSat XXV · Изображения",
        "tags": ["cubesat", "xxv", "images"],
        "timezone": "utc",
        "editable": True,
        "refresh": "10s",
        "time": {"from": "now-24h", "to": "now"},
        "schemaVersion": 39,
        "version": 1,
        "templating": {"list": []},
        "annotations": {"list": []},
        "panels": [row("Сборка кадров")] + [progress, fragments] + [row("Детализация")] + [detail],
    }


BUILDERS = {
    "cubesat-overview": overview_dashboard,
    "cubesat-temperatures": temperatures_dashboard,
    "cubesat-drums": drums_dashboard,
    "cubesat-images": images_dashboard,
}


def build_dashboard(name: str) -> dict:
    """Собирает dashboard JSON по имени uid (используется grafana-provision.py)."""
    return BUILDERS[name]()


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, builder in BUILDERS.items():
        model = builder()
        path = OUT_DIR / f"{name}.json"
        path.write_text(json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"✔ {path.name}: {model['title']} ({len(model['panels'])} панелей/строк)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
