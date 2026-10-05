#!/usr/bin/env python3
"""Генератор демонстрационных данных для дашборда CubeSat XXV.

Формирует синтетические 72-байтовые кадры телеметрии (XXV-01, XXV-02, XXV-03),
декодирует их через decoder.py и складывает в SQLite-архив telemetry.db,
имитируя проход спутника с интервалом ~15 секунд за последние N минут.

Использование:
    python seed_data.py [минут] [кол-во_кадров]
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from peewee import SqliteDatabase

from decoder import (
    DEFAULT_DATABASE,
    decode_frame,
    save_packet,
)


def ax25_callsign(callsign: str, width: int = 6) -> bytes:
    """Кодирует позывной в AX.25: символы со сдвигом влево на один бит."""
    padded = callsign.upper().ljust(width)
    return bytes((ord(char) << 1) & 0xFF for char in padded[:width])


def build_science_frame(rng: random.Random, variant: str, packet_num: int, packet_total: int) -> bytes:
    frame = bytearray(72)
    frame[0:6] = ax25_callsign("AA")                      # адрес получателя
    frame[6] = 0x60                                       # SSID получателя (сдвиг)
    frame[7:13] = ax25_callsign("RS92S2")                 # позывной спутника
    frame[13] = 0xE0                                      # SSID отправителя
    frame[14] = 0x03                                      # control (UI)
    frame[15] = 0xCF                                      # pid
    frame[16] = 0x25                                      # тип XXV
    frame[17] = 0x01                                      # подтип: наука
    frame[18:20] = (42).to_bytes(2, "big")                # dataset id
    frame[20] = packet_num
    frame[21] = packet_total
    # Temperatures T1..T6 as signed bytes with a slow diurnal drift.
    base = rng.randint(-8, 12)
    for index in range(6):
        value = max(-40, min(60, base + rng.randint(-6, 6)))
        frame[22 + index] = value & 0xFF
    engine_state = 0x00
    if rng.random() < 0.12:
        engine_state |= 0x01                              # перегрев
    if rng.random() < 0.08:
        engine_state |= 0x02                              # переохлаждение
    frame[28] = engine_state
    if variant == "XXV-01":
        drum_ids = (1, 2)
    else:
        drum_ids = (3,)
    slots = ((29, 30), (50, 51))
    for (id_offset, samples_offset), drum_id in zip(slots, drum_ids):
        frame[id_offset] = drum_id
        level = rng.randint(1500, 3500)
        for index in range(10):
            sample = max(0, min(65535, level + rng.randint(-400, 400)))
            frame[samples_offset + index * 2 : samples_offset + index * 2 + 2] = sample.to_bytes(2, "big")
    if variant == "XXV-02":
        # Барабан №2 отсутствует — его слот заполнен нулями.
        frame[50:71] = bytes(21)
    frame[71] = 0x00
    return bytes(frame)


def build_image_frame(rng: random.Random, image_id: int, fragment: int, total: int) -> bytes:
    frame = bytearray(72)
    frame[0:6] = ax25_callsign("AA")
    frame[6] = 0x60
    frame[7:13] = ax25_callsign("RS92S2")
    frame[13] = 0xE0
    frame[14] = 0x03
    frame[15] = 0xCF
    frame[16] = 0x25
    frame[17] = 0x02                                      # подтип: изображение
    frame[18:20] = image_id.to_bytes(2, "big")
    frame[20:22] = fragment.to_bytes(2, "big")
    frame[22:24] = total.to_bytes(2, "big")
    for index in range(48):
        frame[24 + index] = rng.randint(0, 255)
    return bytes(frame)


def backdate(database_path: Path, minutes_span: int, frames_with_offsets: list[tuple[bytes, timedelta]]) -> None:
    """Переписывает received_at сгенерированных записей на правдоподобный проход спутника."""
    database = SqliteDatabase(database_path)
    database.connect(reuse_if_open=True)
    try:
        now = datetime.now(timezone.utc)
        rows = database.execute_sql("SELECT id FROM packet ORDER BY id").fetchall()
        for (record,), (frame, offset) in zip(rows, frames_with_offsets):
            moment = now - offset
            database.execute_sql(
                "UPDATE packet SET received_at = ? WHERE id = ?",
                [moment.strftime("%Y-%m-%d %H:%M:%S.%f"), record],
            )
    finally:
        database.close()


def main() -> int:
    minutes_span = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 25
    rng = random.Random(seed)
    database_path = DEFAULT_DATABASE
    if database_path.exists():
        database_path.unlink()

    frames: list[tuple[bytes, timedelta]] = []
    step_seconds = max(10, minutes_span * 60 // 90)
    clock = 0
    image_fragments = {7: 0, 8: 0}
    while clock < minutes_span * 60:
        offset = timedelta(seconds=minutes_span * 60 - clock)
        roll = rng.random()
        if roll < 0.55:
            variant = "XXV-01" if rng.random() < 0.65 else "XXV-02"
            frame = build_science_frame(rng, variant, packet_num=rng.randint(1, 20), packet_total=20)
        elif roll < 0.75:
            image_id = 7 if rng.random() < 0.6 else 8
            total = 12 if image_id == 7 else 9
            fragment = image_fragments[image_id] % total
            image_fragments[image_id] += 1
            frame = build_image_frame(rng, image_id, fragment, total)
        else:
            frame = build_science_frame(rng, "XXV-01", packet_num=rng.randint(1, 20), packet_total=20)
        frames.append((frame, offset))
        clock += step_seconds + rng.randint(-3, 6)

    saved = 0
    for frame, _offset in frames:
        decoded = decode_frame(frame)
        save_packet(database_path, decoded, frame)
        saved += 1
    backdate(database_path, minutes_span, frames)
    print(f"Сгенерировано и сохранено кадров: {saved} → {database_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
