#!/usr/bin/env python3
"""Консольный декодер и SQLite-архив 72-байтовых кадров телеметрии CubeSat XXV.

Структура кадра соответствует спецификации «СТРУКТУРА ПАКЕТА ДЛЯ ТИПА XXV»:
  * XXV-01 — научный пакет: температуры, состояние двигателя, барабаны №1 и №2
  * XXV-02 — научный пакет: температуры, состояние двигателя, барабан №3
  * XXV-03 — пакет изображения: ID изображения, номер/всего фрагментов, 48 байт данных
Все многобайтовые поля — big-endian; позывные в кодировке AX.25 (каждый символ
сдвинут влево на один бит); температуры — знаковые байты (дополнительный код).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from peewee import (
    BlobField,
    CharField,
    DateTimeField,
    Model,
    SqliteDatabase,
)

FRAME_SIZE = 72
XXV_TYPE = 0x25
SCIENCE_SUBTYPE = 0x01
IMAGE_SUBTYPE = 0x02
HEX_BYTE = re.compile(r"^[0-9a-fA-F]{2}$")


def decode_callsign(value: bytes) -> str:
    """Декодирует позывной AX.25, символы которого сдвинуты влево на один бит."""
    return "".join(chr(byte >> 1) for byte in value).rstrip()


def encode_ssid(value: int) -> int:
    """Кодирует SSID AX.25 в байт адреса (сдвиг влево на один бит).

    Спецификация XXV задаёт значения SSID непосредственно в байтовом виде
    (0x60 — получатель, 0xE1 — отправитель), поэтому кодирование идемпотентно:
    уже закодированный байт возвращается без изменений.
    """
    if value >= 0x60:
        return value & 0xFF
    return ((value & 0x0F) << 1) | 0x60


def decode_ssid(value: int) -> int:
    """Извлекает SSID AX.25 из байта SSID."""
    return encode_ssid(value)


def to_signed_byte(value: int) -> int:
    """Интерпретирует беззнаковый байт как знаковое значение (дополнительный код)."""
    return value - 256 if value >= 128 else value


def parse_hex(text: str) -> bytes:
    """Разбирает байты, разделённые пробелами, или сплошную HEX-строку чётной длины."""
    tokens = text.split()
    if len(tokens) == 1:
        compact = tokens[0].replace("0x", "").replace("0X", "")
        if len(compact) % 2:
            raise ValueError("HEX-строка должна содержать чётное число символов.")
        tokens = [compact[index : index + 2] for index in range(0, len(compact), 2)]
    if not tokens or any(not HEX_BYTE.fullmatch(token) for token in tokens):
        raise ValueError("HEX-код должен состоять из байтов вида '0D 98 46'.")
    return bytes.fromhex(" ".join(tokens))


def read_frame(args: argparse.Namespace) -> bytes:
    if args.hex_code is not None:
        return parse_hex(args.hex_code)
    try:
        return args.file.read_bytes()
    except OSError as error:
        raise ValueError(f"Не удалось прочитать файл {args.file}: {error}") from error


def decode_frame(frame: bytes) -> dict[str, Any]:
    """Декодирует полный 72-байтовый UI-кадр XXV AX.25 согласно спецификации."""
    if len(frame) != FRAME_SIZE:
        raise ValueError(f"Размер кадра должен быть {FRAME_SIZE} байта, получено: {len(frame)}.")
    if frame[16] != XXV_TYPE:
        raise ValueError(f"Неподдерживаемый тип XXV: 0x{frame[16]:02X}; ожидается 0x25.")

    subtype = frame[17]
    if subtype == SCIENCE_SUBTYPE:
        return decode_science_frame(frame)
    if subtype == IMAGE_SUBTYPE:
        return decode_image_frame(frame)
    raise ValueError(
        f"Неподдерживаемый подтип пакета XXV: 0x{subtype:02X} "
        "(ожидается 0x01 — научные данные или 0x02 — изображение)."
    )


def ax25_fields(frame: bytes) -> dict[str, Any]:
    """Общие поля заголовка UI AX.25 (смещения кадра 0–15)."""
    return {
        "destination": decode_callsign(frame[0:6]),
        "destination_ssid": decode_ssid(frame[6]),
        "source": decode_callsign(frame[7:13]),
        "source_ssid": decode_ssid(frame[13]),
        "control": frame[14],
        "pid": frame[15],
    }


def science_variant(drum_id_1: int | None, drum_id_2: int | None) -> str:
    """Соотносит идентификаторы барабанов с вариантом пакета из спецификации."""
    ids = {drum_id_1, drum_id_2} - {None}
    if ids == {1, 2}:
        return "XXV-01"
    if ids == {3} or (drum_id_1 == 3 and drum_id_2 is None):
        return "XXV-02"
    return "XXV-SCIENCE"


def decode_science_frame(frame: bytes) -> dict[str, Any]:
    """Декодирует научный пакет (подтип 0x01): XXV-01 (барабаны №1+№2) или XXV-02 (барабан №3)."""
    temperatures_raw = list(frame[22:28])
    engine_state = frame[28]

    def samples(offset: int) -> list[int]:
        return [int.from_bytes(frame[o : o + 2], "big") for o in range(offset, offset + 20, 2)]

    drum_id_1 = frame[29]
    drum_samples_1 = samples(30)
    second_drum_possible = drum_id_1 != 3 and all(frame[o : o + 2] != b"\x00\x00" for o in range(50, 70, 2))
    drum_id_2 = frame[50] if second_drum_possible else None
    drum_samples_2 = samples(51) if second_drum_possible else None

    return {
        **ax25_fields(frame),
        "packet_type": science_variant(drum_id_1, drum_id_2),
        "subtype_name": "Научные данные",
        "dataset_id": int.from_bytes(frame[18:20], "big"),
        "packet_num": frame[20],
        "packet_total": frame[21],
        "temperatures_raw": temperatures_raw,
        "temperatures_c": [to_signed_byte(value) for value in temperatures_raw],
        "engine_state": engine_state,
        "engine_overheat": bool(engine_state & 0x01),
        "engine_undercool": bool(engine_state & 0x02),
        "drums": [
            {"drum_id": drum_id, "samples": drum_samples}
            for drum_id, drum_samples in ((drum_id_1, drum_samples_1), (drum_id_2, drum_samples_2))
            if drum_id is not None
        ],
        "reserved_hex": frame[71:72].hex(" ").upper(),
        "raw_hex": frame.hex(" ").upper(),
    }


def decode_image_frame(frame: bytes) -> dict[str, Any]:
    """Декодирует пакет изображения (подтип 0x02): XXV-03."""
    return {
        **ax25_fields(frame),
        "packet_type": "XXV-03",
        "subtype_name": "Изображение",
        "image_id": int.from_bytes(frame[18:20], "big"),
        "fragment_num": int.from_bytes(frame[20:22], "big"),
        "fragment_total": int.from_bytes(frame[22:24], "big"),
        "image_data_len": 48,
        "image_data_hex": frame[24:72].hex(" ").upper(),
        "raw_hex": frame.hex(" ").upper(),
    }


TIMESTAMP_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d",
)


def parse_stored_timestamp(value: Any) -> datetime:
    """Преобразует сохранённое значение ``received_at`` в осознанное время UTC.

    В зависимости от установленной версии peewee и способа создания колонки
    SQLite может вернуть либо объект ``datetime``, либо строку в одном из
    множества форматов ("2026-10-04 22:33:11.599757+00:00", ISO с "T",
    без микросекунд и т. п.). Этот помощник допускает любой из них и никогда
    не бросает исключение: неразбираемое значение заменяется текущим временем.
    """
    moment: datetime | None = None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, int) and not isinstance(value, bool):
        try:
            moment = datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            moment = None
    else:
        text = str(value).strip()
        candidate = text.replace(" ", "T", 1) if " " in text else text
        try:
            moment = datetime.fromisoformat(candidate)
        except ValueError:
            moment = None
        if moment is None:
            for fmt in TIMESTAMP_FORMATS:
                try:
                    moment = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
    if moment is None:
        return datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def database_for(path: Path) -> SqliteDatabase:
    return SqliteDatabase(path)


def packet_model(database: SqliteDatabase) -> type[Model]:
    class Packet(Model):
        packet_type = CharField(max_length=6)
        source = CharField(max_length=6)
        destination = CharField(max_length=6)
        received_at = DateTimeField(default=lambda: datetime.now(timezone.utc))
        decoded_json = CharField()
        raw_frame = BlobField()

    Packet._meta.database = database
    return Packet


def save_packet(database_path: Path, decoded: dict[str, Any], frame: bytes) -> int:
    database = database_for(database_path)
    Packet = packet_model(database)
    database.connect(reuse_if_open=True)
    database.create_tables([Packet], safe=True)
    try:
        row = Packet.create(
            packet_type=decoded["packet_type"],
            source=decoded["source"],
            destination=decoded["destination"],
            decoded_json=json.dumps(decoded, ensure_ascii=False, sort_keys=True),
            raw_frame=frame,
        )
        return row.id
    finally:
        database.close()


def get_packet(database_path: Path, record_id: int) -> dict[str, Any]:
    database = database_for(database_path)
    Packet = packet_model(database)
    database.connect(reuse_if_open=True)
    database.create_tables([Packet], safe=True)
    try:
        try:
            row = Packet.get_by_id(record_id)
        except Packet.DoesNotExist as error:
            raise ValueError(f"Запись с id={record_id} не найдена.") from error
        decoded = json.loads(row.decoded_json)
        decoded["record_id"] = row.id
        decoded["saved_at"] = parse_stored_timestamp(row.received_at).isoformat()
        return decoded
    finally:
        database.close()


def wrap_hex_lines(hex_text: str, per_line: int = 12) -> list[str]:
    """Разбивает HEX-строку с пробелами на строки по `per_line` байт.

    Пустой ввод даёт пустой список (а не одну пустую строку); лишние
    пробелы в исходной строке игнорируются.
    """
    tokens = hex_text.split()
    return [" ".join(tokens[i : i + per_line]) for i in range(0, len(tokens), per_line)]


def engine_state_bits(state: int) -> str:
    """Человекочитаемая расшифровка битового поля состояния двигателя (смещение 28)."""
    parts = [f"бит 0 (перегрев): {'ДА' if state & 0x01 else 'нет'}",
             f"бит 1 (переохлаждение): {'ДА' if state & 0x02 else 'нет'}"]
    reserved = (state >> 2) & 0x3F
    parts.append(f"биты 2–7 (резерв): {reserved:#08b}")
    return "; ".join(parts)


def print_ax25_header(decoded: dict[str, Any]) -> None:
    def fmt_ssid(value: Any) -> str:
        return f"0x{value:02X}" if isinstance(value, int) else str(value)

    print("── Заголовок AX.25 ──────────────────────────────────────────")
    print(f"  [0–5]   Адрес получателя:    {decoded.get('destination', 'н/д')}")
    print(f"  [6]     SSID получателя:     {fmt_ssid(decoded.get('destination_ssid', 'н/д'))}")
    print(f"  [7–12]  Позывной спутника:   {decoded.get('source', 'н/д')}")
    print(f"  [13]    SSID отправителя:    {fmt_ssid(decoded.get('source_ssid', 'н/д'))}")
    control = decoded.get("control")
    control_text = f"0x{control:02X} (UI)" if isinstance(control, int) else str(control if control is not None else "н/д")
    pid = decoded.get("pid")
    pid_text = f"0x{pid:02X}" if isinstance(pid, int) else str(pid if pid is not None else "н/д")
    print(f"  [14]    Контрольное поле:    {control_text}")
    print(f"  [15]    ID протокола:        {pid_text}")


def print_science_report(decoded: dict[str, Any]) -> None:
    def value(key: str, default: Any = "н/д") -> Any:
        stored = decoded.get(key)
        return default if stored is None else stored

    print("── Пакет XXV ────────────────────────────────────────────────")
    print("  [16]    Тип пакета:          0x25 (XXV)")
    print(f"  [17]    Подтип пакета:       0x01 — {value('subtype_name')}")
    print()
    print("── Заголовок пользовательских данных ────────────────────────")
    print(f"  [18–19] ID набора данных:    {value('dataset_id')}")
    print(f"  [20]    Номер пакета:        {value('packet_num')} из {value('packet_total')}")
    print()
    temps_raw = value("temperatures_raw", [])
    temps_c = value("temperatures_c", [])
    print("── Полезная нагрузка ────────────────────────────────────────")
    print(f"  [22–27] Температура (6 измерений, знаковое число °C):")
    for index, (raw, celsius) in enumerate(zip(temps_raw, temps_c), start=1):
        print(f"           T{index}: raw=0x{raw:02X} ({raw})  →  {celsius:+d} °C")
    state = value("engine_state", 0)
    if isinstance(state, int):
        print(f"  [28]    Состояние двигателя: 0x{state:02X} ({state:08b})")
        print(f"           {engine_state_bits(state)}")
    else:
        print(f"  [28]    Состояние двигателя: {state}")
    drums = value("drums", [])
    for position, drum in enumerate(drums):
        offset_id = 29 if position == 0 else 50
        offset_s = 30 if position == 0 else 51
        print(f"  [{offset_id}]    Идентификатор барабана: №{drum['drum_id']}")
        print(f"  [{offset_s}–{offset_s + 19}] Пробы барабана №{drum['drum_id']} (10 × 2 байта):")
        for index, sample in enumerate(drum["samples"], start=1):
            line_end = " |" if index % 5 == 0 else ""
            print(f"           #{index:<2}: {sample:>5}{line_end}")
    reserved = decoded.get("reserved_hex", "00")
    print(f"  [71]    Резерв:              0x{reserved}")


def print_image_report(decoded: dict[str, Any]) -> None:
    def value(key: str, default: Any = "н/д") -> Any:
        stored = decoded.get(key)
        return default if stored is None else stored

    print("── Пакет XXV ────────────────────────────────────────────────")
    print("  [16]    Тип пакета:          0x25 (XXV)")
    print(f"  [17]    Подтип пакета:       0x02 — {value('subtype_name')}")
    print()
    print("── Заголовок изображения ────────────────────────────────────")
    print(f"  [18–19] ID изображения:      {value('image_id')}")
    print(f"  [20–21] Номер фрагмента:     {value('fragment_num')}")
    print(f"  [22–23] Всего фрагментов:    {value('fragment_total')}")
    print()
    print("── Данные изображения ───────────────────────────────────────")
    total = value("fragment_total", 0)
    num = value("fragment_num", 0)
    progress = f"{num / total * 100:.1f}%" if isinstance(total, int) and total else "н/д"
    print(f"  [24–71] Фрагмент: {num + 1}-й из {total} (получено {progress}), 48 байт:")
    for row in wrap_hex_lines(value("image_data_hex", ""), per_line=12):
        print(f"           {row}")


def print_packet(decoded: dict[str, Any]) -> None:
    """Выводит декодированный пакет как человекочитаемый отчёт со смещениями из спецификации."""
    packet_type = decoded.get("packet_type", "UNKNOWN")
    title = f" Расшифрованный пакет {packet_type} "
    print("=" * 60)
    print(title.center(60, "="))
    print("=" * 60)
    print_ax25_header(decoded)
    print()
    if "image_id" in decoded:
        print_image_report(decoded)
    elif "dataset_id" in decoded:
        print_science_report(decoded)
    else:
        print("── Содержательные поля в записи отсутствуют ────────────────")
    print()
    raw_hex = decoded.get("raw_hex")
    if raw_hex:
        print("── Исходный кадр (HEX) ──────────────────────────────────────")
        for row in wrap_hex_lines(raw_hex, per_line=16):
            print(f"  {row}")
    if decoded.get("record_id") is not None:
        print()
        print(
            f"  Рег. № в архиве: {decoded['record_id']}, "
            f"время занесения: {decoded.get('saved_at', 'н/д')}"
        )
    print("=" * 60)


def print_json_packet(decoded: dict[str, Any]) -> None:
    print(json.dumps(decoded, ensure_ascii=False, indent=2, sort_keys=True))


def command_decode(args: argparse.Namespace) -> int:
    try:
        frame = read_frame(args)
        decoded = decode_frame(frame)
    except ValueError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2

    if args.yes:
        record_id = save_packet(args.database, decoded, frame)
        print_result(decoded, args.json)
        print(f"Пакет сохранён: id={record_id}, БД: {args.database}")
    else:
        confirm_save(frame, decoded, args.database, as_json=args.json)
    return 0


def command_show(args: argparse.Namespace) -> int:
    try:
        print_result(get_packet(args.database, args.record_id), args.json)
    except ValueError as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2
    return 0


def print_result(decoded: dict[str, Any], as_json: bool) -> None:
    """По умолчанию печатает человекочитаемый отчёт; при запросе — JSON."""
    if as_json:
        print_json_packet(decoded)
    else:
        print_packet(decoded)


def confirm_save(frame: bytes, decoded: dict[str, Any], database: Path, as_json: bool = False) -> bool:
    """Показывает декодированный пакет; сохраняет его в БД с согласия пользователя.

    Возвращает True, если пакет был сохранён.
    """
    print_result(decoded, as_json)
    try:
        answer = input("Занести пакет в архив телеметрии? [y/N]: ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in {"y", "yes", "д", "да"}:
        print("Пакет не занесён в архив.")
        return False
    record_id = save_packet(database, decoded, frame)
    print(f"Пакет занесён в архив: id={record_id}")
    return True


def list_packets(database: Path) -> None:
    """Выводит архив телеметрии в виде человекочитаемой таблицы."""
    database_obj = database_for(database)
    Packet = packet_model(database_obj)
    database_obj.connect(reuse_if_open=True)
    database_obj.create_tables([Packet], safe=True)
    try:
        count = Packet.select().count()
        if not count:
            print("В архиве пока нет зарегистрированных пакетов.")
            return
        rows = list(Packet.select().order_by(Packet.id).limit(50))
        print("Зарегистрированные пакеты телеметрии:")
        print("  № п/п  Рег. №  Тип     Источник      Назначение    Время приёма (UTC)")
        print("  " + "-" * 63)
        for index, row in enumerate(rows, start=1):
            try:
                received = parse_stored_timestamp(row.received_at).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                # Не позволяем неожиданному значению в БД обрушить вывод списка.
                received = str(row.received_at)[:19] or "—"
            print(
                f"  {index:>5}  {row.id:>6}  {row.packet_type:<7} {row.source:<13}"
                f" {row.destination:<13} {received}"
            )
        print("  " + "-" * 63)
        print(f"  Всего записей в архиве: {count}")
        if count > len(rows):
            print(f"  Показаны первые {len(rows)}. Просмотр записи по регистрационному номеру — пункт 4.")
    finally:
        database_obj.close()


DEFAULT_DATABASE = Path("telemetry.db")


class MenuState:
    """Изменяемое состояние, общее для действий интерактивного меню.

    Пользовательскому меню доступны только четыре нумерованных пункта плюс
    выход. Всё остальное зафиксировано в программе («по стандарту»):
      * путь к базе данных всегда telemetry.db (переключение в меню отсутствует);
      * формат вывода всегда человекочитаемый отчёт
        (JSON доступен только через неинтерактивный флаг CLI --json).
    """

    def __init__(self, database: Path = DEFAULT_DATABASE):
        self.database = database
        self.json_output = False


class MenuAction:
    name = ""
    description = ""

    def run(self, state: MenuState) -> None:
        raise NotImplementedError


class ExitAction(MenuAction):
    name = "exit"
    description = "Выход"

    def run(self, state: MenuState) -> None:
        raise SystemExit(0)


class DecodeHexAction(MenuAction):
    name = "decode-hex"
    description = "Декодировать кадр телеметрии из HEX-представления"

    def run(self, state: MenuState) -> None:
        menu_decode_hex(state)


class DecodeFileAction(MenuAction):
    name = "decode-file"
    description = "Декодировать кадр телеметрии из бинарного файла"

    def run(self, state: MenuState) -> None:
        menu_decode_file(state)


class ListAction(MenuAction):
    name = "list"
    description = "Просмотр архива зарегистрированных пакетов"

    def run(self, state: MenuState) -> None:
        list_packets(state.database)


class ShowAction(MenuAction):
    name = "show"
    description = "Детальный разбор пакета из архива по регистрационному номеру"

    def run(self, state: MenuState) -> None:
        menu_show(state)


def menu_decode_hex(state: "MenuState") -> None:
    hex_code = input("HEX-представление кадра (72 байта, '0D 98 ...' или сплошной строкой): ").strip()
    if not hex_code:
        print("HEX-код пуст, действие отменено.")
        return
    try:
        frame = parse_hex(hex_code)
        decoded = decode_frame(frame)
    except ValueError as error:
        print(f"Ошибка: {error}")
        return
    confirm_save(frame, decoded, state.database, as_json=state.json_output)


def menu_decode_file(state: "MenuState") -> None:
    path_text = input("Путь к файлу с бинарным кадром телеметрии: ").strip()
    if not path_text:
        print("Путь пуст, действие отменено.")
        return
    try:
        frame = Path(path_text).read_bytes()
        decoded = decode_frame(frame)
    except OSError as error:
        print(f"Не удалось прочитать файл {path_text}: {error}")
        return
    except ValueError as error:
        print(f"Ошибка: {error}")
        return
    confirm_save(frame, decoded, state.database, as_json=state.json_output)


def menu_show(state: "MenuState") -> None:
    text = input("Регистрационный номер пакета: ").strip()
    try:
        record_id = int(text)
    except ValueError:
        print(f"Некорректный номер: {text!r}")
        return
    try:
        print_result(get_packet(state.database, record_id), state.json_output)
    except ValueError as error:
        print(f"Ошибка: {error}")


ACTIONS: tuple[MenuAction, ...] = (
    DecodeHexAction(),
    DecodeFileAction(),
    ListAction(),
    ShowAction(),
)
EXIT_ACTION = ExitAction()
MENU_ITEMS = ACTIONS + (EXIT_ACTION,)
ACTION_BY_NAME = {action.name: action for action in MENU_ITEMS}


def run_menu(database: Path = DEFAULT_DATABASE) -> int:
    """Интерактивное консольное меню.

    Пользователь видит ровно четыре нумерованных пункта плюс выход; всё
    остальное поведение зафиксировано в программе (стандартный путь к БД и
    человекочитаемый формат вывода).
    """
    state = MenuState(database)
    try:
        while True:
            print()
            print("=" * 58)
            print("  Декодер телеметрии CubeSat XXV (кадры 72 байта)")
            print("  Формат представления результатов: текстовый отчёт")
            print("=" * 58)
            for index, action in enumerate(ACTIONS, start=1):
                print(f"  {index}. {action.description}")
            print(f"  {len(ACTIONS) + 1}. Выход из программы")
            choice = input("> ").strip().lower()
            if choice in {"0", "exit", "quit", "q", "выход"}:
                break
            action = ACTION_BY_NAME.get(choice)
            if action is None and choice.isdigit():
                number = int(choice)
                if 1 <= number <= len(ACTIONS):
                    action = ACTIONS[number - 1]
                elif number == len(ACTIONS) + 1:
                    break
            if action is None:
                print(
                    f"Неизвестная команда: {choice!r} "
                    f"(введите число от 1 до {len(ACTIONS) + 1} или имя пункта)"
                )
                continue
            action.run(state)
    except EOFError:
        print()
    print("До свидания!")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Декодер и SQLite-архив пакетов CubeSat XXV.\n"
            "Без аргументов запускается интерактивное консольное меню."
        )
    )
    parser.add_argument("--menu", action="store_true", help="интерактивное консольное меню (по умолчанию)")
    commands = parser.add_subparsers(dest="command")

    decode = commands.add_parser("decode", help="декодировать один 72-байтовый кадр (неинтерактивно)")
    source = decode.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="файл с бинарным кадром")
    source.add_argument("--hex", dest="hex_code", help="HEX-код кадра")
    decode.add_argument("--yes", action="store_true", help="сохранить без интерактивного подтверждения")
    decode.add_argument("--json", action="store_true", help="вывести результат в JSON вместо отчёта")
    decode.add_argument(
        "--database", type=Path, default=DEFAULT_DATABASE,
        help="путь к SQLite БД (служебный параметр; по умолчанию telemetry.db)",
    )
    decode.set_defaults(handler=command_decode)

    show = commands.add_parser("show", help="вывести сохранённую запись (неинтерактивно)")
    show.add_argument("record_id", type=int, help="id записи в БД")
    show.add_argument("--json", action="store_true", help="вывести запись в JSON вместо отчёта")
    show.add_argument(
        "--database", type=Path, default=DEFAULT_DATABASE,
        help="путь к SQLite БД (служебный параметр; по умолчанию telemetry.db)",
    )
    show.set_defaults(handler=command_show)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    handler = getattr(args, "handler", None)
    if handler is not None:
        return handler(args)
    # Меню всегда использует стандартную базу telemetry.db — путь к БД
    # больше не выбирается пользователем.
    return run_menu(DEFAULT_DATABASE)


if __name__ == "__main__":
    raise SystemExit(main())
