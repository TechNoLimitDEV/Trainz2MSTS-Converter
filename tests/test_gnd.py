import struct

import pytest

from trainz2msts.gnd import GndError, parse_gnd_tile, tile_coordinates_from_filename


def make_tile(side: int, version: int = 21) -> bytes:
    data = bytearray(struct.pack("<II", version, 250))
    for index in range(250):
        if index == 0:
            # Legacy KUID -1:6270; top seven bits are the plain-version sentinel.
            data.extend(struct.pack("<fII", 1.0, 6270, 0xFFFFFFFF))
        else:
            data.extend(struct.pack("<f", 0.0))

    data.extend(struct.pack("<IHHf", 1, 3, 4, 12.5))
    for index in range(side * side):
        if index == 0:
            data.extend(bytes((0xFE, 0, 7)))
        elif index == 1:
            data.extend(bytes((0xFD, 1, 9)))
            data.extend(struct.pack("<f", 123.25))
        elif index == 2:
            data.append(0xFF)
            data.extend(struct.pack("<f", 7.5))
        elif index == 3:
            # Texture 2 (weight 200), then texture 3 (weight 100).
            data.extend(bytes((2, 200, 1, 3, 100, 2, 0xFF)))
            data.extend(struct.pack("<f", 8.5))
        else:
            data.extend(bytes((0xFD, 0, 0)))
            data.extend(struct.pack("<f", float(index % 17)))
    data.extend(b"\x00\x00")
    return bytes(data)


@pytest.mark.parametrize(("side", "spacing"), [(76, 10.0), (148, 5.0)])
def test_detects_gnd21_grid_and_decodes_heights(side, spacing):
    tile = parse_gnd_tile(make_tile(side))
    assert tile.version == 21
    assert tile.side == side
    assert tile.vertex_count == side * side
    assert tile.grid_spacing_m == pytest.approx(spacing)
    assert tile.height_min == 0.0
    assert tile.height_max == 123.25
    assert len(tile.heights) == side * side
    assert len(tile.vertex_layers) == side * side


def test_decodes_texture_slots_cells_and_vertex_layers():
    tile = parse_gnd_tile(make_tile(76))
    assert tile.texture_slots[0].index == 0
    assert tile.texture_slots[0].kuid == "<kuid:-1:6270>"
    assert tile.cells[0].column == 3
    assert tile.cells[0].row == 4
    assert tile.cells[0].value == pytest.approx(12.5)
    assert tile.vertex_layers[0][0].weight == 255
    assert tile.vertex_layers[0][0].extra == 7
    assert [layer.texture_index for layer in tile.vertex_layers[3]] == [2, 3]
    assert [layer.weight for layer in tile.vertex_layers[3]] == [200, 100]
    assert tile.trailing_bytes == b"\x00\x00"


def test_summary_mode_does_not_retain_all_vertices():
    tile = parse_gnd_tile(make_tile(76), include_vertices=False)
    summary = tile.to_summary(file_path="mapfile_-2_7.gnd", tile_x=-2, tile_y=7)
    assert tile.heights is None
    assert tile.vertex_layers is None
    assert summary["grid_side"] == 76
    assert summary["tile_x"] == -2
    assert summary["tile_y"] == 7
    assert summary["texture_slots"][0]["kuid"] == "<kuid:-1:6270>"


def test_rejects_unsupported_version_and_truncated_data():
    with pytest.raises(GndError, match="Неподдерживаемая версия GND"):
        parse_gnd_tile(make_tile(76, version=20))
    with pytest.raises(GndError):
        parse_gnd_tile(make_tile(76)[:-12])


def test_tile_coordinates_from_filename():
    assert tile_coordinates_from_filename("mapfile_-12_3.gnd") == (-12, 3)
    assert tile_coordinates_from_filename("MAPFILE_70_-13.GND") == (70, -13)
    assert tile_coordinates_from_filename("mapfile.gnd") is None
    assert tile_coordinates_from_filename("mapfile_index.gnd") is None
