"""Seed telemetry.db with synthetic XXV-01/02 science frames."""
from __future__ import annotations
import argparse, random
from datetime import datetime, timedelta, timezone

def _callsign(s: str) -> bytes:
    s = (s.upper() + "      ")[:6]
    return bytes((ord(c) << 1) & 0xFF for c in s)

def build_frame(dst="GND", src="RS92S", dsid=1, pnum=0, ptot=1, temps=(20,21,22,23,24,25),
                eng=0, drums=((1,1000),(2,2000)), spread=None) -> bytes:
    f = bytearray(72)
    f[0:6] = _callsign(dst); f[6] = 0x60
    f[7:13] = _callsign(src); f[13] = 0x61
    f[14] = 0x03; f[15] = 0xF0
    f[16] = 0x25; f[17] = 0x01
    f[18:20] = dsid.to_bytes(2, "big"); f[20] = pnum; f[21] = ptot
    for i, t in enumerate(temps):
        f[22+i] = t & 0xFF
    f[28] = eng
    offs = (29, 50)
    for (did, base), off in zip(drums, offs):
        f[off] = did
        for i in range(10):
            # Коридор пробы: i*250 разносит линии, spread — межкадровый шум.
            jit = (spread[i] if spread else 0) + random.randint(-60, 60)
            val = max(base + i * 250 + jit, 0)
            f[off+1+i*2:off+3+i*2] = val.to_bytes(2, "big")
    return bytes(f)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--hours", type=float, default=24)
    a = ap.parse_args()
    from app import db as dbmod
    from app.decode import decode_frame
    random.seed(42)
    now = datetime.now(timezone.utc)
    walk = {1: 0, 2: 0, 3: 0}
    for i in range(a.n):
        ts = now - timedelta(hours=a.hours) + (timedelta(hours=a.hours) / a.n) * i
        drift = int(8 * (i / max(a.n-1, 1))) - 4
        temps = tuple(20 + drift + random.randint(-2, 2) + j for j in range(6))
        eng = (1 if random.random() < 0.05 else 0) | (2 if random.random() < 0.03 else 0)
        # Накопление показаний барабанов: старт с 0, рост до тысяч, иногда плато.
        # Разброс между пробами: у каждой пробы свой коридор + шум, чтобы линии не сливались.
        for did, cap in ((1, 4500), (2, 5200), (3, 3800)):
            step = random.choice([0, 0, 40, 80, 120, 200])
            walk[did] = min(walk[did] + step, cap)
        spread = [random.randint(-120, 120) for _ in range(10)]
        if i % 3 == 2:  # XXV-02 drum 3
            frame = build_frame(dsid=i//3+1, pnum=0, ptot=1, temps=temps, eng=eng, drums=((3, walk[3]),), spread=spread)
            frame = bytearray(frame); frame[50:70] = b"\x00"*20; frame = bytes(frame)
        else:
            frame = build_frame(dsid=i//3+1, temps=temps, eng=eng, drums=((1, walk[1]), (2, walk[2])), spread=spread)
        dbmod.save_packet(decode_frame(frame), frame, received_at=ts)
    print(f"seeded {a.n} packets -> {dbmod.DB_PATH}")

if __name__ == "__main__":
    main()
