#!/usr/bin/env python3
"""Генератор демонстрационных кадров телеметрии CubeSat XXV.

Строго по таблице «СТРУКТУРА ПАКЕТА ДЛЯ ТИПА XXV» формирует 20 пакетов:
  * 15 научных (8 × XXV-01 и 7 × XXV-02) — один 12-часовой сеанс, ID набора 0x04D2;
  * 5 изображений (XXV-03) — два изображения: №0x0007 (3 фрагмента) и №0x0008 (2 фрагмента).

Монотонность данных (обязательное требование): показатели не уменьшаются от
пакета к пакету — температуры растут ступенями (шаг +1…+3 °C) либо стоят,
пробы барабанов растут плавно (уровень только увеличивается, небольшой разброс
допускается лишь между соседними пробами внутри одного пакета), состояние
двигателя во всех пакетах — норма (0x00).

Каждый кадр декодируется через decoder.py и сохраняется в SQLite-архив
telemetry.db (таблица packet).

Использование:
    python seed_data.py
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from peewee import SqliteDatabase

from decoder import (
    DEFAULT_DATABASE,
    decode_frame,
    save_packet,
)

SEED = 2026_10_06
SCIENCE_PACKETS = 15          # XXV-01 (барабаны №1+№2) и XXV-02 (барабан №3)
IMAGE_PACKETS = 5             # XXV-03
DATASET_ID = 0x04D2           # уникальный ID текущего 12-часового сеанса
TOTAL_PER_SESSION = 20        # общее количество пакетов сеанса (поле 21 = 0x14)
DESTINATION_SSID_BYTE = 0x60  # SSID получателя по таблице
SOURCE_SSID_BYTE = 0xE1       # SSID отправителя по таблице
PID_BYTE = 0xF0               # ID протокола по таблице
TEMP_START_C = (-12, -9, -7, -4, -2, 1)   # стартовые T1–T6, дальше только рост
DRUM_START = {1: 1800, 2: 2100, 3: 2400}  # стартовые уровни проб, дальше только рост


def ax25_callsign(callsign: str, width: int = 6) -> bytes:
    """Кодирует позывной в AX.25: символы со сдвигом влево на один бит."""
    padded = callsign.upper().ljust(width)
    return bytes((ord(char) << 1) & 0xFF for char in padded[:width])


class MonotonicSource:
    """Источник монотонно невозубывающих показателей для всего сеанса."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.temps = list(TEMP_START_C)
        self.levels = dict(DRUM_START)

    def next_temperatures(self) -> list[int]:
        """Температуры T1–T6: каждый датчик растёт ступенями (+1…+3 °C) либо стоит."""
        grown = []
        for value in self.temps:
            step = self.rng.choice((0, 1, 1, 2, 2, 3)) if value < 30 else 0
            grown.append(min(value + step, 40))
        self.temps = grown
        return list(grown)

    def next_drum_samples(self, drum_id: int) -> list[int]:
        """10 проб барабана: плавный рост уровня; внутри пакета — малый разброс."""
        level = self.levels[drum_id]
        level += self.rng.randint(25, 70)          # приращение уровня только положительное
        self.levels[drum_id] = level
        jitter = 0
        samples = []
        for _ in range(10):
            jitter = max(-15, min(15, jitter + self.rng.randint(-8, 8)))
            samples.append(max(0, min(65535, level + jitter)))
        return samples


def base_frame() -> bytearray:
    """Заголовок AX.25 UI по таблице: смещения 0–15."""
    frame = bytearray(72)
    frame[0:6] = ax25_callsign("BEACON")          # адрес получателя
    frame[6] = DESTINATION_SSID_BYTE              # SSID получателя 0x60
    frame[7:13] = ax25_callsign("RS92S2")         # позывной спутника
    frame[13] = SOURCE_SSID_BYTE                  # SSID отправителя 0xE1
    frame[14] = 0x03                              # контрольное поле (UI)
    frame[15] = PID_BYTE                          # ID протокола 0xF0
    frame[16] = 0x25                              # тип пакета XXV
    return frame


