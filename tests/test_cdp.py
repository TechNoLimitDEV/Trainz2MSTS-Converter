import json
import struct
from pathlib import Path

import pytest

from trainz2msts.cdp import CdpArchive, CdpError, _format_kuid, build_inventory


def tag(name: str, tag_type: int, payload: bytes = b"") -> bytes:
    encoded = name.encode("utf-8") + b"\x00"
    body = bytes([len(encoded)]) + encoded + bytes([tag_type]) + payload
    return struct.pack("<I", len(body)) + body


def container(name: str, *children: bytes) -> bytes:
    return tag(name, 0, b"".join(children))


def make_cdp(path: Path):
    payload = b"HELLO"
    blob = struct.pack("<I", len(payload)) + b"\x00" + payload
    asset = container(
        "<kuid2:123:456:1>",
        tag("kind", 3, b"map\x00"),
        tag("username", 3, b"Unit Test Route\x00"),
        tag("compression", 3, b"LZSS\x00"),
        container("files", tag("mapfile.gnd", 4, blob)),
    )
    body = b"".join([
        container("assets", asset),
        container("contents-table"),
        container("kuid-table"),
        container("obsolete-table"),
        tag("kind", 3, b"archive\x00"),
        tag("package-version", 1, struct.pack("<i", 1)),
        tag("username", 3, b"unknown\x00"),
    ])
    path.write_bytes(b"ACS$" + struct.pack("<III", 1, 0, len(body)) + body)


def test_reads_asset_and_file_tree(tmp_path):
    source = tmp_path / "route.cdp"
    make_cdp(source)
    with CdpArchive(source) as archive:
        assert archive.info is not None
        assert len(archive.info.assets) == 1
        asset = archive.info.assets[0]
        assert asset.username == "Unit Test Route"
        assert asset.kind == "map"
        assert asset.kuid == "<kuid2:123:456:1>"
        assert [entry.path for entry in asset.files] == ["mapfile.gnd"]
        report = build_inventory(asset)
        assert report["file_count"] == 1
        assert report["required_route_files"]["mapfile.gnd (global terrain/index)"] is True


def test_reads_single_decompressed_asset_file(tmp_path):
    source = tmp_path / "route.cdp"
    make_cdp(source)
    with CdpArchive(source) as archive:
        asset = archive.info.assets[0]
        assert archive.read_asset_file(asset, "mapfile.gnd") == b"HELLO"
        with pytest.raises(FileNotFoundError):
            archive.read_asset_file(asset, "missing.gnd")


def test_extracts_files_and_inventory(tmp_path):
    source = tmp_path / "route.cdp"
    destination = tmp_path / "output"
    destination.mkdir()
    make_cdp(source)
    with CdpArchive(source) as archive:
        archive.extract_asset(archive.info.assets[0], destination)
    assert (destination / "mapfile.gnd").read_bytes() == b"HELLO"
    report = json.loads((destination / "route-inventory.json").read_text(encoding="utf-8"))
    assert report["route_name"] == "Unit Test Route"


def test_rejects_non_cdp(tmp_path):
    source = tmp_path / "bad.cdp"
    source.write_bytes(b"not a cdp")
    with pytest.raises(CdpError):
        with CdpArchive(source):
            pass


def test_kuid_negative_user_is_legacy():
    # -1 in the signed 25-bit UserID field appears with high version bits set.
    raw = struct.pack("<Ii", 0xFFFFFFFF, 6270)
    assert _format_kuid(raw) == "<kuid:-1:6270>"
