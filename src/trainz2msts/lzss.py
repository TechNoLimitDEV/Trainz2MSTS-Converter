"""Decoder for the LZSS variants used by Trainz CDP binary file tags.

The format is documented from public reverse-engineering notes in
SilverGreen93/CDPExplorer (see THIRD_PARTY_NOTICES.md). This implementation is
an independent Python implementation of that published format description.
"""
from __future__ import annotations

import struct

MODE_TABLE = {0: (8, 16, 4), 1: (12, 64, 6), 2: (14, 64, 8)}
LENGTH_TABLE = (
    (0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (5, 1), (7, 1), (9, 2),
    (13, 2), (17, 3), (25, 3), (33, 4), (49, 4), (65, 5), (97, 5), (129, 7),
)
LEAF = 0x8000
FIRST_LENGTH_SYMBOL = 0x100
END_OF_STREAM = 0x110
LITERAL_SYMBOLS = 0x111


class LzssError(ValueError):
    """A malformed, unsupported, or truncated Trainz LZSS blob."""


def _copy_match(output: bytearray, distance: int, length: int) -> None:
    # Trainz's decoder treats bytes before the beginning of the window as zero.
    for _ in range(length):
        output.append(output[-distance] if 0 < distance <= len(output) else 0)


class _ByteReader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise LzssError("compressed payload ended unexpectedly")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u16(self) -> int:
        return self.byte() | (self.byte() << 8)

    def u32(self) -> int:
        return self.byte() | (self.byte() << 8) | (self.byte() << 16) | (self.byte() << 24)


def _decode_mode0(payload: bytes, expected: int) -> bytes:
    reader = _ByteReader(payload)
    output = bytearray()
    flags = 0
    bits_left = 0

    def bit() -> int:
        nonlocal flags, bits_left
        if bits_left == 0:
            flags = reader.u32()
            bits_left = 32
        result = flags & 1
        flags >>= 1
        bits_left -= 1
        return result

    while len(output) < expected:
        if bit() == 0:
            output.append(reader.byte())
        else:
            code = bit() | (bit() << 1) | (bit() << 2)
            if code == 7:
                code = reader.byte()
            distance = reader.byte()
            _copy_match(output, distance, code + 3)
    return bytes(output[:expected])


def _decode_token_mode(payload: bytes, expected: int, mode: int) -> bytes:
    window_bits = MODE_TABLE[mode][0]
    window_mask = (1 << window_bits) - 1
    length_mask = (1 << (16 - window_bits)) - 1
    reader = _ByteReader(payload)
    output = bytearray()
    flags = 0
    mask = 0

    def bit() -> int:
        nonlocal flags, mask
        mask = (mask << 1) & 0xFFFFFFFF
        if mask == 0:
            flags = reader.u32()
            mask = 1
        return 1 if flags & mask else 0

    while len(output) < expected:
        if bit():
            token = reader.u16()
            code = (token >> window_bits) & length_mask
            if code == length_mask:
                code = reader.byte()
            _copy_match(output, token & window_mask, code + 3)
        elif bit():
            count = reader.byte() + 3
            if reader.pos + count > len(payload):
                raise LzssError("literal run exceeds compressed payload")
            output.extend(payload[reader.pos:reader.pos + count])
            reader.pos += count
        else:
            output.append(reader.byte())
    return bytes(output[:expected])


class _AdaptiveHuffman:
    """Trainz's adaptive Huffman tree, using the documented node layout."""
    def __init__(self, symbol_count: int):
        leaves = (symbol_count + 1) & ~1
        total = leaves * 2 - 1
        self.leaves = leaves
        self.root = total - 1
        self.freq = [0] * (total + 1)
        self.son = [0] * total
        self.parent = [0] * total
        self.symbol_to_node = [0] * leaves
        for leaf in range(leaves):
            self.freq[leaf] = 1
            self.son[leaf] = LEAF | leaf
            self.symbol_to_node[leaf] = leaf
        first, node = 0, leaves
        while node < total:
            self.freq[node] = self.freq[first] + self.freq[first + 1]
            self.son[node] = first
            self.parent[first] = self.parent[first + 1] = node
            first += 2
            node += 1
        self.parent[self.root] = -1
        self.freq[total] = 0xFFFFFFFF

    def decode(self, get_bit) -> int:
        node = self.son[self.root]
        while not (node & LEAF):
            node = self.son[node + get_bit()]
        symbol = node & 0x7FFF
        self.update(symbol)
        return symbol

    def update(self, symbol: int) -> None:
        if self.freq[self.root] >= 0x8000:
            self.rebuild()
        node = self.symbol_to_node[symbol]
        while True:
            self.freq[node] += 1
            weight = self.freq[node]
            if self.freq[node + 1] < weight:
                other = node + 2
                while self.freq[other] < weight:
                    other += 1
                other -= 1
                moved, mine = self.son[other], self.son[node]
                if moved & LEAF:
                    self.symbol_to_node[moved & 0x7FFF] = node
                else:
                    self.parent[moved] = self.parent[moved + 1] = node
                if mine & LEAF:
                    self.symbol_to_node[mine & 0x7FFF] = other
                else:
                    self.parent[mine] = self.parent[mine + 1] = other
                self.freq[node] = self.freq[other]
                self.freq[other] = weight
                self.son[node] = moved
                self.son[other] = mine
                node = other
            node = self.parent[node]
            if node == self.root:
                break
        self.freq[self.root] += 1

    def _shift_up(self, slot: int) -> None:
        child = self.son[slot]
        if child & LEAF:
            self.symbol_to_node[child & 0x7FFF] += 1
        else:
            self.parent[child] += 1
            self.parent[child + 1] += 1

    def rebuild(self) -> None:
        freq, son, parent, symbol_to_node = self.freq, self.son, self.parent, self.symbol_to_node
        root = self.root
        leaves_left = self.leaves
        for node in range(root + 1):
            if son[node] & LEAF:
                freq[node] = (freq[node] + 1) >> 1
            parent[node] = -2
        slot = 0
        pair = 0
        while True:
            while pair < root and parent[pair] != -2:
                pair += 1
            if pair >= root:
                break
            first = pair
            pair += 2
            while slot <= root:
                if son[slot] & LEAF:
                    leaves_left -= 1
                elif parent[slot] == -2:
                    break
                slot += 1
            weight = freq[first] + freq[first + 1]
            position = slot
            freq[position] = weight
            following = slot + 1
            slot = following
            if freq[position - 1] > weight:
                walk = position - 1
                while True:
                    self._shift_up(walk)
                    walk -= 1
                    if not freq[walk] > weight:
                        break
                walk += 1
                freq[walk + 1:position + 1] = freq[walk:position]
                son[walk + 1:position + 1] = son[walk:position]
                position = walk
            elif leaves_left > 0:
                walker = following
                while True:
                    while walker < root and not (son[walker] & LEAF):
                        walker += 1
                    if walker == root or freq[walker] >= weight:
                        break
                    freq[position] = freq[walker]
                    son[position] = son[walker]
                    parent[position] = -2
                    symbol_to_node[son[walker] & 0x7FFF] = position
                    leaves_left -= 1
                    son[walker] = 0
                    position = following
                    following = position + 1
                    slot = following
                    if leaves_left == 0:
                        break
            freq[position] = weight
            son[position] = first
            parent[first] = parent[first + 1] = position
        parent[root] = -1


def _decode_huffman(payload: bytes, expected: int, mode: int) -> bytes:
    window_bits, high_symbols, low_bits = MODE_TABLE[mode]
    window_mask = (1 << window_bits) - 1
    bit_position = 0

    def get_bit() -> int:
        nonlocal bit_position
        byte_index = bit_position >> 3
        value = payload[byte_index] if byte_index < len(payload) else 0
        result = (value >> (bit_position & 7)) & 1
        bit_position += 1
        return result

    def get_bits(count: int) -> int:
        value = 0
        for index in range(count):
            value |= get_bit() << index
        return value

    literals = _AdaptiveHuffman(LITERAL_SYMBOLS)
    distances = _AdaptiveHuffman(high_symbols)
    output = bytearray()
    while len(output) < expected:
        symbol = literals.decode(get_bit)
        if symbol == END_OF_STREAM:
            break
        if symbol < FIRST_LENGTH_SYMBOL:
            output.append(symbol)
            continue
        try:
            base, extra = LENGTH_TABLE[symbol - FIRST_LENGTH_SYMBOL]
        except IndexError as exc:
            raise LzssError(f"invalid Huffman length symbol {symbol}") from exc
        length = base + get_bits(extra) + 3
        high = distances.decode(get_bit)
        distance = ((high << low_bits) + get_bits(low_bits)) & window_mask
        _copy_match(output, distance, length)
    return bytes(output[:expected])


def _decode_blob_python(blob: bytes, *, max_output_size: int = 512 * 1024 * 1024) -> bytes:
    """Decode one BINARY tag value, including its five-byte Trainz header."""
    if len(blob) < 5:
        raise LzssError("binary tag is too short for a Trainz compression header")
    expected = struct.unpack_from("<I", blob, 0)[0]
    header = blob[4]
    mode, method = (header >> 4) & 0x03, header & 0x0F
    if expected > max_output_size:
        raise LzssError(f"declared output size {expected:,} exceeds safety limit {max_output_size:,}")
    payload = blob[5:]
    if method == 0:
        decoded = payload[:expected]
    elif mode == 0:
        decoded = _decode_mode0(payload, expected)
    elif mode == 3:
        raise LzssError(f"unsupported LZSS mode in header 0x{header:02x}")
    elif method < 7:
        decoded = _decode_token_mode(payload, expected, mode)
    else:
        decoded = _decode_huffman(payload, expected, mode)
    if len(decoded) != expected:
        raise LzssError(f"decompressed length mismatch: expected {expected:,}, got {len(decoded):,}")
    return decoded



try:
    from ._lzss_native import decode_blob as _decode_blob_native
except ImportError:  # Source-only fallback when no C++ compiler is available.
    _decode_blob_native = None


def decode_blob(blob: bytes, *, max_output_size: int = 512 * 1024 * 1024) -> bytes:
    """Decode one Trainz CDP binary tag, preferring the optimized native core."""
    if _decode_blob_native is not None:
        try:
            return _decode_blob_native(blob, max_output_size=max_output_size)
        except ValueError as exc:
            raise LzssError(str(exc)) from exc
    return _decode_blob_python(blob, max_output_size=max_output_size)
