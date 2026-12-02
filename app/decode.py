"""Pure decode helpers for 72-byte XXV frames (no CLI)."""
from __future__ import annotations
import re
FRAME_SIZE = 72
XXV_TYPE = 0x25
HEX_BYTE = re.compile(r"^[0-9a-fA-F]{2}$")

def decode_callsign(v: bytes) -> str:
    return "".join(chr(b >> 1) for b in v).rstrip()

def decode_ssid(v: int) -> int:
    return (v >> 1) & 0x0F

def to_signed(v: int) -> int:
    return v - 256 if v >= 128 else v

def parse_hex(text: str) -> bytes:
    tokens = text.split()
    if len(tokens) == 1:
        c = tokens[0].replace("0x", "").replace("0X", "")
        if len(c) % 2:
            raise ValueError("odd hex length")
        tokens = [c[i:i+2] for i in range(0, len(c), 2)]
    if not tokens or any(not HEX_BYTE.fullmatch(t) for t in tokens):
        raise ValueError("bad hex")
    return bytes.fromhex(" ".join(tokens))

def ax25(f: bytes) -> dict:
    return {"destination": decode_callsign(f[0:6]), "destination_ssid": decode_ssid(f[6]),
            "source": decode_callsign(f[7:13]), "source_ssid": decode_ssid(f[13]),
            "control": f[14], "pid": f[15]}

def _samples(f: bytes, off: int):
    return [int.from_bytes(f[o:o+2], "big") for o in range(off, off+20, 2)]

def decode_frame(f: bytes) -> dict:
    if len(f) != FRAME_SIZE:
        raise ValueError(f"need {FRAME_SIZE} bytes")
    if f[16] != XXV_TYPE:
        raise ValueError("not XXV")
    if f[17] != 0x01:
        raise ValueError("v1 supports science subtype 0x01 only")
    temps_raw = list(f[22:28])
    eng = f[28]
    d1 = f[29]; s1 = _samples(f, 30)
    second = d1 != 3 and all(f[o:o+2] != b"\x00\x00" for o in range(50, 70, 2))
    drums = [{"drum_id": d1, "samples": s1}]
    variant = "XXV-02" if d1 == 3 and not second else ("XXV-01" if {d["drum_id"] for d in drums} | ({f[50]} if second else set()) == {1, 2} else "XXV-SCIENCE")
    if second:
        drums.append({"drum_id": f[50], "samples": _samples(f, 51)})
        if {d["drum_id"] for d in drums} == {1, 2}:
            variant = "XXV-01"
    return {**ax25(f), "packet_type": variant, "dataset_id": int.from_bytes(f[18:20], "big"),
            "packet_num": f[20], "packet_total": f[21], "temperatures_raw": temps_raw,
            "temperatures_c": [to_signed(v) for v in temps_raw], "engine_state": eng,
            "engine_overheat": bool(eng & 1), "engine_undercool": bool(eng & 2),
            "drums": drums, "raw_hex": f.hex(" ").upper()}
