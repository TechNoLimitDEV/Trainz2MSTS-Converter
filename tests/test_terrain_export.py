import struct

import pytest

from trainz2msts.terrain import TerrainError, TerrainSectionRef
from trainz2msts.terrain_export import (
    _HeightField,
    _terrain_descriptor,
    _tile_name,
    export_trainz_to_openrails,
    parse_gnd_tile_heights,
)


def make_index(section_type="sceS", x=12, y=-3):
    data = bytearray(b"GND\x15")
    data += struct.pack("<III", 0, 0, 1)
    data += struct.pack("<ii", x, y)
    data += section_type.encode("ascii")
    data += struct.pack("<BI", 0, 0)
    data += struct.pack("<I", 1)
    data += struct.pack("<II", 6270, 0xFFFFFFFF)
    data += b"\x00\x00"
    return bytes(data)


def make_tile(section_type="sceS"):
    side = 76 if section_type == "sceS" else 148
    data = bytearray(struct.pack("<II", 21, 1))
    data += struct.pack("<fII", 1.0, 6270, 0xFFFFFFFF)
    data += struct.pack("<I", 0)  # no water records
    for row in range(side):
        for column in range(side):
            height = column * 0.1 + row * 0.2
            data += bytes([0xFD, 0, 0]) + struct.pack("<f", height)
    data += b"\x00\x00"
    return bytes(data)


def make_continuous_tile(base_south, base_east, section_type="sceS"):
    side = 76 if section_type == "sceS" else 148
    spacing = 10.0 if section_type == "sceS" else 5.0
    data = bytearray(struct.pack("<II", 21, 1))
    data += struct.pack("<fII", 1.0, 6270, 0xFFFFFFFF)
    data += struct.pack("<I", 0)
    for row in range(side):
        for column in range(side):
            south = base_south + (column - 2) * spacing
            east = base_east + (row - 2) * spacing
            height = south * 0.01 + east * 0.02
            data += bytes([0xFD, 0, 0]) + struct.pack("<f", height)
    data += b"\x00\x00"
    return bytes(data)


def test_reads_baseboard_heights_for_both_gnd21_grid_types():
    for kind, side, sample_side, spacing in (
        ("sceS", 76, 73, 10.0),
        ("5ceS", 148, 145, 5.0),
    ):
        section = TerrainSectionRef(0, 0, kind, 0, 0, ())
        board = parse_gnd_tile_heights(make_tile(kind), section)
        assert board.side == side
        assert board.sample_side == sample_side
        assert board.spacing == spacing
        assert len(board.heights) == side * side
        assert board.height_at(2, 3) == pytest.approx(1.4)


def test_height_field_interpolates_gnd_grid_in_metres():
    section = TerrainSectionRef(0, 0, "sceS", 0, 0, ())
    board = parse_gnd_tile_heights(make_tile(), section)
    field = _HeightField([board])
    # GND columns map to Trainz X/south; rows map to Trainz Y/east.
    assert field.sample(100.0, 200.0) == pytest.approx(4.6)
    assert field.sample(721.0, 10.0) is None


def test_adjacent_baseboards_stitch_on_the_720m_core_edges():
    left = parse_gnd_tile_heights(
        make_continuous_tile(0.0, 0.0),
        TerrainSectionRef(0, 0, "sceS", 0, 0, ()),
    )
    south = parse_gnd_tile_heights(
        make_continuous_tile(720.0, 0.0),
        TerrainSectionRef(1, 0, "sceS", 0, 0, ()),
    )
    east = parse_gnd_tile_heights(
        make_continuous_tile(0.0, 720.0),
        TerrainSectionRef(0, 1, "sceS", 0, 0, ()),
    )
    field = _HeightField([left, south, east])
    assert field.sample(120.0, 720.0) == pytest.approx(9.6)
    assert field.sample(720.0, 120.0) == pytest.approx(15.6)


