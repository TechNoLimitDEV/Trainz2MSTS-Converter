import struct

import pytest

from trainz2msts.lzss import LzssError, decode_blob


def test_stored_blob():
    payload = b"Trainz test payload"
    blob = struct.pack("<I", len(payload)) + b"\x00" + payload
    assert decode_blob(blob) == payload


def test_mode_zero_literals():
    payload = b"ABC"
    blob = struct.pack("<I", len(payload)) + b"\x06" + struct.pack("<I", 0) + payload
    assert decode_blob(blob) == payload


def test_rejects_short_blob():
    with pytest.raises(LzssError):
        decode_blob(b"\x01\x02")


def test_rejects_oversized_declaration():
    blob = struct.pack("<I", 1024) + b"\x00" + b"x"
    with pytest.raises(LzssError):
        decode_blob(blob, max_output_size=128)