def build_science_frame(source: MonotonicSource, variant: str, packet_num: int) -> bytes:
    """XXV-01 (температура, двигатель, барабаны №1 и №2) или XXV-02 (барабан №3)."""
    frame = base_frame()
    frame[17] = 0x01                              # подтип: научные данные
    frame[18:20] = DATASET_ID.to_bytes(2, "big")  # ID набора данных (один сеанс)
    frame[20] = packet_num                        # номер пакета
    frame[21] = TOTAL_PER_SESSION                 # общее количество пакетов
    for index, temp in enumerate(source.next_temperatures()):
        frame[22 + index] = temp & 0xFF           # 6 измерений по 1 байту (знаковое)
    frame[28] = 0x00                              # состояние двигателя: норма
    if variant == "XXV-01":
        frame[29] = 0x01                          # идентификатор барабана №1
        for i, sample in enumerate(source.next_drum_samples(1)):
            frame[30 + i * 2: 32 + i * 2] = sample.to_bytes(2, "big")
        frame[50] = 0x02                          # идентификатор барабана №2
        for i, sample in enumerate(source.next_drum_samples(2)):
            frame[51 + i * 2: 53 + i * 2] = sample.to_bytes(2, "big")
        frame[71] = 0x00                          # резерв
    else:  # XXV-02
        frame[29] = 0x03                          # идентификатор барабана №3
        for i, sample in enumerate(source.next_drum_samples(3)):
            frame[30 + i * 2: 32 + i * 2] = sample.to_bytes(2, "big")
        frame[50:72] = bytes(22)                  # резерв 22 байта (смещения 50–71)
    return bytes(frame)


def build_image_frame(rng: random.Random, image_id: int, fragment: int, total: int) -> bytes:
    """XXV-03: ID изображения, номер фрагмента 0…N−1, всего N фрагментов, 48 байт данных."""
    frame = base_frame()
    frame[17] = 0x02                              # подтип: изображение
    frame[18:20] = image_id.to_bytes(2, "big")    # ID изображения
    frame[20:22] = fragment.to_bytes(2, "big")    # номер фрагмента
    frame[22:24] = total.to_bytes(2, "big")       # общее количество фрагментов
    for index in range(48):                       # последовательный фрагмент изображения
        frame[24 + index] = rng.randint(0, 255)
    return bytes(frame)


def build_session() -> list[tuple[bytes, timedelta]]:
    """Собирает все 20 кадров сеанса с временными метками приёма (по возрастанию)."""
    rng = random.Random(SEED)
    source = MonotonicSource(rng)

    variants = ["XXV-01", "XXV-02"] * 7 + ["XXV-01"]      # 8 × XXV-01, 7 × XXV-02
    frames: list[tuple[str, bytes]] = [
        (variant, build_science_frame(source, variant, packet_num=index + 1))
        for index, variant in enumerate(variants)
    ]
    images = [(0x0007, 0, 3), (0x0007, 1, 3), (0x0007, 2, 3), (0x0008, 0, 2), (0x0008, 1, 2)]
    frames.extend(("XXV-03", build_image_frame(rng, *image)) for image in images)

    # Интервалы приёма 3–7 минут; сеанс заканчивается «сейчас».
    gaps = [rng.randint(3, 7) for _ in frames]
    total_minutes = sum(gaps)
    moments: list[tuple[bytes, timedelta]] = []
    clock = total_minutes
    now = datetime.now(timezone.utc)
    for (variant, frame), gap in zip(frames, gaps):
        clock -= gap
        moments.append((frame, now - timedelta(minutes=clock)))
    return moments


def reset_database(database_path: Path) -> None:
    """Пересоздаёт архив, чтобы в нём лежали ровно 20 пакетов нового сеанса."""
    if database_path.exists():
        database_path.unlink()
    database = SqliteDatabase(database_path)
    database.connect(reuse_if_open=True)
    try:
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
    finally:
        database.close()


def main() -> int:
    database_path = DEFAULT_DATABASE
    reset_database(database_path)
    saved = 0
    for frame, moment in build_session():
        decoded = decode_frame(frame)
        record_id = save_packet(database_path, decoded, frame)
        database = SqliteDatabase(database_path)
        database.connect(reuse_if_open=True)
        try:
            database.execute_sql(
                "UPDATE packet SET received_at = ? WHERE id = ?",
                [moment.strftime("%Y-%m-%d %H:%M:%S.%f"), record_id],
            )
        finally:
            database.close()
        saved += 1
    science = sum(1 for f, _ in build_session() if f[17] == 0x01)
    print(f"Записано пакетов: {saved} (научных: {science}, изображений: {saved - science}) → {database_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
