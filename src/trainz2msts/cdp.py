"""Streaming reader and safe extractor for Trainz CHUMP/CDP containers."""
from __future__ import annotations

import json
import mmap
import os
import re
import struct
import tempfile
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

from .lzss import LzssError, decode_blob
from .gnd import GndError, parse_gnd_tile, tile_coordinates_from_filename

MAGIC = b"ACS$"
HEADER_SIZE = 16
CONTAINER = 0x00
INT32 = 0x01
FLOAT32 = 0x02
STRING = 0x03
BINARY = 0x04
NULL = 0x05
KUID = 0x0D


class CdpError(ValueError):
    """Invalid or unsupported CDP archive."""


@dataclass(frozen=True)
class Tag:
    name: str
    tag_type: int
    value_start: int
    end: int
    offset: int

    @property
    def value_size(self) -> int:
        return self.end - self.value_start


@dataclass(frozen=True)
class FileEntry:
    path: str
    offset: int
    end: int
    tag_type: int

    @property
    def stored_size(self) -> int:
        return self.end - self.offset


@dataclass
class Asset:
    container_name: str
    kuid: str = ""
    username: str = ""
    kind: str = ""
    trainz_build: str = ""
    category_region: str = ""
    category_era: str = ""
    compression: str = ""
    dependencies: list[str] = field(default_factory=list)
    files: list[FileEntry] = field(default_factory=list)

    @property
    def is_route(self) -> bool:
        return self.kind.casefold() == "map"


@dataclass
class ArchiveInfo:
    path: str
    version: int
    declared_content_size: int
    actual_content_size: int
    assets: list[Asset]
    warnings: list[str] = field(default_factory=list)


def _iter_tags(data: mmap.mmap, start: int, end: int, *, max_tags: int = 2_000_000) -> Iterator[Tag]:
    pos = start
    count = 0
    while pos < end:
        count += 1
        if count > max_tags:
            raise CdpError("Слишком много тегов: превышен защитный лимит.")
        if pos + 5 > end:
            raise CdpError(f"Обрезанный заголовок тега на смещении {pos}.")
        length = struct.unpack_from("<I", data, pos)[0]
        tag_end = pos + 4 + length
        if length < 3 or tag_end > end:
            raise CdpError(f"Некорректная длина тега на смещении {pos}.")
        name_length = data[pos + 4]
        if name_length < 1 or 1 + name_length + 1 > length:
            raise CdpError(f"Некорректная длина имени тега на смещении {pos}.")
        name_start = pos + 5
        name_raw = bytes(data[name_start:name_start + name_length])
        if not name_raw.endswith(b"\x00"):
            raise CdpError(f"Имя тега без нулевого терминатора на смещении {pos}.")
        name = name_raw[:-1].decode("utf-8", errors="replace")
        type_offset = name_start + name_length
        tag_type = data[type_offset]
        value_start = type_offset + 1
        yield Tag(name, tag_type, value_start, tag_end, pos)
        pos = tag_end
    if pos != end:
        raise CdpError("Нарушено выравнивание структуры тегов.")


def _read_string(data: mmap.mmap, tag: Tag) -> str:
    raw = bytes(data[tag.value_start:tag.end])
    if raw.endswith(b"\x00"):
        raw = raw[:-1]
    return raw.decode("utf-8", errors="replace")


def _read_int(data: mmap.mmap, tag: Tag) -> int | None:
    if tag.value_size < 4:
        return None
    return struct.unpack_from("<i", data, tag.value_start)[0]


def _read_float(data: mmap.mmap, tag: Tag) -> float | None:
    if tag.value_size < 4:
        return None
    return struct.unpack_from("<f", data, tag.value_start)[0]


def _format_kuid(raw: bytes) -> str:
    if len(raw) != 8:
        return ""
    user_version, content = struct.unpack("<Ii", raw)
    version = (user_version >> 25) & 0x7F
    user = user_version & 0x1FFFFFF
    if user & 0x1000000:
        user -= 0x2000000
        # Trainz uses the sign extension bits as an apparent version 127 for
        # negative UserIDs; those are legacy KUIDs, not KUID2 revisions.
        version = 0
    if version:
        return f"<kuid2:{user}:{content}:{version}>"
    return f"<kuid:{user}:{content}>"


