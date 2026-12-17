import struct

import pytest

from trainz2msts.terrain import (
    TerrainError,
    TerrainSectionRef,
    parse_gnd_index,
    parse_gnd_tile,
    parse_route_terrain,
)


def make_index(section_type="sceS"):
    data = bytearray(b"GND\x15")
    data += struct.pack("<III", 0x01000000, 0, 1)
    data += struct.pack("<ii", 12, -3)
    data += section_type.encode("ascii")
    data += struct.pack("<BI", 4, 0x12345678)
    data += struct.pack("<I", 1)
    data += struct.pack("<II", 6270, 0xFFFFFFFF)
    data += b"\x00\x00"
    return bytes(data)


def make_tile(section_type="sceS"):
    side = 76 if section_type == "sceS" else 148
    data = bytearray(struct.pack("<II", 21, 1))
    data += struct.pack("<fII", 1.0, 6270, 0xFFFFFFFF)
    data += struct.pack("<I", 1)  # one water record
    data += struct.pack("<hhf", 1, 2, 3.5)
    for i in range(side * side):
        if i == 0:
            data += bytes([0xFD, 0, 0]) + struct.pack("<f", 10.0)
        elif i == 1:
            data += bytes([0, 255, 0, 0, 128, 0, 0xFF]) + struct.pack("<f", 20.0)
        else:
            data += bytes([0xFE, 0, 0])
    data += b"\x00\x00"
    return bytes(data)


def test_parses_gnd21_index():
    index = parse_gnd_index(make_index())
    assert index.version == 21
    assert len(index.sections) == 1
    assert index.sections[0].x == 12
    assert index.sections[0].y == -3
    assert index.sections[0].texture_kuids == ("<kuid:-1:6270>",)
    assert index.tail_size == 2


def test_parses_sces_and_5ces_tiles():
    for section_type, side in (("sceS", 76), ("5ceS", 148)):
        section = TerrainSectionRef(0, 0, section_type, 4, 0, ())
        summary = parse_gnd_tile(make_tile(section_type), section)
        assert summary.side == side
        assert summary.vertex_count == side * side
        assert summary.water_records == 1
        assert summary.min_height == 0.0
        assert summary.max_height == 20.0
        assert summary.trailing_bytes == 2
        assert summary.max_layers_at_vertex == 2
        assert summary.vertices_with_multiple_layers == 1


def test_rejects_unknown_gnd_version():
    with pytest.raises(TerrainError, match="версия GND"):
        parse_gnd_index(b"GND\x0d" + b"\x00" * 32)


def test_parses_route_terrain_from_callback():
    index = make_index("sceS")
    tile = make_tile("sceS")
    files = {"mapfile.gnd": index, "mapfile_12_-3.gnd": tile}
    report = parse_route_terrain(lambda name: files[name])
    assert report.section_count == 1
    assert report.parsed_tiles == 1
    assert not report.missing_tiles
    assert not report.errors
    assert report.total_vertices == 76 * 76
    assert report.total_water_records == 1
