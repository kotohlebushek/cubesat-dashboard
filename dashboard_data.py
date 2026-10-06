"""Слой данных веб-дашборда CubeSat XXV поверх SQLite-архива телеметрии.

Модуль переиспользует декодер (decoder.py) и предоставляет агрегаты,
рассчитанные по тем же принципам, что и составные панели Grafana:
  * stat panels      — счётчики и gauge-значения (температуры, двигатель);
  * timeseries       — ряды температур и проб барабанов по времени приёма;
  * bargauge/gauge   — прогресс сборки изображений;
  * table            — журнал пакетов с раскрашиванием статусов;
  * hexdump panel    — побайтовый разбор кадра с выделением полей.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from decoder import (
    decode_frame,
    parse_hex,
    parse_stored_timestamp,
    save_packet,
)
from peewee import SqliteDatabase

DEFAULT_DATABASE = Path("telemetry.db")

# Палитра в стиле Grafana Dark theme.
COLORS = {
    "green": "#73bf69",
    "yellow": "#ffcb57",
    "orange": "#e8a33d",
    "red": "#f2495c",
    "blue": "#5794f2",
    "purple": "#b877d9",
    "cyan": "#56a6c4",
    "super_light_blue": "#73bf69",
    "gray": "#8d9aa4",
}

TEMP_SERIES_COLORS = ["#5794f2", "#73bf69", "#ffa65c", "#ffcb57", "#b877d9", "#56a6c4"]
DRUM_SERIES_COLORS = ["#5794f2", "#73bf69", "#ffa65c", "#b877d9", "#56a6c4", "#ffcb57", "#e0f484"]

# Пороги status-раскраски температур (аналог thresholds в Grafana).
TEMP_THRESHOLDS = [(-128, COLORS["blue"]), (-10, COLORS["green"]), (25, COLORS["orange"]), (40, COLORS["red"])]


def temp_status_color(value: int) -> str:
    """Возвращает цвет статуса для температуры по порогам (Grafana thresholds)."""
    color = COLORS["red"]
    for bound, candidate in TEMP_THRESHOLDS:
        if value >= bound:
            color = candidate
    return color


def open_database(path: Path) -> SqliteDatabase:
    database = SqliteDatabase(path)
    database.connect(reuse_if_open=True)
    return database


def ensure_schema(database: SqliteDatabase) -> None:
    database.execute_sql(
        """
        CREATE TABLE IF NOT EXISTS packet (
            id INTEGER PRIMARY KEY,
            packet_type VARCHAR(6) NOT NULL,
            source VARCHAR(6) NOT NULL,
            destination VARCHAR(6) NOT NULL,
            received_at DATETIME NOT NULL,
            decoded_json VARCHAR NOT NULL,
            raw_frame BLOB
        )
        """
    )


def _rows(database: SqliteDatabase, sql: str, params: tuple = ()) -> list[dict]:
    cursor = database.execute_sql(sql, params)
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def fetch_packets(
    path: Path,
    minutes: int | None = None,
    packet_type: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Читает пакеты из архива (по возрастанию времени приёма), добавляя 'decoded'."""
    database = open_database(path)
    try:
        ensure_schema(database)
        where, params = [], []
        if minutes is not None:
            since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
            where.append("received_at >= ?")
            params.append(since.strftime("%Y-%m-%d %H:%M:%S.%f"))
        if packet_type:
            where.append("packet_type = ?")
            params.append(packet_type)
        sql = "SELECT id, packet_type, source, destination, received_at, decoded_json FROM packet"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY received_at DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = _rows(database, sql, tuple(params))
    finally:
        database.close()
    packets = []
    for row in reversed(rows):
        try:
            decoded = json.loads(row["decoded_json"])
        except (TypeError, ValueError):
            continue
        moment = parse_stored_timestamp(row["received_at"])
        decoded["record_id"] = row["id"]
        decoded["saved_at"] = moment.isoformat()
        decoded["_ts_ms"] = int(moment.timestamp() * 1000)
        decoded["_time"] = moment.strftime("%Y-%m-%d %H:%M:%S")
        packets.append(decoded)
    return packets


def build_stats(packets: list[dict]) -> dict[str, Any]:
    """Stat-панели: сводные показатели последних состояний (как Stat/Gauge в Grafana)."""
    science = [p for p in packets if "temperatures_c" in p]
    images = [p for p in packets if "image_id" in p]
    latest = science[-1] if science else None
    stats: dict[str, Any] = {
        "total": len(packets),
        "science_count": len(science),
        "image_count": len(images),
        "sources": sorted({p.get("source", "") for p in packets if p.get("source")}),
    }
    if latest:
        temps = latest.get("temperatures_c") or []
        stats.update(
            {
                "last_type": latest.get("packet_type"),
                "last_time": latest.get("_time"),
                "last_temps": temps,
                "avg_temp": round(sum(temps) / len(temps), 1) if temps else None,
                "max_temp": max(temps) if temps else None,
                "min_temp": min(temps) if temps else None,
                "engine_state": latest.get("engine_state"),
                "engine_overheat": bool(latest.get("engine_overheat")),
                "engine_undercool": bool(latest.get("engine_undercool")),
            }
        )
    return stats