def _parse_file_tree(data: mmap.mmap, start: int, end: int, prefix: str, files: list[FileEntry], depth: int = 0) -> None:
    if depth > 64:
        raise CdpError("Слишком глубокая вложенность папок в CDP.")
    for tag in _iter_tags(data, start, end):
        if tag.tag_type == CONTAINER:
            _parse_file_tree(data, tag.value_start, tag.end, f"{prefix}{tag.name}/", files, depth + 1)
        else:
            files.append(FileEntry(f"{prefix}{tag.name}", tag.value_start, tag.end, tag.tag_type))


def _parse_asset(data: mmap.mmap, tag: Tag) -> Asset:
    asset = Asset(container_name=tag.name)
    try:
        asset.kuid = tag.name if tag.name.startswith("<kuid") else ""
        for child in _iter_tags(data, tag.value_start, tag.end):
            if child.tag_type == STRING:
                value = _read_string(data, child)
                if child.name == "username": asset.username = value
                elif child.name == "kind": asset.kind = value
                elif child.name == "trainz-build": asset.trainz_build = value
                elif child.name == "category-region": asset.category_region = value
                elif child.name == "category-era": asset.category_era = value
                elif child.name == "compression": asset.compression = value
            elif child.tag_type == INT32 and child.name == "trainz-build":
                raw = _read_int(data, child)
                asset.trainz_build = str(raw) if raw is not None else ""
            elif child.tag_type == FLOAT32 and child.name == "trainz-build":
                raw = _read_float(data, child)
                asset.trainz_build = str(raw) if raw is not None else ""
            elif child.tag_type == KUID and child.name == "kuid":
                asset.kuid = _format_kuid(bytes(data[child.value_start:child.end])) or asset.kuid
            elif child.tag_type == CONTAINER and child.name == "files":
                _parse_file_tree(data, child.value_start, child.end, "", asset.files)
            elif child.tag_type == CONTAINER and child.name == "kuid-table":
                for dependency in _iter_tags(data, child.value_start, child.end):
                    if dependency.tag_type == KUID:
                        kuid = _format_kuid(bytes(data[dependency.value_start:dependency.end]))
                        if kuid:
                            asset.dependencies.append(kuid)
                    elif dependency.tag_type == INT32 and dependency.value_size >= 8:
                        # Legacy tables may store an implicit user ID -1 plus a content ID.
                        content_id = _read_int(data, dependency)
                        if content_id is not None:
                            asset.dependencies.append(f"<kuid:-1:{content_id}>")
    except CdpError:
        raise
    except Exception as exc:
        raise CdpError(f"Не удалось разобрать asset {tag.name}: {exc}") from exc
    return asset


