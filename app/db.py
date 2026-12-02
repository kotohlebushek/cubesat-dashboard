from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path
from peewee import BlobField, CharField, DateTimeField, Model, SqliteDatabase

DB_PATH = Path(__file__).resolve().parent.parent / "telemetry.db"
db = SqliteDatabase(str(DB_PATH))

class Packet(Model):
    packet_type = CharField(max_length=12)
    source = CharField(max_length=6)
    destination = CharField(max_length=6)
    received_at = DateTimeField(default=lambda: datetime.now(timezone.utc))
    decoded_json = CharField()
    raw_frame = BlobField()
    class Meta:
        database = db
        table_name = "packet"

def init_db():
    db.connect(reuse_if_open=True)
    db.create_tables([Packet], safe=True)

def save_packet(decoded: dict, frame: bytes, received_at=None) -> int:
    init_db()
    row = Packet.create(packet_type=decoded["packet_type"], source=decoded["source"],
        destination=decoded["destination"],
        received_at=received_at or datetime.now(timezone.utc),
        decoded_json=json.dumps(decoded, ensure_ascii=False, sort_keys=True), raw_frame=frame)
    return row.id

def _ts(v) -> datetime:
    if isinstance(v, datetime):
        m = v
    else:
        try:
            m = datetime.fromisoformat(str(v).replace(" ", "T", 1))
        except ValueError:
            return datetime.now(timezone.utc)
    return (m.replace(tzinfo=timezone.utc) if m.tzinfo is None else m).astimezone(timezone.utc)

def all_packets(limit=5000):
    init_db()
    return list(Packet.select().order_by(Packet.id.desc()).limit(limit))
