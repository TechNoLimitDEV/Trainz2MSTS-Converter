"""Reader for the version-21 Trainz GND terrain files used by the test route.

The parser is intentionally version-gated. It validates the version-21 global
index and its per-baseboard files; it does not silently apply this layout to
older or unknown GND revisions.
"""
from __future__ import annotations

import math
import struct
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Callable


class TerrainError(ValueError):
    """Malformed or unsupported Trainz terrain data."""


@dataclass(frozen=True)
class TerrainSectionRef:
    x: int
    y: int
    section_type: str
    unknown0: int
    unknown1: int
    texture_kuids: tuple[str, ...]

    @property
    def filename(self) -> str:
        return f"mapfile_{self.x}_{self.y}.gnd"

    @property
    def side(self) -> int:
        if self.section_type == "sceS":
            return 76
        if self.section_type == "5ceS":
            return 148
        raise TerrainError(f"Неподдерживаемый тип секции {self.section_type!r}.")


@dataclass
class TerrainIndex:
    version: int
    header_unknown1: int
    header_unknown2: int
    sections: list[TerrainSectionRef]
    tail_size: int


@dataclass
class TerrainTileSummary:
    x: int
    y: int
    section_type: str
    side: int
    texture_slot_count: int
    nonzero_texture_slots: int
    water_records: int
    vertex_count: int
    min_height: float
    max_height: float
    mean_height: float
    vertices_with_multiple_layers: int
    max_layers_at_vertex: int
    trailing_bytes: int