class CdpArchive:
    """Memory-mapped CDP reader; large files are not copied into RAM."""
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._file = None
        self._map = None
        self.info: ArchiveInfo | None = None

    def __enter__(self) -> "CdpArchive":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> ArchiveInfo:
        self.close()
        if not self.path.is_file():
            raise CdpError(f"Файл не найден: {self.path}")
        size = self.path.stat().st_size
        if size < HEADER_SIZE:
            raise CdpError("Файл слишком короткий и не является корректным CDP.")
        self._file = self.path.open("rb")
        try:
            self._map = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
            data = self._map
            if data[:4] != MAGIC:
                raise CdpError("Неизвестная сигнатура. Ожидался Trainz CDP с заголовком ACS$.")
            version, reserved, declared = struct.unpack_from("<III", data, 4)
            actual = size - HEADER_SIZE
            warnings: list[str] = []
            if version != 1:
                warnings.append(f"Необычная версия CDP-контейнера: {version}.")
            if reserved != 0:
                warnings.append(f"Зарезервированное поле заголовка не равно нулю: {reserved}.")
            if declared != actual:
                warnings.append(f"Размер данных в заголовке ({declared}) не совпадает с фактическим ({actual}).")
            top = list(_iter_tags(data, HEADER_SIZE, size))
            assets_tag = next((t for t in top if t.name == "assets" and t.tag_type == CONTAINER), None)
            if assets_tag is None:
                raise CdpError("В CDP не найден контейнер assets.")
            assets = [_parse_asset(data, t) for t in _iter_tags(data, assets_tag.value_start, assets_tag.end)]
            self.info = ArchiveInfo(str(self.path), version, declared, actual, assets, warnings)
            return self.info
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._map is not None:
            self._map.close()
            self._map = None
        if self._file is not None:
            self._file.close()
            self._file = None

    def extract_asset(
        self,
        asset: Asset,
        destination: str | Path,
        *,
        progress: Callable[[int, int, str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> Path:
        if self._map is None or self.info is None:
            raise CdpError("Сначала откройте CDP-файл.")
        root = Path(destination).expanduser().resolve()
        root_existed = root.exists()
        if root_existed and (not root.is_dir() or any(root.iterdir())):
            raise CdpError(f"Папка назначения не пуста или недоступна: {root}. Выберите пустую папку.")
        root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{root.name}.extract-", dir=root.parent))
        try:
            seen: set[str] = set()
            terrain_tiles: list[dict] = []
            terrain_errors: list[dict] = []
            terrain_tile_count = sum(
                1 for item in asset.files
                if tile_coordinates_from_filename(item.path) is not None
            ) if asset.is_route else 0
            total = len(asset.files)
            for index, entry in enumerate(asset.files, start=1):
                if cancelled and cancelled():
                    raise InterruptedError("Извлечение отменено пользователем.")
                if entry.tag_type != BINARY:
                    raise CdpError(f"Файл {entry.path} имеет неожиданный тип тега {entry.tag_type}.")
                relative = _safe_relative_path(entry.path)
                key = relative.as_posix().casefold()
                if key in seen:
                    raise CdpError(f"В CDP обнаружено повторяющееся имя файла: {entry.path}")
                seen.add(key)
                target = (staging / Path(*relative.parts)).resolve()
                if staging != target and staging not in target.parents:
                    raise CdpError(f"Небезопасный путь в архиве: {entry.path}")
                blob = bytes(self._map[entry.offset:entry.end])
                try:
                    if asset.compression.upper() == "LZSS":
                        payload = decode_blob(blob)
                    elif asset.compression.strip() == "":
                        payload = blob
                    else:
                        raise CdpError(f"Неизвестный метод сжатия {asset.compression!r} для {entry.path}.")
                except LzssError as exc:
                    raise CdpError(f"Ошибка распаковки {entry.path}: {exc}") from exc
                if asset.is_route:
                    tile_coordinates = tile_coordinates_from_filename(relative.name)
                    if tile_coordinates is not None:
                        try:
                            tile = parse_gnd_tile(payload, include_vertices=False)
                            terrain_tiles.append(
                                tile.to_summary(
                                    file_path=relative.as_posix(),
                                    tile_x=tile_coordinates[0],
                                    tile_y=tile_coordinates[1],
                                )
                            )
                        except GndError as exc:
                            terrain_errors.append({"file": relative.as_posix(), "error": str(exc)})
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, temp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".part", dir=target.parent)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(payload)
                    os.replace(temp_name, target)
                except Exception:
                    try: os.unlink(temp_name)
                    except OSError: pass
                    raise
                if progress:
                    progress(index, total, entry.path)
            report = build_inventory(asset)
            report["extracted_file_count"] = total
            report["source_cdp"] = self.path.name
            if asset.is_route:
                parsed_vertices = sum(tile["vertex_count"] for tile in terrain_tiles)
                weighted_height = sum(
                    tile["height_mean_m"] * tile["vertex_count"] for tile in terrain_tiles
                )
                report["terrain_analysis"] = {
                    "status": (
                        "complete" if terrain_tile_count and len(terrain_tiles) == terrain_tile_count
                        else "partial" if terrain_tiles
                        else "unsupported_or_not_found"
                    ),
                    "format_versions": sorted({tile["format_version"] for tile in terrain_tiles}),
                    "tile_files_found": terrain_tile_count,
                    "tile_files_parsed": len(terrain_tiles),
                    "tile_files_failed": len(terrain_errors),
                    "grid_side_counts": {
                        str(side): sum(1 for tile in terrain_tiles if tile["grid_side"] == side)
                        for side in sorted({tile["grid_side"] for tile in terrain_tiles})
                    },
                    "total_vertices": parsed_vertices,
                    "height_min_m": min((tile["height_min_m"] for tile in terrain_tiles), default=None),
                    "height_max_m": max((tile["height_max_m"] for tile in terrain_tiles), default=None),
                    "height_mean_m": round(weighted_height / parsed_vertices, 3) if parsed_vertices else None,
                    "tiles": terrain_tiles,
                    "failed_tiles": terrain_errors,
                    "notes": [
                        "GND21 per-tile terrain was parsed for height samples and texture-layer references.",
                        "This is analysis only; no MSTS/Open Rails terrain files are generated.",
                        "The global mapfile.gnd index and non-version-21 GND formats are not decoded yet.",
                    ],
                }
            (staging / "route-inventory.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            # Publish the completed extraction in one directory rename. A failed
            # decode or cancellation never leaves a half-extracted route behind.
            if root.exists():
                root.rmdir()
            try:
                os.replace(staging, root)
            except Exception:
                if root_existed and not root.exists():
                    root.mkdir(parents=True, exist_ok=True)
                raise
            return root
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


def _safe_relative_path(value: str) -> PurePosixPath:
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
        raise CdpError(f"Небезопасный путь файла в CDP: {value!r}")
    safe_parts = []
    for part in path.parts:
        clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", part).rstrip(" .")
        if not clean or clean in (".", ".."):
            raise CdpError(f"Недопустимое имя файла в CDP: {value!r}")
        if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", clean, re.I):
            clean = "_" + clean
        safe_parts.append(clean)
    return PurePosixPath(*safe_parts)


def build_inventory(asset: Asset) -> dict:
    extensions = Counter(Path(entry.path).suffix.lower() or "[без расширения]" for entry in asset.files)
    tile_coordinates: dict[str, set[tuple[int, int]]] = {"gnd": set(), "trk": set(), "obs": set(), "vtx": set()}
    tile_pattern = re.compile(r"^mapfile_(-?\d+)_(-?\d+)\.(gnd|trk|obs|vtx)$", re.I)
    for entry in asset.files:
        match = tile_pattern.match(Path(entry.path).name)
        if match:
            x, y, extension = int(match.group(1)), int(match.group(2)), match.group(3).lower()
            tile_coordinates[extension].add((x, y))
    all_coords = set().union(*tile_coordinates.values())
    bounds = None
    if all_coords:
        xs = [coord[0] for coord in all_coords]
        ys = [coord[1] for coord in all_coords]
        bounds = {"min_x": min(xs), "max_x": max(xs), "min_y": min(ys), "max_y": max(ys)}
    return {
        "route_name": asset.username or asset.container_name,
        "kuid": asset.kuid or asset.container_name,
        "kind": asset.kind,
        "trainz_build_raw": asset.trainz_build,
        "category_region": asset.category_region,
        "category_era": asset.category_era,
        "compression": asset.compression,
        "file_count": len(asset.files),
        "dependency_count": len(asset.dependencies),
        "dependencies": sorted(set(asset.dependencies)),
        "file_extensions": dict(sorted(extensions.items())),
        "tile_files": {key: len(value) for key, value in tile_coordinates.items()},
        "unique_tile_coordinates": len(all_coords),
        "tile_coordinate_bounds": bounds,
        "required_route_files": {
            "mapfile.gnd (global terrain/index)": any(Path(entry.path).name.casefold() == "mapfile.gnd" for entry in asset.files),
            "terrain tile files (*.gnd)": bool(tile_coordinates["gnd"]),
            "track tile files (*.trk)": bool(tile_coordinates["trk"]),
            "object tile files (*.obs)": bool(tile_coordinates["obs"]),
            "vertex tile files (*.vtx)": bool(tile_coordinates["vtx"]),
            "mapfile.lyr": any(Path(entry.path).name.casefold() == "mapfile.lyr" for entry in asset.files),
            "mapfile.trc": any(Path(entry.path).name.casefold() == "mapfile.trc" for entry in asset.files),
        },
        "conversion_status": "not_implemented",
        "notes": [
            "CDP structure and embedded file inventory were read; this report does not claim that Trainz terrain, track, or scenery has been converted.",
            "A complete MSTS/Open Rails export requires version-specific parsers for Trainz GND/TRK/OBS/VTX data and validated MSTS writers.",
        ],
    }