def build_timeseries(packets: list[dict]) -> dict[str, Any]:
    """Timeseries-ряды: среднеарифметическая температура по сеансу, T1–T6 и все барабаны."""
    science = [p for p in packets if "temperatures_c" in p]
    times = [p["_ts_ms"] for p in science]

    # Среднеарифметическая температура по всем 6 датчикам в каждом пакете — основной ряд.
    # Точки усредняются по минутам интервала наблюдения (не менее 10 точек на график),
    # чтобы кривая оставалась читаемой при большой выборке пакетов.
    bucket_seconds = max(60, ((times[-1] - times[0]) / 1000.0) // 10 + 60 if len(times) > 1 else 60)
    buckets: dict[int, list[float]] = {}
    for packet in science:
        temps = packet.get("temperatures_c") or []
        if temps:
            key = int(packet["_ts_ms"] // 1000 // bucket_seconds)
            buckets.setdefault(key, []).append(sum(temps) / len(temps))
    avg_points = [
        {"x": key * bucket_seconds * 1000, "y": round(sum(values) / len(values), 1)}
        for key, values in sorted(buckets.items())
    ]
    avg_series = {
        "name": "Средняя температура",
        "color": COLORS["green"],
        "points": avg_points,
        "fillPoints": [{"x": p["x"], "y": p["y"]} for p in avg_points],
    }

    temp_series = []
    for index in range(6):
        points = [
            {"x": p["_ts_ms"], "y": p["temperatures_c"][index]}
            for p in science
            if len(p.get("temperatures_c") or []) > index
        ]
        temp_series.append({"name": f"T{index + 1}", "color": TEMP_SERIES_COLORS[index], "points": points})
    temp_series.insert(0, avg_series)

    drum_names: dict[int, None] = {}
    for packet in science:
        for drum in packet.get("drums", []):
            drum_names.setdefault(drum["drum_id"], None)
    drum_series = []
    for position, drum_id in enumerate(sorted(drum_names)):
        points = []
        for packet in science:
            for drum in packet.get("drums", []):
                if drum["drum_id"] == drum_id:
                    points.extend({"x": packet["_ts_ms"], "y": value} for value in drum["samples"])
        drum_series.append(
            {"name": f"Барабан №{drum_id}", "color": DRUM_SERIES_COLORS[position % len(DRUM_SERIES_COLORS)], "points": points}
        )

    latest = science[-1] if science else None
    return {
        "times": times,
        "avgTempSeries": avg_series,
        "tempSeries": temp_series,
        "drumSeries": drum_series,
        "latestDrums": [{"drum_id": d["drum_id"], "samples": d["samples"]} for d in (latest.get("drums", []) if latest else [])],
        "latestTemps": latest.get("temperatures_c", []) if latest else [],
    }


def build_images(packets: list[dict]) -> list[dict[str, Any]]:
    """Bar-gauge по изображениям: сколько уникальных фрагментов получено из общего числа."""
    by_image: dict[int, dict[str, Any]] = {}
    for packet in packets:
        if "image_id" not in packet:
            continue
        image_id = packet["image_id"]
        entry = by_image.setdefault(
            image_id,
            {"image_id": image_id, "total": packet.get("fragment_total") or 0,
             "fragments": set(), "last_time": packet.get("_time", ""), "count": 0},
        )
        entry["fragments"].add(packet.get("fragment_num", 0))
        entry["count"] += 1
        entry["last_time"] = packet.get("_time", entry["last_time"])
    result = []
    for entry in by_image.values():
        total = entry["total"]
        received = len(entry["fragments"])
        percent = round(received / total * 100, 1) if total else 0.0
        result.append(
            {
                "image_id": entry["image_id"],
                "total": total,
                "received": received,
                "packets": entry["count"],
                "percent": percent,
                "complete": bool(total) and received >= total,
                "missing": sorted(set(range(total)) - entry["fragments"])[:20] if total else [],
                "last_time": entry["last_time"],
            }
        )
    return sorted(result, key=lambda item: item["image_id"])


def build_table(packets: list[dict], limit: int = 50) -> list[dict[str, Any]]:
    """Table-панель журнала пакетов (последние сверху) со статусными колонками."""
    rows = []
    for packet in reversed(packets):
        row: dict[str, Any] = {
            "id": packet.get("record_id"),
            "time": packet.get("_time", ""),
            "type": packet.get("packet_type", ""),
            "source": packet.get("source", ""),
            "dest": packet.get("destination", ""),
            "status_color": COLORS["green"],
            "detail": "",
        }
        if "temperatures_c" in packet:
            temps = packet["temperatures_c"]
            avg = round(sum(temps) / len(temps), 1) if temps else None
            state = packet.get("engine_state", 0)
            if state & 0x01:
                engine_text = "двигатель: перегрев"
            elif state & 0x02:
                engine_text = "двигатель: переохлаждение"
            else:
                engine_text = "двигатель в норме"
            row["detail"] = f"T̄ {avg} °C · {engine_text}"
            row["status_color"] = COLORS["red"] if (state & 0x03) else COLORS["green"]
        elif "image_id" in packet:
            total = packet.get("fragment_total") or 0
            num = packet.get("fragment_num", 0)
            row["detail"] = f"изображение №{packet['image_id']}: фрагмент {num + 1}/{total}"
            row["status_color"] = COLORS["blue"]
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


FIELD_MAP = [
    ("0–5", "Адрес получателя", "destination", 0, 6, "#5794f2"),
    ("6", "Адрес подстанций получателя", "destination_ssid", 6, 7, "#82b5e8"),
    ("7–12", "Позывной спутника", "source", 7, 13, "#73bf69"),
    ("13", "Адрес подстанций отправителя", "source_ssid", 13, 14, "#9ac488"),
    ("14", "Поле управления", "control", 14, 15, "#8d9aa4"),
    ("15", "Идентификатор протокола", "pid", 15, 16, "#b0bec5"),
    ("16", "Тип пакета (0x25)", "packet_type", 16, 17, "#ffcb57"),
    ("17", "Подтип пакета", "subtype_name", 17, 18, "#ffd173"),
]


def fmt_hex_byte(value: Any) -> str:
    """Форматирует байтовое поле как числовое значение с основанием 16 (0xNN)."""
    return f"0x{value:02X}" if isinstance(value, int) else str(value)


def build_hexdump(decoded: dict[str, Any]) -> dict[str, Any]:
    """Панель постраничного разбора: байты кадра с выделением полей и таблицей разбора."""
    raw = decoded.get("raw_hex", "")
    tokens = raw.split()
    fields: list[dict[str, Any]] = []
    if "image_id" in decoded:
        fields = [
            {"offset": "18–19", "label": "Идентификатор изображения", "value": decoded["image_id"], "start": 18, "end": 20, "color": "#ffa65c"},
            {"offset": "20–21", "label": "Номер фрагмента", "value": decoded["fragment_num"], "start": 20, "end": 22, "color": "#e8a33d"},
            {"offset": "22–23", "label": "Всего фрагментов", "value": decoded["fragment_total"], "start": 22, "end": 24, "color": "#cc8038"},
            {"offset": "24–71", "label": "Данные изображения (48 байт)", "value": "…", "start": 24, "end": 72, "color": "#b877d9"},
        ]
    elif "dataset_id" in decoded:
        fields = [
            {"offset": "18–19", "label": "Идентификатор набора данных", "value": decoded["dataset_id"], "start": 18, "end": 20, "color": "#ffa65c"},
            {"offset": "20", "label": "Номер пакета", "value": decoded["packet_num"], "start": 20, "end": 21, "color": "#e8a33d"},
            {"offset": "21", "label": "Всего пакетов", "value": decoded["packet_total"], "start": 21, "end": 22, "color": "#cc8038"},
            {"offset": "22–27", "label": "Температуры датчиков T1–T6", "value": ", ".join(f"{t:+d}°C" for t in decoded["temperatures_c"]), "start": 22, "end": 28, "color": "#73bf69"},
            {"offset": "28", "label": "Состояние двигателя", "value": f"0x{decoded['engine_state']:02X}", "start": 28, "end": 29, "color": "#f2cc5f"},
        ]
        position = 29
        for drum in decoded.get("drums", []):
            fields.append({"offset": str(position), "label": f"Идентификатор барабана №{drum['drum_id']}", "value": drum["drum_id"], "start": position, "end": position + 1, "color": "#56a6c4"})
            fields.append({"offset": f"{position + 1}–{position + 20}", "label": f"Пробы барабана №{drum['drum_id']} (10 × 2 байта)", "value": ", ".join(map(str, drum["samples"])), "start": position + 1, "end": position + 21, "color": "#3e7d94"})
            position += 21
        fields.append({"offset": "71", "label": "Резерв", "value": f"0x{decoded.get('reserved_hex', '00')}", "start": 71, "end": 72, "color": "#8d9aa4"})
    header = [
        {
            "offset": item[0],
            "label": item[1],
            "value": fmt_hex_byte(decoded.get(item[2], "")) if item[2].endswith(("_ssid", "pid", "control")) else decoded.get(item[2], ""),
            "start": item[3],
            "end": item[4],
            "color": item[5],
        }
        for item in FIELD_MAP
    ]
    return {"bytes": tokens, "fields": header + fields}


def ingest_hex(hex_text: str, database_path: Path = DEFAULT_DATABASE) -> dict[str, Any]:
    """Декодирует HEX-кадр и сохраняет его в архив; возвращает разобранный пакет."""
    frame = parse_hex(hex_text)
    decoded = decode_frame(frame)
    record_id = save_packet(database_path, decoded, frame)
    moment = datetime.now(timezone.utc)
    decoded["record_id"] = record_id
    decoded["saved_at"] = moment.isoformat()
    decoded["_ts_ms"] = int(moment.timestamp() * 1000)
    decoded["_time"] = moment.strftime("%Y-%m-%d %H:%M:%S")
    return decoded