def test_tile_name_is_stable_and_uses_msts_key_shape():
    assert _tile_name(0, 0).startswith("-")
    assert len(_tile_name(0, 0)) == 9
    assert _tile_name(0, 0) != _tile_name(1, 0)


def test_terrain_descriptor_has_valid_simisa_container():
    data = _terrain_descriptor("-55555554", -10.0, 0.001, True)
    assert data.startswith(b"SIMISA@@@@@@@@@@JINX0t6b______\r\n")
    token, length = struct.unpack_from("<iI", data, 32)
    assert token == 136
    assert 32 + 8 + length == len(data)


def test_exports_a_real_openrails_terrain_route(tmp_path):
    section = TerrainSectionRef(12, -3, "sceS", 0, 0, ())
    files = {
        "mapfile.gnd": make_index(),
        section.filename: make_tile(),
    }
    destination = tmp_path / "DemoRoute"
    progress = []
    report = export_trainz_to_openrails(
        lambda name: files[name],
        destination,
        route_name="Demo route",
        progress=lambda done, total, name: progress.append((done, total, name)),
    )

    assert report.route_path == str(destination.resolve())
    assert report.source_boards == 1
    assert report.terrain_tiles == 1
    assert report.valid_height_samples > 0
    assert report.masked_height_samples > 0
    assert report.min_height_m < report.max_height_m
    assert report.gnd_overlap_offset_samples == 2
    assert (destination / "DemoRoute.trk").is_file()
    assert (destination / "DemoRoute.tdb").is_file()
    trk_bytes = (destination / "DemoRoute.trk").read_bytes()
    assert trk_bytes[:30] == b"SIMISA@@@@@@@@@@JINX0r1t______"
    assert trk_bytes[30:34] == bytes((10, 10, 255, 254))
    trk_text = trk_bytes[34:].decode("utf-16le")
    assert "RouteStart (" in trk_text and "SpringClear ( )" in trk_text
    tdb_bytes = (destination / "DemoRoute.tdb").read_bytes()
    assert tdb_bytes[:30] == b"SIMISA@@@@@@@@@@JINX0T0t______"
    assert tdb_bytes[30:34] == bytes((10, 10, 255, 254))
    tdb_text = tdb_bytes[34:].decode("utf-16le")
    assert "TrackDB (" in tdb_text and "Serial ( 0 )" in tdb_text
    assert (destination / "TERRTEX" / "terrain.ace").read_bytes().startswith(b"SIMISA@@@@@@@@@@")
    assert (destination / "TERRTEX" / "microtex.ace").read_bytes().startswith(b"SIMISA@@@@@@@@@@")
    terrain_files = list((destination / "TILES").glob("*.t"))
    assert len(terrain_files) == 1
    tile_name = terrain_files[0].stem
    assert (destination / "TILES" / f"{tile_name}_y.raw").stat().st_size == 256 * 256 * 2
    assert (destination / "TILES" / f"{tile_name}_f.raw").stat().st_size == 256 * 256
    assert len(list((destination / "WORLD").glob("*.w"))) == 1
    assert json_report(destination)["route_id"] == "DemoRoute"
    assert progress


def json_report(destination):
    import json
    return json.loads((destination / "conversion-report.json").read_text(encoding="utf-8"))


def test_export_refuses_non_empty_destination(tmp_path):
    destination = tmp_path / "NotEmpty"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")
    files = {"mapfile.gnd": make_index(), "mapfile_12_-3.gnd": make_tile()}
    with pytest.raises(TerrainError, match="не пуста"):
        export_trainz_to_openrails(lambda name: files[name], destination)
    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_export_rejects_missing_gnd_tile_without_partial_output(tmp_path):
    destination = tmp_path / "Missing"
    with pytest.raises(TerrainError, match="Не найден обязательный файл"):
        export_trainz_to_openrails(lambda name: make_index() if name == "mapfile.gnd" else (_ for _ in ()).throw(KeyError(name)), destination)
    assert not destination.exists()
