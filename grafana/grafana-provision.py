#!/usr/bin/env python3
"""Разворачивает Grafana локально (без Docker) и провижинит её для CubeSat XXV.

Делает всё в одну команду:
    python grafana/grafana-provision.py            # setup + запуск сервера
    python grafana/grafana-provision.py --setup-only   # только подготовка

Шаги:
  1. Скачивает portable-архив Grafana OSS в grafana/bin (если ещё не скачан).
  2. Ставит плагин marcusolsson-json-datasource — он читает поле decoded_json
     из таблицы packet архива telemetry.db напрямую (без доп. колонок).
  3. Ждёт готовности HTTP API, затем через /api/dashboards/db загружает
     РЕАЛЬНЫЕ дашборды Grafana из grafana/dashboards/*.json
     (созданы по той же модели панелей, что видит пользователь в UI Grafana:
      Stat / Gauge / Timeseries / BarGauge / Table, datasource = SQLite).
  4. Запускает grafana-server (порт GRAFANA_PORT, по умолчанию 3000).

FastAPI-дашборд (app.py) подхватывает Grafana автоматически: блок
«Grafana · встроенные дашборды» показывает эти же дашборды iframe-ами
(kiosk-режим), либо их можно открыть напрямую на http://localhost:3000.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

GRAFANA_VERSION = os.environ.get("GRAFANA_VERSION", "11.6.1")
ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
DOWNLOAD_URL = f"https://dl.grafana.com/oss/release/grafana-{GRAFANA_VERSION}.linux-{ARCH.get('', 'amd64')}.tar.gz"

BASE_DIR = Path(__file__).resolve().parent          # <repo>/grafana
PROJECT_ROOT = BASE_DIR.parent                       # <repo>
BIN_DIR = BASE_DIR / "bin"
CURRENT_LINK = BIN_DIR / "current"
DASHBOARDS_DIR = BASE_DIR / "dashboards"
CONFIG_FILE = BASE_DIR / "config" / "grafana.ini"

PORT = int(os.environ.get("GRAFANA_PORT", "3000"))
HOST = os.environ.get("GRAFANA_HOST", "127.0.0.1")
ADMIN_USER = os.environ.get("GRAFANA_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("GRAFANA_ADMIN_PASSWORD", "admin")
DASHBOARD_NAMES = ["cubesat-overview", "cubesat-temperatures", "cubesat-drums", "cubesat-images"]
TELEMETRY_DB = Path(os.environ.get("TELEMETRY_DB", str(PROJECT_ROOT / "telemetry.db")))
if not TELEMETRY_DB.is_absolute():
    TELEMETRY_DB = (PROJECT_ROOT / TELEMETRY_DB).resolve()


def api(path: str, payload: dict | None = None, method: str | None = None) -> dict:
    """Запрос к HTTP-API Grafana под admin-учёткой."""
    request = urllib.request.Request(
        f"http://{HOST}:{PORT}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Basic " + _basic(ADMIN_USER, ADMIN_PASSWORD),
        },
        method=method or ("POST" if payload is not None else "GET"),
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read()
        return json.loads(body) if body else {}


def _basic(user: str, password: str) -> str:
    import base64
    return base64.b64encode(f"{user}:{password}".encode()).decode()


def wait_for_grafana(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            health = api("/api/health")
            if health.get("database") in ("ok", "enabled"):
                return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(1.0)
    return False


def download_grafana() -> Path:
    """Скачивает и распаковывает portable-архив Grafana; возвращает путь к bin/grafana."""
    binary = CURRENT_LINK / "bin" / "grafana"
    if binary.exists():
        print(f"[1/4] Grafana {GRAFANA_VERSION} уже установлена: {binary}")
        return binary
    arch = ARCH.get(shutil.os.uname().machine, "amd64")
    url = f"https://dl.grafana.com/oss/release/grafana-{GRAFANA_VERSION}.linux-{arch}.tar.gz"
    print(f"[1/4] Скачиваю Grafana {GRAFANA_VERSION} ({arch}) …")
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=300) as response:
        archive_bytes = response.read()
    with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as tar:
        members = [m for m in tar.getmembers()]
        root_prefix = members[0].name.split("/")[0]
        tar.extractall(path=BIN_DIR, filter="data")
    extracted = BIN_DIR / root_prefix
    if CURRENT_LINK.is_symlink() or CURRENT_LINK.exists():
        CURRENT_LINK.unlink()
    CURRENT_LINK.symlink_to(extracted.name)
    print(f"       Распаковано в {extracted}")
    return CURRENT_LINK / "bin" / "grafana"


def install_plugin(grafana_bin: Path) -> None:
    """Ставит плагины: SQLite datasource + JSON datasource (decoded_json напрямую)."""
    plugins_dir = BASE_DIR / "data" / "plugins"
    wanted = ["frser-sqlite-datasource", "marcusolsson-json-datasource"]
    missing = [name for name in wanted if not (plugins_dir / name).exists()]
    if not missing:
        print("[2/4] Плагины уже установлены.")
        return
    print(f"[2/4] Устанавливаю плагины Grafana: {', '.join(missing)} …")
    env = dict(os.environ)
    env["GF_PATHS_DATA"] = str(BASE_DIR / "data")
    env["GF_PATHS_PLUGINS"] = str(plugins_dir)
    for name in missing:
        result = subprocess.run(
            [str(grafana_bin), "cli", "--homepath", str(CURRENT_LINK), "plugins", "install", name],
            env=env,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
        )
        combined = result.stdout + result.stderr
        if result.returncode != 0 and "already installed" not in combined:
            print(f"       ! {name}: {combined.strip()[-300:]}")
            continue
        print(f"       ✔ {name}")
        # CLI может положить плагин в дефолтный /var/lib/grafana — переносим в наш data.
        default_dir = Path("/var/lib/grafana/plugins") / name
        if default_dir.exists() and not (plugins_dir / name).exists():
            shutil.move(str(default_dir), str(plugins_dir / name))


def ensure_telemetry_view_columns() -> None:
    """Создаёт в архиве представления packet_flat и drum_samples для запросов Grafana.

    Декодер пишет только decoded_json; представления разворачивают нужные поля
    через json_extract, чтобы дашборды работали на стандартном SQLite без
    изменения схемы декодера.
    """
    import sqlite3
    if not TELEMETRY_DB.exists():
        print(f"       ! Архив {TELEMETRY_DB} не найден — сначала запустите seed_data.py или передайте кадр.")
        return
    connection = sqlite3.connect(TELEMETRY_DB)
    try:
        connection.execute(
            """
            CREATE VIEW IF NOT EXISTS packet_flat AS
            SELECT
                id                                   AS record_id,
                packet_type,
                source,
                destination,
                received_at,
                CAST(json_extract(decoded_json, '$.temperatures_c[0]') AS INTEGER) AS t1,
                CAST(json_extract(decoded_json, '$.temperatures_c[1]') AS INTEGER) AS t2,
                CAST(json_extract(decoded_json, '$.temperatures_c[2]') AS INTEGER) AS t3,
                CAST(json_extract(decoded_json, '$.temperatures_c[3]') AS INTEGER) AS t4,
                CAST(json_extract(decoded_json, '$.temperatures_c[4]') AS INTEGER) AS t5,
                CAST(json_extract(decoded_json, '$.temperatures_c[5]') AS INTEGER) AS t6,
                CAST(json_extract(decoded_json, '$.engine_state')      AS INTEGER) AS engine_state,
                CAST(json_extract(decoded_json, '$.engine_overheat')   AS INTEGER) AS engine_overheat,
                CAST(json_extract(decoded_json, '$.engine_undercool')  AS INTEGER) AS engine_undercool,
                CAST(json_extract(decoded_json, '$.image_id')           AS INTEGER) AS image_id,
                CAST(json_extract(decoded_json, '$.fragment_num')       AS INTEGER) AS fragment_num,
                CAST(json_extract(decoded_json, '$.fragment_total')     AS INTEGER) AS fragment_total,
                CAST(json_extract(decoded_json, '$.dataset_id')         AS INTEGER) AS dataset_id
            FROM packet
            """
        )
        # XXV-01 несёт барабаны №1–2 (slots 0,1), XXV-02 — барабан №3 (slot 0).
        for drum_index, slot in ((1, 0), (2, 1), (3, 0)):
            columns = ",\n                ".join(
                f"CAST(json_extract(decoded_json, '$.drums[{slot}].samples[{i}]') AS INTEGER) AS s{i}"
                for i in range(10)
            )
            connection.execute(
                f"""
                CREATE VIEW IF NOT EXISTS drum_{drum_index}_samples AS
                SELECT
                    id AS record_id,
                    strftime('%Y-%m-%dT%H:%M:%SZ', received_at) AS time,
                    received_at,
                    packet_type,
                    {columns}
                FROM packet
                WHERE CAST(json_extract(decoded_json, '$.drums[{slot}].drum_id') AS INTEGER) = {drum_index}
                """
            )
        connection.commit()
    finally:
        connection.close()


def gen_dashboard_model(name: str) -> dict:
    """Подтягивает генератор дашбордов и возвращает свежую модель dashboard JSON."""
    sys.path.insert(0, str(BASE_DIR))
    import importlib

    generator = importlib.import_module("gen_dashboards")
    importlib.reload(generator)
    return generator.build_dashboard(name)


def ensure_file_provider() -> None:
    """File-provisioning перекрывает API-дашборды — отключаем его при импорте через API."""
    provider_file = BASE_DIR / "provisioning" / "dashboards" / "cubesat.yaml"
    if provider_file.exists():
        text = provider_file.read_text(encoding="utf-8")
        if not text.lstrip().startswith("#"):
            provider_file.write_text("# " + text.replace("\n", "\n# "), encoding="utf-8")


def import_dashboards() -> list[str]:
    """Загружает реальные dashboard JSON (генератор grafana/gen_dashboards.py)
    через HTTP-API Grafana /api/dashboards/db; возвращает список uid."""
    ensure_file_provider()
    imported: list[str] = []
    for name in DASHBOARD_NAMES:
        model = gen_dashboard_model(name)
        model.pop("id", None)
        payload = {"dashboard": model, "folderUid": "", "overwrite": True,
                   "message": "provisioned by grafana-provision.py"}
        try:
            api("/api/dashboards/db", payload)
            imported.append(model.get("uid", name))
            print(f"       ✔ дашборд «{model.get('title', name)}» (uid={model.get('uid')})")
        except (urllib.error.HTTPError, urllib.error.URLError) as error:
            detail = ""
            if isinstance(error, urllib.error.HTTPError):
                detail = error.read().decode(errors="replace")[:300]
            print(f"       ! {name}: {error} {detail}")
    return imported


def server_process(detached: bool = False) -> subprocess.Popen:
    """Запускает grafana-server с нашим grafana.ini и окружением provisioning."""
    env = dict(os.environ)
    env.setdefault("GF_PATHS_PROVISIONING", str(BASE_DIR / "provisioning"))
    env.setdefault("GRAFANA_HOME", str(BASE_DIR))
    env.setdefault("TELEMETRY_DB", str(TELEMETRY_DB))
    env["GF_SERVER_HTTP_PORT"] = str(PORT)
    command = [
        str(CURRENT_LINK / "bin" / "grafana"), "server",
        "--config", str(CONFIG_FILE),
        "--homepath", str(CURRENT_LINK),
    ]
    logs = open(BASE_DIR / "logs" / "grafana.log", "ab")
    if detached:
        return subprocess.Popen(command, env=env, stdout=logs, stderr=logs, start_new_session=True)
    return subprocess.Popen(command, env=env, stdout=logs, stderr=logs)


def port_open() -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((HOST, PORT)) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-only", action="store_true", help="подготовить всё, но сервер не запускать")
    args = parser.parse_args()

    grafana_bin = download_grafana()
    install_plugin(grafana_bin)
    ensure_telemetry_view_columns()

    already_running = port_open()
    process = None
    if not already_running:
        print(f"[3/4] Запускаю grafana-server на http://{HOST}:{PORT} …")
        process = server_process()
    else:
        print(f"[3/4] На порту {PORT} уже работает Grafana — использую её.")

    if not wait_for_grafana():
        print("    ! Grafana не ответила на API-запросы — смотрите grafana/logs/grafana.log")
        return 1
    print("    API Grafana готов.")

    print("[4/4] Импортирую дашборды Grafana из grafana/dashboards/ …")
    uids = import_dashboards()

    if args.setup_only:
        if process:
            process.terminate()
        print("Setup-only: сервер остановлен, дашборды импортированы.")
        return 0

    if process:
        print()
        print(f"Grafana запущена: http://localhost:{PORT}  (admin/admin, viewer анонимно)")
        print("Ctrl+C — остановить сервер.")
        try:
            process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait(timeout=10)
    else:
        print(f"Grafana доступна: http://localhost:{PORT}; uid дашбордов: {', '.join(uids)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
