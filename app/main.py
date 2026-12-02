from __future__ import annotations
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from app import db as dbmod
from app.decode import decode_frame, parse_hex

BASE = Path(__file__).resolve().parent.parent
app = FastAPI(title="OrbitLab Monitor")
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE / "templates"))

class Ingest(BaseModel):
    hex: str

def eng_label(d: dict) -> str:
    oh, uc = d.get("engine_overheat"), d.get("engine_undercool")
    if oh and uc:
        return "Перегрев и переохлаждение"
    if oh:
        return "Перегрев"
    if uc:
        return "Переохлаждение"
    return "Норма"

def eng_code(d: dict) -> int:
    if d.get("engine_overheat"):
        return 1
    if d.get("engine_undercool"):
        return -1
    return 0

SEG_COLORS = {"ax25": "#4c6ef5", "head": "#7048e8", "temp": "#e67700",
              "eng": "#c92a2a", "drum": "#2b8a3e", "rsv": "#868e96"}

def segments_for(d: dict) -> list[dict]:
    segs = [
        {"label": "Заголовок AX.25", "range": [0, 15], "color": SEG_COLORS["ax25"]},
        {"label": "Тип/подтип XXV", "range": [16, 17], "color": SEG_COLORS["head"]},
        {"label": "Сеанс снятия проб", "range": [18, 21], "color": SEG_COLORS["head"]},
        {"label": "Температура полезной нагрузки", "range": [22, 27], "color": SEG_COLORS["temp"]},
        {"label": "Состояние шагового двигателя", "range": [28, 28], "color": SEG_COLORS["eng"]},
    ]
    drums = d.get("drums", [])
    if drums:
        if len(drums) == 1 and drums[0]["drum_id"] == 3:
            segs.append({"label": "Барабан №3", "range": [29, 49], "color": SEG_COLORS["drum"]})
            segs.append({"label": "Не используется", "range": [50, 70], "color": SEG_COLORS["rsv"]})
        else:
            segs.append({"label": "Барабан №1", "range": [29, 49], "color": SEG_COLORS["drum"]})
            if len(drums) > 1:
                segs.append({"label": f"Барабан №{drums[1]['drum_id']}", "range": [50, 70], "color": SEG_COLORS["drum"]})
    segs.append({"label": "Резерв", "range": [71, 71], "color": SEG_COLORS["rsv"]})
    return segs

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "dashboard.html")

@app.get("/api/overview")
def overview():
    rows = dbmod.all_packets(1)
    if not rows:
        return {"count": 0, "last": None}
    r = rows[0]
    d = json.loads(r.decoded_json)
    tc = d.get("temperatures_c") or []
    avg = round(sum(tc) / len(tc), 1) if tc else None
    return {"count": dbmod.Packet.select().count(), "last": {
        "id": r.id, "packet_type": r.packet_type, "received_at": dbmod._ts(r.received_at).isoformat(),
        "temperatures_c": tc, "temp_avg": avg, "engine_label": eng_label(d),
        "engine_state": d.get("engine_state"), "dataset_id": d.get("dataset_id")}}

@app.get("/api/series")
def series(limit: int = 500):
    rows = list(reversed(dbmod.all_packets(limit)))
    t, avg, eng = [], [], []
    dh: dict[int, dict] = {1: {"t": [], "rows": [[] for _ in range(10)]},
                           2: {"t": [], "rows": [[] for _ in range(10)]},
                           3: {"t": [], "rows": [[] for _ in range(10)]}}
    for r in rows:
        d = json.loads(r.decoded_json)
        iso = dbmod._ts(r.received_at).isoformat()
        t.append(iso)
        tc = d.get("temperatures_c") or []
        avg.append(round(sum(tc) / len(tc), 2) if tc else None)
        eng.append(eng_code(d))
        for g in d.get("drums", []):
            sm = list(g.get("samples") or [])
            if len(sm) == 10:
                did = g["drum_id"]
                if did in dh:
                    dh[did]["t"].append(iso)
                    for i, v in enumerate(sm):
                        dh[did]["rows"][i].append(v)
    vals = [v for v in avg if v is not None]
    lo, hi = (min(vals), max(vals)) if vals else (0, 1)
    pad = max((hi - lo) * 0.2, 1)
    last_drums = (json.loads(rows[-1].decoded_json).get("drums", []) if rows else [])
    return {"t": t, "t_avg": avg, "eng": eng, "drums": {str(k): v for k, v in dh.items()}, "gauge": {"min": math.floor(lo - pad), "max": math.ceil(hi + pad),
            "last": avg[-1] if avg else None}, "last_drums": last_drums}

@app.get("/api/packets")
def packets(page: int = 1, per_page: int = 15):
    q = dbmod.Packet.select().order_by(dbmod.Packet.id.desc())
    total = q.count()
    pages = max(math.ceil(total / per_page), 1)
    page = min(max(page, 1), pages)
    items = []
    for r in q.paginate(page, per_page):
        d = json.loads(r.decoded_json)
        tc = d.get("temperatures_c") or []
        items.append({"id": r.id, "packet_type": r.packet_type,
            "received_at": dbmod._ts(r.received_at).isoformat(),
            "dataset_id": d.get("dataset_id"), "temp_avg": round(sum(tc)/len(tc), 1) if tc else None,
            "engine_label": eng_label(d)})
    return {"items": items, "total": total, "pages": pages, "page": page}

@app.get("/api/packet/{rid}")
def packet_detail(rid: int):
    try:
        r = dbmod.Packet.get_by_id(rid)
    except dbmod.Packet.DoesNotExist:
        raise HTTPException(404, "кадр не найден")
    d = json.loads(r.decoded_json)
    raw = bytes(r.raw_frame).hex(" ").upper().split(" ")
    tc = d.get("temperatures_c") or []
    return {"id": r.id, "packet_type": r.packet_type,
        "received_at": dbmod._ts(r.received_at).isoformat(), "decoded": d,
        "raw_bytes": raw, "segments": segments_for(d),
        "temp_avg": round(sum(tc)/len(tc), 2) if tc else None, "engine_label": eng_label(d)}

@app.post("/api/ingest")
def ingest(body: Ingest):
    try:
        frame = parse_hex(body.hex)
        decoded = decode_frame(frame)
    except ValueError as e:
        raise HTTPException(400, str(e))
    rid = dbmod.save_packet(decoded, frame)
    return {"id": rid, "packet_type": decoded["packet_type"]}
