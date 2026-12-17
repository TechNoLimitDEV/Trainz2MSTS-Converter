"""Read-only parser for Trainz version-21 per-tile GND terrain files.

The tile layout is reverse-engineered and validated against the supplied
Moscow - Serpukhov route. This is not an official N3V format specification.
"""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
import re
import struct
from pathlib import Path


class GndError(ValueError):
    """Malformed or unsupported Trainz terrain tile."""


@dataclass(frozen=True)
class GndTextureSlot:
    index: int
    weight: float
    kuid_user: int | None = None
    kuid_content: int | None = None
    kuid_version: int | None = None

    @property
    def kuid(self) -> str | None:
        if self.kuid_user is None or self.kuid_content is None:
            return None
        if self.kuid_version is not None:
            return f"<kuid2:{self.kuid_user}:{self.kuid_content}:{self.kuid_version}>"
        return f"<kuid:{self.kuid_user}:{self.kuid_content}>"


@dataclass(frozen=True)
class GndTextureLayer:
    texture_index: int
    weight: int
    extra: int


@dataclass(frozen=True)
class GndCell:
    column: int
    row: int
    value: float


@dataclass
class GndTile:
    version: int
    side: int
    declared_slot_count: int
    texture_slots: tuple[GndTextureSlot, ...]
    declared_cell_count: int
    cells: tuple[GndCell, ...]
    vertex_count: int
    height_min: float
    height_max: float
    height_mean: float
    layer_histogram: dict[int, int]
    trailing_bytes: bytes
    heights: array | None = None
    vertex_layers: tuple[tuple[GndTextureLayer, ...], ...] | None = None
    warnings: tuple[str, ...] = ()

    @property
    def grid_spacing_m(self) -> float:
        # Both section types span 720 m: 72 cells at 10 m or 144 at 5 m.
        return 720.0 / (self.side - 4)

    def to_summary(
        self,
        *,
        file_path: str = "",
        tile_x: int | None = None,
        tile_y: int | None = None,
    ) -> dict:
        return {
            "file": file_path,
            "tile_x": tile_x,
            "tile_y": tile_y,
            "format_version": self.version,
            "grid_side": self.side,
            "grid_spacing_m": self.grid_spacing_m,
            "vertex_count": self.vertex_count,
            "height_min_m": round(self.height_min, 3),
            "height_max_m": round(self.height_max, 3),
            "height_mean_m": round(self.height_mean, 3),
            "texture_slots_declared": self.declared_slot_count,
            "texture_slots_active": len(self.texture_slots),
            "texture_slots": [
                {"index": slot.index, "weight": slot.weight, "kuid": slot.kuid}
                for slot in self.texture_slots
            ],
            "cell_count_declared": self.declared_cell_count,
            "cell_count_read": len(self.cells),
            "vertex_layer_histogram": {
                str(key): value for key, value in sorted(self.layer_histogram.items())
            },
            "trailing_bytes_hex": self.trailing_bytes.hex(),
            "warnings": list(self.warnings),
        }


class _Reader:
    def __init__(self, data: bytes | bytearray | memoryview):
        self.data = memoryview(data)
        self.pos = 0

    def _need(self, size: int) -> None:
        if size < 0 or self.pos + size > len(self.data):
            raise GndError(
                f"Обрезанный GND: нужны ещё {size} байт на смещении {self.pos}, "
                f"доступно {len(self.data) - self.pos}."
            )

    def u8(self) -> int:
        self._need(1)
        value = self.data[self.pos]
        self.pos += 1
        return int(value)

    def u16(self) -> int:
        self._need(2)
        value = struct.unpack_from("<H", self.data, self.pos)[0]
        self.pos += 2
        return value

    def u32(self) -> int:
        self._need(4)
        value = struct.unpack_from("<I", self.data, self.pos)[0]
        self.pos += 4
        return value

    def f32(self) -> float:
        self._need(4)
        value = struct.unpack_from("<f", self.data, self.pos)[0]
        self.pos += 4
        return value

    def skip(self, size: int) -> None:
        self._need(size)
        self.pos += size


def _decode_kuid(content: int, packed_user: int) -> tuple[int, int, int | None]:
    low25 = packed_user & 0x1FFFFFF
    user = low25 - 0x2000000 if low25 & 0x1000000 else low25
    version = (packed_user >> 25) & 0x7F
    # The top seven bits are all ones for legacy negative UserIDs.
    if version == 0 or (version == 0x7F and user < 0):
        version_value = None
    else:
        version_value = version
    return user, content if content < 0x80000000 else content - 0x100000000, version_value


