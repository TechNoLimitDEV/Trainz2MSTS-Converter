"""Terrain-only Trainz GND 21 to MSTS/Open Rails route exporter.

This module deliberately exports only the terrain layer. Track networks, scenery
objects, signals, roads, water surfaces and original Trainz texture blending are
not represented as converted content yet.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
from array import array
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from .terrain import TerrainError, TerrainSectionRef, _Reader, _decode_kuid, parse_gnd_index


BOARD_METRES = 720.0
MSTS_TILE_METRES = 2048.0
MSTS_SAMPLES = 256
MSTS_SAMPLE_METRES = 8.0
MSTS_PATCHES = 16


@dataclass
class TerrainBoard:
    x: int
    y: int
    side: int
    sample_side: int
    spacing: float
    sample_offset: int
    heights: array
    texture_kuids: tuple[str | None, ...]
    water_records: int
    trailing_bytes: int

    def height_at(self, column: int, row: int) -> float:
        raw_column = column + self.sample_offset
        raw_row = row + self.sample_offset
        return self.heights[raw_row * self.side + raw_column]


@dataclass
class TerrainConversionReport:
    route_path: str
    route_id: str
    source_boards: int
    terrain_tiles: int
    valid_height_samples: int
    masked_height_samples: int
    min_height_m: float
    max_height_m: float
    max_height_quantization_error_m: float
    gnd_overlap_offset_samples: int
    output_bytes: int
    warnings: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def parse_gnd_tile_heights(
    data: bytes,
    section: TerrainSectionRef,
    *,
    sample_offset: int = 2,
) -> TerrainBoard:
    """Decode only the elevation and required framing from one GND 21 baseboard."""
    if sample_offset not in (1, 2):
        raise TerrainError("GND overlap offset должен быть равен 1 или 2.")
    label = section.filename
    reader = _Reader(data, label)
    version = reader.u32()
    if version != 21:
        raise TerrainError(f"{label}: версия тайла {version}, ожидалась 21.")

    texture_count = reader.u32()
    if texture_count > 4096:
        raise TerrainError(f"{label}: слишком много текстурных слотов: {texture_count}.")
    texture_kuids: list[str | None] = []
    for _ in range(texture_count):
        weight = reader.f32()
        if weight > 0.0:
            content_id = reader.u32()
            packed_user_version = reader.u32()
            texture_kuids.append(_decode_kuid(content_id, packed_user_version))
        else:
            texture_kuids.append(None)

    water_count = reader.u32()
    if water_count > 1_000_000:
        raise TerrainError(f"{label}: подозрительное число записей воды: {water_count}.")
    for _ in range(water_count):
        reader.i16()
        reader.i16()
        reader.f32()

    side = section.side
    sample_side = 73 if side == 76 else 145
    spacing = 10.0 if side == 76 else 5.0
    if (sample_side - 1) * spacing != BOARD_METRES:
        raise TerrainError(f"{label}: неподдерживаемая геометрия сетки {side}.")

    heights = array("f")
    for vertex_index in range(side * side):
        marker = reader.u8()
        if marker in (0xFE, 0xFD):
            texture_id = reader.u8()
            reader.u8()  # rotation / scale byte; retained by the source format, not needed for elevation.
            if texture_id >= texture_count:
                raise TerrainError(
                    f"{label}: vertex {vertex_index} ссылается на texture slot {texture_id}, "
                    f"таблица содержит {texture_count}."
                )
            height = 0.0 if marker == 0xFE else reader.f32()
        else:
            layer_count = 0
            while marker != 0xFF:
                texture_id = marker
                reader.u8()  # layer amount
                reader.u8()  # rotation / scale byte
                if texture_id >= texture_count:
                    raise TerrainError(
                        f"{label}: vertex {vertex_index} ссылается на texture slot {texture_id}, "
                        f"таблица содержит {texture_count}."
                    )
                layer_count += 1
                if layer_count > 64:
                    raise TerrainError(f"{label}: у вершины {vertex_index} больше 64 текстурных слоёв.")
                marker = reader.u8()
            height = reader.f32()
        if not math.isfinite(height):
            raise TerrainError(f"{label}: некорректная высота у вершины {vertex_index}.")
        heights.append(height)

    trailing = reader.remaining
    if trailing > 16:
        raise TerrainError(f"{label}: после сетки высот осталось неожиданно много данных ({trailing} байт).")

    return TerrainBoard(
        x=section.x,
        y=section.y,
        side=side,
        sample_side=sample_side,
        spacing=spacing,
        sample_offset=sample_offset,
        heights=heights,
        texture_kuids=tuple(texture_kuids),
        water_records=water_count,
        trailing_bytes=trailing,
    )


class _HeightField:
    """Maps Trainz baseboards to a shared 720 m world grid and samples it bilinearly."""

    def __init__(self, boards: list[TerrainBoard]):
        if not boards:
            raise TerrainError("В маршруте нет доступных GND 21 baseboard.")
        self.boards = {(board.x, board.y): board for board in boards}
        self.min_x = min(board.x for board in boards)
        self.max_x = max(board.x for board in boards)
        self.min_y = min(board.y for board in boards)
        self.max_y = max(board.y for board in boards)
        # Trainz horizontal coordinates: X grows south, Y grows east.
        # MSTS horizontal coordinates: X grows east, Z grows north, hence Z = -Trainz X.
        self.east_size = (self.max_y - self.min_y + 1) * BOARD_METRES
        self.south_size = (self.max_x - self.min_x + 1) * BOARD_METRES

    @staticmethod
    def _sample_board(board: TerrainBoard, local_south: float, local_east: float) -> float | None:
        epsilon = 1e-5
        if local_south < -epsilon or local_east < -epsilon:
            return None
        if local_south > BOARD_METRES + epsilon or local_east > BOARD_METRES + epsilon:
            return None
        local_south = min(BOARD_METRES, max(0.0, local_south))
        local_east = min(BOARD_METRES, max(0.0, local_east))
        gx = local_south / board.spacing
        gy = local_east / board.spacing
        x0 = min(int(math.floor(gx)), board.sample_side - 1)
        y0 = min(int(math.floor(gy)), board.sample_side - 1)
        x1 = min(x0 + 1, board.sample_side - 1)
        y1 = min(y0 + 1, board.sample_side - 1)
        fx = gx - x0
        fy = gy - y0
        h00 = board.height_at(x0, y0)
        h10 = board.height_at(x1, y0)
        h01 = board.height_at(x0, y1)
        h11 = board.height_at(x1, y1)
        top = h00 + (h10 - h00) * fx
        bottom = h01 + (h11 - h01) * fx
        return top + (bottom - top) * fy

    def sample(self, east: float, south: float) -> float | None:
        epsilon = 1e-6
        if east < -epsilon or south < -epsilon:
            return None
        if east > self.east_size + epsilon or south > self.south_size + epsilon:
            return None
        east_board = int(math.floor(east / BOARD_METRES))
        south_board = int(math.floor(south / BOARD_METRES))
        local_east = east - east_board * BOARD_METRES
        local_south = south - south_board * BOARD_METRES

        east_candidates = [(east_board, local_east)]
        south_candidates = [(south_board, local_south)]
        if abs(local_east) < epsilon and east_board > 0:
            east_candidates.append((east_board - 1, BOARD_METRES))
        if abs(local_south) < epsilon and south_board > 0:
            south_candidates.append((south_board - 1, BOARD_METRES))

        for sx, board_south in south_candidates:
            for ey, board_east in east_candidates:
                board = self.boards.get((self.min_x + sx, self.min_y + ey))
                if board is None:
                    continue
                height = self._sample_board(board, board_south, board_east)
                if height is not None:
                    return height
        return None


def _tile_name(tile_x: int, tile_z: int) -> str:
    """Encode an MSTS terrain tile key using the established 15-level quadrant key."""
    x_value = tile_x + 16384
    y_value = -tile_z + 16384
    if not (0 <= x_value < 32768 and 0 <= y_value < 32768):
        raise TerrainError(
            f"Координаты MSTS tile ({tile_x},{tile_z}) выходят за поддерживаемый диапазон ±16384."
        )
    xs = ys = 16384
    number = 0
    step = 8192
    bit = 30
    while bit > 0:
        if x_value < xs and y_value < ys:
            number |= 3 << bit
            xs -= step
            ys -= step
        elif x_value < xs:
            xs -= step
            ys += step
        elif y_value < ys:
            number |= 2 << bit
            xs += step
            ys -= step
        else:
            number |= 1 << bit
            xs += step
            ys += step
        step //= 2
        bit -= 2
    return f"-{number:08x}"


def _signed_tile_component(value: int) -> str:
    sign = "-" if value < 0 else "+"
    return f"{sign}{abs(value):06d}"


def _world_filename(tile_x: int, tile_z: int) -> str:
    return f"w{_signed_tile_component(tile_x)}{_signed_tile_component(-tile_z)}.w"


def _record(token: int, payload: bytes) -> bytes:
    return struct.pack("<iIB", token, len(payload) + 1, 0) + payload


def _container(token: int, children: list[bytes], prefix: bytes = b"") -> bytes:
    return _record(token, prefix + b"".join(children))


def _wide_string(value: str) -> bytes:
    encoded = value.encode("utf-16le")
    return struct.pack("<H", len(encoded) // 2) + encoded


def _terrain_material(name: str) -> bytes:
    if name == "DetailTerrain":
        slots = [
            ("terrain.ace", 1, 0),
            ("microtex.ace", 1, 1),
        ]
        uv_values = [
            (1, 0, 0, 0),
            (2, 0, 1, 1107296256),
        ]
    else:
        slots = [("terrain.ace", 1, 0)]
        uv_values = [(1, 0, 0, 0)]
    texture_records = [
        _record(154, _wide_string(filename) + struct.pack("<ii", flag0, flag1))
        for filename, flag0, flag1 in slots
    ]
    texture_slots = _container(153, texture_records, struct.pack("<i", len(texture_records)))
    uv_records = [_record(156, struct.pack("<iiii", *values)) for values in uv_values]
    uv_calcs = _container(155, uv_records, struct.pack("<i", len(uv_records)))
    return _container(152, [texture_slots, uv_calcs], _wide_string(name))


def _terrain_descriptor(tile_name: str, floor: float, scale: float, has_flags: bool) -> bytes:
    sample_children = [
        _record(140, struct.pack("<i", MSTS_SAMPLES)),
        _record(141, struct.pack("<f", 0.0)),
        _record(142, struct.pack("<f", floor)),
        _record(143, struct.pack("<f", scale)),
        _record(144, struct.pack("<f", MSTS_SAMPLE_METRES)),
    ]
    if has_flags:
        sample_children.append(_record(145, _wide_string(f"{tile_name}_f.raw")))
    sample_children.append(_record(146, _wide_string(f"{tile_name}_y.raw")))
    samples = _container(139, sample_children)

    shaders = _container(
        151,
        [_terrain_material("DetailTerrain"), _terrain_material("AlphaTerrain")],
        struct.pack("<i", 2),
    )

    patch_records: list[bytes] = []
    patch_size = MSTS_TILE_METRES / MSTS_PATCHES
    for row in range(MSTS_PATCHES):
        for column in range(MSTS_PATCHES):
            center_x = (column + 0.5) * patch_size
            center_z = -(row + 0.5) * patch_size
            payload = struct.pack(
                "<i6fi6ff",
                0,
                center_x,
                1.0,
                center_z,
                99.48125458,
                0.0,
                patch_size / 2.0,
                0,
                0.0001,
                0.0001,
                0.0625,
                0.0,
                0.0,
                0.0625,
                1.0,
            )
            patch_records.append(_record(164, payload))
    patches = _container(163, patch_records)
    patchset = _container(
        159,
        [
            _record(160, struct.pack("<i", 0)),
            _record(161, struct.pack("<i", MSTS_PATCHES)),
            patches,
        ],
    )
    patchsets = _container(158, [patchset], struct.pack("<i", 1))
    terrain_patches = _container(157, [patchsets])

    terrain = _container(
        136,
        [
            _record(137, struct.pack("<f", 1.0)),
            _record(251, struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)),
            _record(138, struct.pack("<f", 0.0)),
            samples,
            shaders,
            terrain_patches,
        ],
    )
    header = b"SIMISA@@@@@@@@@@JINX0t6b______\r\n"
    result = header + terrain
    _validate_terrain_descriptor(result)
    return result


def _validate_terrain_descriptor(data: bytes) -> None:
    header = b"SIMISA@@@@@@@@@@JINX0t6b______\r\n"
    if len(data) < 41 or not data.startswith(header):
        raise TerrainError("Внутренняя ошибка: неверная SIMISA-сигнатура terrain tile.")

    containers = {136, 139, 151, 152, 153, 155, 157, 158, 159, 163}
    counted = {151, 153, 155, 158}

    def validate_record(position: int, parent_end: int, depth: int = 0) -> tuple[int, int, list[int]]:
        if depth > 12 or position + 9 > parent_end:
            raise TerrainError("Внутренняя ошибка: обрезанный или слишком вложенный токен terrain.")
        token, length = struct.unpack_from("<iI", data, position)
        if length < 1:
            raise TerrainError(f"Внутренняя ошибка: пустая длина токена {token}.")
        record_end = position + 8 + length
        if record_end > parent_end:
            raise TerrainError(f"Внутренняя ошибка: токен {token} выходит за границы родителя.")

        payload_start = position + 9  # token flags byte follows the 8-byte record header.
        child_tokens: list[int] = []
        if token in containers:
            child_position = payload_start
            expected_children = None
            if token in counted:
                if child_position + 4 > record_end:
                    raise TerrainError(f"Внутренняя ошибка: нет счётчика в токене {token}.")
                expected_children = struct.unpack_from("<i", data, child_position)[0]
                child_position += 4
            elif token == 152:
                if child_position + 2 > record_end:
                    raise TerrainError("Внутренняя ошибка: нет длины имени terrain shader.")
                name_units = struct.unpack_from("<H", data, child_position)[0]
                child_position += 2 + name_units * 2
                if child_position > record_end:
                    raise TerrainError("Внутренняя ошибка: обрезано имя terrain shader.")

            while child_position < record_end:
                child_position, child_token, _ = validate_record(child_position, record_end, depth + 1)
                child_tokens.append(child_token)
            if child_position != record_end:
                raise TerrainError(f"Внутренняя ошибка: токены {token} не выровнены.")
            if expected_children is not None and expected_children != len(child_tokens):
                raise TerrainError(
                    f"Внутренняя ошибка: в токене {token} заявлено {expected_children} записей, "
                    f"фактически {len(child_tokens)}."
                )
        return record_end, token, child_tokens

    end, token, children = validate_record(32, len(data))
    if token != 136 or end != len(data):
        raise TerrainError("Внутренняя ошибка: неверная длина корневого контейнера terrain.")
    if children != [137, 251, 138, 139, 151, 157]:
        raise TerrainError(f"Внутренняя ошибка: неожиданный набор terrain tokens: {children}.")


def _validate_ace_texture(data: bytes) -> None:
    if len(data) < 216 or not data.startswith(b"SIMISA@@@@@@@@@@"):
        raise TerrainError("Внутренняя ошибка: неверная ACE texture signature.")
    version, flags, width, height, surface_format, channels = struct.unpack_from("<6I", data, 16)
    if version != 1 or flags != 0 or surface_format != 0x0E or channels != 3:
        raise TerrainError("Внутренняя ошибка: неподдерживаемый ACE header.")
    if width != 128 or height != 128:
        raise TerrainError("Внутренняя ошибка: ACE texture должна быть 128×128.")
    channel_table_end = 16 + 24 + 128 + channels * 16
    row_bytes = width * channels
    first_row = channel_table_end + height * 4
    expected_size = first_row + height * row_bytes
    if len(data) != expected_size:
        raise TerrainError("Внутренняя ошибка: неверный размер ACE texture.")
    for row in range(height):
        offset = struct.unpack_from("<I", data, channel_table_end + row * 4)[0]
        expected_offset = first_row - 16 + row * row_bytes
        if offset != expected_offset:
            raise TerrainError("Внутренняя ошибка: таблица ACE row offsets повреждена.")


def _write_ace_texture(path: Path, *, micro: bool = False) -> None:
    """Write a small uncompressed RGB ACE texture without external converters."""
    width = height = 128
    pixels: list[tuple[int, int, int]] = []
    for y in range(height):
        for x in range(width):
            wave = (
                math.sin(2.0 * math.pi * x / width * 3.0)
                + math.cos(2.0 * math.pi * y / height * 2.0)
                + math.sin(2.0 * math.pi * (x + y) / width * 4.0)
            ) * 3.0
            noise = int(
                5.0 * math.sin(2.0 * math.pi * x / 16.0) * math.cos(2.0 * math.pi * y / 16.0)
                + 2.0 * math.sin(2.0 * math.pi * (x + y) / 8.0)
            )
            if micro:
                base = max(0, min(255, 128 + noise * 2))
                pixels.append((base, base, base))
            else:
                base = int(79 + wave + noise)
                pixels.append((
                    max(0, min(255, base - 17)),
                    max(0, min(255, base + 3)),
                    max(0, min(255, int(base * 0.58))),
                ))

    signature = b"SIMISA@@@@@@@@@@"
    header = struct.pack("<6I", 1, 0, width, height, 0x0E, 3)
    reserved = bytearray(128)
    reserved[4:11] = b"Unknown"
    creator = b"Trainz2MSTS terrain exporter"
    reserved[20:20 + len(creator)] = creator
    channels = b"".join(struct.pack("<QQ", 8, channel) for channel in (3, 4, 5))
    table_start = 24 + 128 + len(channels)
    row_bytes = width * 3
    next_offset = table_start + height * 4
    offsets = bytearray()
    for _ in range(height):
        offsets += struct.pack("<I", next_offset)
        next_offset += row_bytes

    image = bytearray()
    for y in range(height):
        row = pixels[y * width:(y + 1) * width]
        image.extend(pixel[0] for pixel in row)
        image.extend(pixel[1] for pixel in row)
        image.extend(pixel[2] for pixel in row)

    path.write_bytes(signature + header + reserved + channels + offsets + image)


def _write_text_simisa(path: Path, signature: bytes, body: str) -> None:
    path.write_bytes(signature + b"\n\n" + b"\xff\xfe" + body.encode("utf-16le"))


def _write_route_metadata(
    route_dir: Path,
    route_id: str,
    route_name: str,
    route_start: tuple[int, int, float, float],
) -> None:
    safe_name = route_name.replace('"', "'").replace("\r", " ").replace("\n", " ").strip() or route_id
    description = (
        "Terrain-only conversion from Trainz GND 21. "
        "Track, roads, scenery objects, signals, water surfaces and original texture blending "
        "are not included in this build."
    )
    environment_names = (
        "SpringClear", "SpringRain", "SpringSnow",
        "SummerClear", "SummerRain", "SummerSnow",
        "AutumnClear", "AutumnRain", "AutumnSnow",
        "WinterClear", "WinterRain", "WinterSnow",
    )
    environment_lines = ["        " + name + " ( )" for name in environment_names]
    trk_lines = [
        "Tr_RouteFile (",
        f"    RouteID ( {route_id} )",
        f'    Name ( "{safe_name}" )',
        f'    Description ( "{description}" )',
        "    Graphic ( )",
        "    LoadingScreen ( )",
        f"    FileName ( {route_id} )",
        "    Electrified ( 00000000 )",
        "    Mountains ( 00000000 )",
        "    OverheadWireHeight ( 0 )",
        "    PassengerRuleSet ( 0 )",
        "    FreightRuleSet ( 0 )",
        "    SignalSet ( 0 )",
        "    GantrySet ( 0 )",
        "    TrackGauge ( 1.435 )",
        "    Era ( 0 )",
        "    SpeedLimit ( 40 )",
        "    Environment (",
        *environment_lines,
        "    )",
        "    TerrainErrorScale ( 1 )",
        f"    RouteStart ( {route_start[0]} {route_start[1]} {route_start[2]:.3f} {route_start[3]:.3f} )",
        "    MilepostUnitsMiles ( )",
        "    DefaultCrossingSMS ( )",
        "    DefaultSignalSMS ( )",
        "    DefaultWaterTowerSMS ( )",
        "    DefaultCoalTowerSMS ( )",
        "    DefaultDieselTowerSMS ( )",
        "    TempRestrictedSpeed ( 0 )",
        ")",
        "",
    ]
    trk = "\n".join(trk_lines)
    _write_text_simisa(
        route_dir / f"{route_id}.trk",
        b"SIMISA@@@@@@@@@@JINX0r1t______",
        trk,
    )
    tdb = "TrackDB (\n    Serial ( 0 )\n)\n"
    _write_text_simisa(
        route_dir / f"{route_id}.tdb",
        b"SIMISA@@@@@@@@@@JINX0T0t______",
        tdb,
    )


def _write_empty_world_file(path: Path) -> None:
    body = "Tr_Worldfile (\n)\n"
    _write_text_simisa(path, b"SIMISA@@@@@@@@@@JINX0w0t______", body)


def _quantize_heights(samples: list[float | None]) -> tuple[bytes, bytes, float, float, float, int, int]:
    valid = [value for value in samples if value is not None]
    if not valid:
        raise TerrainError("В одном из MSTS tiles нет ни одной точки исходного рельефа.")
    minimum = min(valid)
    maximum = max(valid)
    floor = minimum - 10.0
    scale = max((maximum - minimum + 20.0) / 65535.0, 0.0001)
    raw_values = array("H")
    flags = bytearray()
    valid_count = 0
    for value in samples:
        if value is None:
            raw_values.append(0)
            flags.append(0x04)
            continue
        quantized = int(round((value - floor) / scale))
        quantized = max(0, min(65535, quantized))
        raw_values.append(quantized)
        flags.append(0)
        valid_count += 1
    if raw_values.itemsize != 2:
        raise TerrainError("На этой платформе unsigned short имеет неподдерживаемый размер.")
    if sys.byteorder != "little":
        raw_values.byteswap()
    return (
        raw_values.tobytes(),
        bytes(flags),
        floor,
        scale,
        scale / 2.0,
        valid_count,
        len(samples) - valid_count,
    )


def _tile_indices(field: _HeightField) -> list[tuple[int, int]]:
    tiles: set[tuple[int, int]] = set()
    for board in field.boards.values():
        east0 = (board.y - field.min_y) * BOARD_METRES
        south0 = (board.x - field.min_x) * BOARD_METRES
        east1 = east0 + BOARD_METRES
        south1 = south0 + BOARD_METRES
        x0 = math.floor((east0 + 1024.0) / MSTS_TILE_METRES)
        x1 = math.floor((east1 - 1e-6 + 1024.0) / MSTS_TILE_METRES)
        z0 = math.floor((-south1 + 1024.0) / MSTS_TILE_METRES)
        z1 = math.floor((-south0 + 1024.0 - 1e-6) / MSTS_TILE_METRES)
        for tile_x in range(x0, x1 + 1):
            for tile_z in range(z0, z1 + 1):
                tiles.add((tile_x, tile_z))
    return sorted(tiles)


def _build_msts_tile(field: _HeightField, tile_x: int, tile_z: int) -> list[float | None]:
    values: list[float | None] = [None] * (MSTS_SAMPLES * MSTS_SAMPLES)
    for row in range(MSTS_SAMPLES):
        south = -(tile_z * MSTS_TILE_METRES + 1024.0 - row * MSTS_SAMPLE_METRES)
        row_offset = row * MSTS_SAMPLES
        for column in range(MSTS_SAMPLES):
            east = tile_x * MSTS_TILE_METRES - 1024.0 + column * MSTS_SAMPLE_METRES
            values[row_offset + column] = field.sample(east, south)
    return values


def _safe_route_id(value: str) -> str:
    result = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip())
    result = result.strip("_-")[:48]
    return result or "TrainzRoute"


def export_trainz_to_openrails(
    read_file: Callable[[str], bytes],
    destination: str | Path,
    *,
    route_name: str | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    gnd_overlap_offset: int = 2,
) -> TerrainConversionReport:
    """Create a real MSTS/Open Rails terrain-only route from a Trainz GND 21 asset."""
    if gnd_overlap_offset not in (1, 2):
        raise TerrainError("GND overlap offset должен быть равен 1 или 2.")
    target = Path(destination).expanduser().resolve()
    route_id = _safe_route_id(target.name)
    display_name = (route_name or target.name or route_id).strip() or route_id
    if target.exists() and not target.is_dir():
        raise TerrainError(f"Путь экспорта уже существует и не является папкой: {target}")
    if target.exists() and any(target.iterdir()):
        raise TerrainError(f"Папка назначения не пуста: {target}")

    index = parse_gnd_index(read_file("mapfile.gnd"))
    boards: list[TerrainBoard] = []
    for number, section in enumerate(index.sections, start=1):
        if cancelled and cancelled():
            raise InterruptedError("Экспорт рельефа отменён пользователем.")
        try:
            data = read_file(section.filename)
        except (KeyError, FileNotFoundError) as exc:
            raise TerrainError(f"Не найден обязательный файл рельефа {section.filename}.") from exc
        boards.append(parse_gnd_tile_heights(data, section, sample_offset=gnd_overlap_offset))
        if progress:
            progress(number, len(index.sections), section.filename)

    field = _HeightField(boards)
    tiles = _tile_indices(field)
    if not tiles:
        raise TerrainError("Не удалось определить ни одного MSTS terrain tile.")

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{route_id}-building-", dir=target.parent))
    try:
        tiles_dir = staging / "TILES"
        world_dir = staging / "WORLD"
        terrain_texture_dir = staging / "TERRTEX"
        tiles_dir.mkdir()
        world_dir.mkdir()
        terrain_texture_dir.mkdir()
        _write_ace_texture(terrain_texture_dir / "terrain.ace")
        _write_ace_texture(terrain_texture_dir / "microtex.ace", micro=True)
        _validate_ace_texture((terrain_texture_dir / "terrain.ace").read_bytes())
        _validate_ace_texture((terrain_texture_dir / "microtex.ace").read_bytes())

        valid_total = 0
        masked_total = 0
        min_height = float("inf")
        max_height = float("-inf")
        max_error = 0.0
        total = len(tiles)

        for number, (tile_x, tile_z) in enumerate(tiles, start=1):
            if cancelled and cancelled():
                raise InterruptedError("Экспорт рельефа отменён пользователем.")
            name = _tile_name(tile_x, tile_z)
            samples = _build_msts_tile(field, tile_x, tile_z)
            valid = [value for value in samples if value is not None]
            if not valid:
                continue
            min_height = min(min_height, min(valid))
            max_height = max(max_height, max(valid))
            y_raw, f_raw, floor, scale, error, valid_count, masked_count = _quantize_heights(samples)
            valid_total += valid_count
            masked_total += masked_count
            max_error = max(max_error, error)
            (tiles_dir / f"{name}_y.raw").write_bytes(y_raw)
            has_flags = masked_count > 0
            if has_flags:
                (tiles_dir / f"{name}_f.raw").write_bytes(f_raw)
            descriptor = _terrain_descriptor(name, floor, scale, has_flags)
            (tiles_dir / f"{name}.t").write_bytes(descriptor)
            _write_empty_world_file(world_dir / _world_filename(tile_x, tile_z))
            if progress:
                progress(number, total, f"{name}.t")

        if valid_total == 0:
            raise TerrainError("Экспорт не создал ни одного валидного height sample.")

        center_east = field.east_size / 2.0
        center_south = field.south_size / 2.0
        start_x = math.floor((center_east + 1024.0) / MSTS_TILE_METRES)
        start_z = math.floor((-center_south + 1024.0) / MSTS_TILE_METRES)
        start_local_x = center_east - start_x * MSTS_TILE_METRES
        start_local_z = -center_south - start_z * MSTS_TILE_METRES
        _write_route_metadata(
            staging,
            route_id,
            display_name,
            (start_x, start_z, start_local_x, start_local_z),
        )

        warnings = [
            "Экспортирован только рельеф GND 21; это настоящий MSTS/Open Rails terrain route, но не полная конвертация Trainz-маршрута.",
            "Пути, стрелки, track database, дороги, здания, растительность, сигналы и прочие объекты пока не перенесены.",
            "Исходные Trainz texture KUID и смешивание текстур пока не преобразуются; используется нейтральная terrain.ace.",
            "Водные записи Trainz сохранены в исходнике, но поверхности воды в этом экспорте не создаются.",
            f"Для GND 76×76/148×148 использован core window со смещением {gnd_overlap_offset} ведущих overlap samples; допустимы варианты 1 или 2, поскольку расположение трёх дополнительных точек следует сверить на конкретном маршруте.",
            "Маршрут создан с пустой TrackDB и предназначен для проверки геометрии рельефа в Open Rails.",
        ]
        report = TerrainConversionReport(
            route_path=str(target),
            route_id=route_id,
            source_boards=len(boards),
            terrain_tiles=len(list(tiles_dir.glob("*.t"))),
            valid_height_samples=valid_total,
            masked_height_samples=masked_total,
            min_height_m=min_height,
            max_height_m=max_height,
            max_height_quantization_error_m=max_error,
            gnd_overlap_offset_samples=gnd_overlap_offset,
            output_bytes=sum(path.stat().st_size for path in staging.rglob("*") if path.is_file()),
            warnings=warnings,
        )
        (staging / "conversion-report.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        notes = [
            f"Маршрут: {display_name}",
            f"Route ID: {route_id}",
            f"Исходных baseboard: {len(boards)}",
            f"MSTS terrain tiles: {report.terrain_tiles}",
            f"Диапазон высот: {min_height:.3f} .. {max_height:.3f} м",
            "",
            "ОГРАНИЧЕНИЯ ЭТОЙ ВЕРСИИ",
            *[f"- {warning}" for warning in warnings],
            "",
            "Скопируйте эту папку в папку ROUTES вашей установки MSTS/Open Rails.",
            "Откройте маршрут в Open Rails. Для полноценного движения поездов потребуется последующий перенос track network и объектов.",
        ]
        (staging / "README-CONVERSION.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")

        if target.exists():
            target.rmdir()
        os.replace(staging, target)
        report.route_path = str(target)
        report.output_bytes = sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
        (target / "conversion-report.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return report
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