@dataclass
class TerrainReport:
    version: int
    section_count: int
    section_types: dict[str, int]
    parsed_tiles: int
    missing_tiles: list[str]
    errors: list[str]
    min_height: float | None
    max_height: float | None
    mean_height: float | None
    total_vertices: int
    total_water_records: int
    total_texture_slots: int
    total_nonzero_texture_slots: int
    total_vertices_with_multiple_layers: int
    max_layers_at_vertex: int
    global_index_tail_bytes: int
    tiles: list[TerrainTileSummary] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class _Reader:
    def __init__(self, data: bytes, label: str):
        self.data = data
        self.pos = 0
        self.label = label

    @property
    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise TerrainError(
                f"{self.label}: ожидалось {count} байт на смещении {self.pos}, осталось {self.remaining}."
            )
        value = self.data[self.pos:self.pos + count]
        self.pos += count
        return value

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def i16(self) -> int:
        return struct.unpack("<h", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def i32(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def f32(self) -> float:
        value = struct.unpack("<f", self.take(4))[0]
        if not math.isfinite(value):
            raise TerrainError(
                f"{self.label}: обнаружено нечисловое значение float на смещении {self.pos - 4}."
            )
        return value


def _decode_kuid(content_id: int, packed_user_version: int) -> str:
    user = packed_user_version & 0x1FFFFFF
    if user & 0x1000000:
        user -= 0x2000000
        version = 0
    else:
        version = (packed_user_version >> 25) & 0x7F
    content = content_id if content_id < 0x80000000 else content_id - 0x100000000
    if version:
        return f"<kuid2:{user}:{content}:{version}>"
    return f"<kuid:{user}:{content}>"


def parse_gnd_index(data: bytes) -> TerrainIndex:
    reader = _Reader(data, "mapfile.gnd")
    if reader.take(3) != b"GND":
        raise TerrainError("mapfile.gnd: отсутствует сигнатура GND.")
    version = reader.u8()
    if version != 21:
        raise TerrainError(
            f"mapfile.gnd: версия GND {version} пока не поддерживается; реализована версия 21."
        )
    header_unknown1 = reader.u32()
    header_unknown2 = reader.u32()
    section_count = reader.u32()
    if section_count == 0 or section_count > 100_000:
        raise TerrainError(f"mapfile.gnd: подозрительное число секций {section_count}.")
    sections: list[TerrainSectionRef] = []
    seen: set[tuple[int, int]] = set()
    for index in range(section_count):
        x = reader.i32()
        y = reader.i32()
        section_type_raw = reader.take(4)
        section_type = section_type_raw.decode("ascii", errors="replace")
        if section_type not in ("sceS", "5ceS"):
            raise TerrainError(
                f"mapfile.gnd: секция {index} ({x},{y}) имеет неизвестный тип {section_type_raw!r}."
            )
        unknown0 = reader.u8()
        unknown1 = reader.u32()
        texture_count = reader.u32()
        if texture_count > 4096:
            raise TerrainError(
                f"mapfile.gnd: у секции {x},{y} слишком много текстурных KUID: {texture_count}."
            )
        kuids = []
        for _ in range(texture_count):
            content_id = reader.u32()
            packed_user_version = reader.u32()
            kuids.append(_decode_kuid(content_id, packed_user_version))
        coord = (x, y)
        if coord in seen:
            raise TerrainError(f"mapfile.gnd: повторяется координата секции {coord}.")
        seen.add(coord)
        sections.append(TerrainSectionRef(x, y, section_type, unknown0, unknown1, tuple(kuids)))
    return TerrainIndex(version, header_unknown1, header_unknown2, sections, reader.remaining)


def parse_gnd_tile(data: bytes, section: TerrainSectionRef) -> TerrainTileSummary:
    label = section.filename
    reader = _Reader(data, label)
    version = reader.u32()
    if version != 21:
        raise TerrainError(f"{label}: версия тайла {version}, ожидалась 21.")
    texture_count = reader.u32()
    if texture_count > 4096:
        raise TerrainError(f"{label}: слишком много текстурных слотов: {texture_count}.")
    nonzero_textures = 0
    for _ in range(texture_count):
        weight = reader.f32()
        if weight > 0.0:
            reader.u32()  # KUID content ID
            reader.u32()  # packed UserID / version
            nonzero_textures += 1
    water_count = reader.u32()
    if water_count > 1_000_000:
        raise TerrainError(f"{label}: подозрительное число записей воды: {water_count}.")
    for _ in range(water_count):
        reader.i16()  # local cell column
        reader.i16()  # local cell row
        reader.f32()  # water height

    side = section.side
    vertex_count = side * side
    min_height = float("inf")
    max_height = float("-inf")
    sum_height = 0.0
    multi_layer_vertices = 0
    max_layers = 0
    for vertex_index in range(vertex_count):
        marker = reader.u8()
        layer_count = 0
        if marker in (0xFE, 0xFD):
            texture_id = reader.u8()
            _rot_scale = reader.u8()
            layer_count = 1
            if texture_id >= texture_count:
                raise TerrainError(
                    f"{label}: vertex {vertex_index} ссылается на texture slot {texture_id}, "
                    f"таблица содержит {texture_count}."
                )
            height = 0.0 if marker == 0xFE else reader.f32()
        else:
            while marker != 0xFF:
                texture_id = marker
                _amount = reader.u8()
                _rot_scale = reader.u8()
                layer_count += 1
                if texture_id >= texture_count:
                    raise TerrainError(
                        f"{label}: vertex {vertex_index} ссылается на texture slot {texture_id}, "
                        f"таблица содержит {texture_count}."
                    )
                if layer_count > 64:
                    raise TerrainError(f"{label}: у вершины {vertex_index} больше 64 текстурных слоёв.")
                marker = reader.u8()
            height = reader.f32()
        if not math.isfinite(height):
            raise TerrainError(f"{label}: некорректная высота у вершины {vertex_index}.")
        min_height = min(min_height, height)
        max_height = max(max_height, height)
        sum_height += height
        if layer_count > 1:
            multi_layer_vertices += 1
        max_layers = max(max_layers, layer_count)

    trailing = reader.remaining
    # Version-21 tile samples consistently end in two opaque bytes.
    # Preserve/report them rather than assigning an unproven meaning.
    return TerrainTileSummary(
        section.x, section.y, section.section_type, side, texture_count,
        nonzero_textures, water_count, vertex_count, min_height, max_height,
        sum_height / vertex_count, multi_layer_vertices, max_layers, trailing,
    )


def parse_route_terrain(
    read_file: Callable[[str], bytes],
    *,
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> TerrainReport:
    index_data = read_file("mapfile.gnd")
    index = parse_gnd_index(index_data)
    type_counts = Counter(section.section_type for section in index.sections)
    summaries: list[TerrainTileSummary] = []
    missing: list[str] = []
    errors: list[str] = []
    for number, section in enumerate(index.sections, start=1):
        if cancelled and cancelled():
            raise InterruptedError("Анализ рельефа отменён пользователем.")
        try:
            tile_data = read_file(section.filename)
        except (KeyError, FileNotFoundError):
            missing.append(section.filename)
            if progress:
                progress(number, len(index.sections), section.filename)
            continue
        try:
            summaries.append(parse_gnd_tile(tile_data, section))
        except TerrainError as exc:
            errors.append(str(exc))
        if progress:
            progress(number, len(index.sections), section.filename)

    if summaries:
        total_vertices = sum(tile.vertex_count for tile in summaries)
        min_height = min(tile.min_height for tile in summaries)
        max_height = max(tile.max_height for tile in summaries)
        mean_height = sum(tile.mean_height * tile.vertex_count for tile in summaries) / total_vertices
    else:
        total_vertices = 0
        min_height = max_height = mean_height = None
    return TerrainReport(
        version=index.version,
        section_count=len(index.sections),
        section_types=dict(sorted(type_counts.items())),
        parsed_tiles=len(summaries),
        missing_tiles=missing,
        errors=errors,
        min_height=min_height,
        max_height=max_height,
        mean_height=mean_height,
        total_vertices=total_vertices,
        total_water_records=sum(tile.water_records for tile in summaries),
        total_texture_slots=sum(tile.texture_slot_count for tile in summaries),
        total_nonzero_texture_slots=sum(tile.nonzero_texture_slots for tile in summaries),
        total_vertices_with_multiple_layers=sum(tile.vertices_with_multiple_layers for tile in summaries),
        max_layers_at_vertex=max((tile.max_layers_at_vertex for tile in summaries), default=0),
        global_index_tail_bytes=index.tail_size,
        tiles=summaries,
    )