def _parse_for_side(
    data: bytes | bytearray | memoryview,
    side: int,
    *,
    include_vertices: bool,
) -> GndTile:
    reader = _Reader(data)
    version = reader.u32()
    if version != 21:
        raise GndError(f"Неподдерживаемая версия GND: {version}; сейчас поддерживается версия 21.")

    declared_slots = reader.u32()
    slot_count = min(declared_slots, 250)
    warnings: list[str] = []
    if declared_slots > 250:
        warnings.append(
            f"В заголовке указано {declared_slots} текстурных слотов; Trainz читает не более 250."
        )

    active_slots: list[GndTextureSlot] = []
    for index in range(slot_count):
        weight = reader.f32()
        if weight > 0.0:
            content = reader.u32()
            packed_user = reader.u32()
            user, content_id, kuid_version = _decode_kuid(content, packed_user)
            active_slots.append(
                GndTextureSlot(index, weight, user, content_id, kuid_version)
            )

    declared_cells = reader.u32()
    cell_count = declared_cells
    if cell_count > 0x510:
        warnings.append(
            f"Некорректное число ячеек ({cell_count}); Trainz ограничивает его нулём."
        )
        cell_count = 0

    cells: list[GndCell] = []
    for _ in range(cell_count):
        if version >= 5:
            column, row = reader.u16(), reader.u16()
        else:
            index = reader.u32()
            column = (index % side) // 2
            row = (index // side) // 2
        value = reader.f32()
        if column <= 35 and row <= 35:
            cells.append(GndCell(column, row, value))
        else:
            warnings.append(f"Ячейка вне диапазона 36×36: ({column}, {row}).")

    heights = array("f") if include_vertices else None
    vertex_layers: list[tuple[GndTextureLayer, ...]] | None = [] if include_vertices else None
    layer_histogram: dict[int, int] = {}
    height_min = math.inf
    height_max = -math.inf
    height_sum = 0.0
    vertex_count = side * side

    for vertex_index in range(vertex_count):
        first = reader.u8()
        layers: list[GndTextureLayer] = []
        if first == 0xFE:
            texture = reader.u8()
            extra = reader.u8()
            layers.append(GndTextureLayer(texture, 255, extra))
            height = 0.0
        elif first == 0xFD:
            texture = reader.u8()
            extra = reader.u8()
            layers.append(GndTextureLayer(texture, 255, extra))
            height = reader.f32()
        elif first == 0xFF:
            height = reader.f32()
        else:
            texture = first
            while True:
                weight = reader.u8()
                extra = reader.u8()
                next_texture = reader.u8()
                layers.append(GndTextureLayer(texture, weight, extra))
                if next_texture == 0xFF:
                    break
                texture = next_texture
                if len(layers) > 33:
                    raise GndError(
                        f"Слишком много текстурных слоёв у вершины {vertex_index}."
                    )
            height = reader.f32()

        if version < 12:
            reader.skip(3)
        if not math.isfinite(height):
            raise GndError(f"Некорректная высота вершины {vertex_index}: {height!r}.")

        layer_count = len(layers)
        layer_histogram[layer_count] = layer_histogram.get(layer_count, 0) + 1
        height_min = min(height_min, height)
        height_max = max(height_max, height)
        height_sum += height
        if heights is not None:
            heights.append(height)
        if vertex_layers is not None:
            vertex_layers.append(tuple(layers))

    trailing = bytes(reader.data[reader.pos:])
    if len(trailing) > 4:
        raise GndError(
            f"После сетки {side}×{side} осталось {len(trailing)} байт; "
            "размер сетки не подтверждён."
        )
    if trailing and any(trailing):
        warnings.append(f"Неизвестный хвост GND: {trailing.hex()}.")

    if vertex_count == 0:
        raise GndError("Пустая сетка GND.")
    return GndTile(
        version=version,
        side=side,
        declared_slot_count=declared_slots,
        texture_slots=tuple(active_slots),
        declared_cell_count=declared_cells,
        cells=tuple(cells),
        vertex_count=vertex_count,
        height_min=height_min,
        height_max=height_max,
        height_mean=height_sum / vertex_count,
        layer_histogram=layer_histogram,
        trailing_bytes=trailing,
        heights=heights,
        vertex_layers=tuple(vertex_layers) if vertex_layers is not None else None,
        warnings=tuple(warnings),
    )


def parse_gnd_tile(
    data: bytes | bytearray | memoryview,
    *,
    include_vertices: bool = True,
) -> GndTile:
    """Parse a version-21 Trainz terrain tile.

    The parser detects the 76×76 (10 m) or 148×148 (5 m) grid from the
    decoded payload. Version-21 tiles in the validation route end with a
    two-byte zero footer; up to four footer bytes are retained for inspection.
    """
    failures: list[str] = []
    for side in (148, 76):
        try:
            return _parse_for_side(data, side, include_vertices=include_vertices)
        except GndError as exc:
            failures.append(f"{side}×{side}: {exc}")
    raise GndError("Не удалось определить сетку GND. " + " | ".join(failures))


_TILE_NAME = re.compile(r"^mapfile_(-?\d+)_(-?\d+)\.gnd$", re.IGNORECASE)


def tile_coordinates_from_filename(filename: str | Path) -> tuple[int, int] | None:
    match = _TILE_NAME.match(Path(filename).name)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))
