#!/usr/bin/env python3
"""Вспомогательный скрипт: сохранить JSON дашборда Grafana в telemetry.db.

Позволяет вывести реальные (а не придуманные) панели Grafana на локальном
дашборде CubeSat XXV: экспортируйте dashboard JSON из Grafana
(Dashboard settings → JSON model) и сохраните его:

    python save_grafana_dashboard.py <file.json> [uid]

После этого в templates/_panels.html блок «Grafana» может читать модели
панелей из таблицы grafana_dashboard и рендерить их как iframe/собственные
виджеты.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    source = Path(sys.argv[1])
    uid = sys.argv[2] if len(sys.argv) > 2 else source.stem
    db_path = Path(__import__("os").environ.get("TELEMETRY_DB", "telemetry.db"))

    model = json.loads(source.read_text(encoding="utf-8"))
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS grafana_dashboard (
                uid TEXT PRIMARY KEY,
                title TEXT,
                model_json TEXT NOT NULL,
                saved_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            "INSERT OR REPLACE INTO grafana_dashboard (uid, title, model_json) VALUES (?, ?, ?)",
            (uid, model.get("title", uid), json.dumps(model, ensure_ascii=False)),
        )
        connection.commit()
    print(f"Дашборд '{model.get('title', uid)}' (uid={uid}) сохранён в {db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
