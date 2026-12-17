#define PY_SSIZE_T_CLEAN
#include <Python.h>

#include <algorithm>
#include <cstdint>
#include <exception>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
constexpr int kLeaf = 0x8000;
constexpr int kFirstLengthSymbol = 0x100;
constexpr int kEndOfStream = 0x110;
constexpr int kLiteralSymbols = 0x111;
constexpr uint64_t kDefaultMaxOutput = 512ULL * 1024ULL * 1024ULL;

struct ModeInfo {
    int window_bits;
    int high_symbols;
    int low_bits;
};

ModeInfo mode_info(int mode) {
    switch (mode) {
        case 0: return {8, 16, 4};
        case 1: return {12, 64, 6};
        case 2: return {14, 64, 8};
        default: throw std::runtime_error("unsupported LZSS mode");
    }
}

class ByteReader {
public:
    ByteReader(const uint8_t* data, size_t size) : data_(data), size_(size), pos_(0) {}
    uint8_t byte() {
        if (pos_ >= size_) throw std::runtime_error("compressed payload ended unexpectedly");
        return data_[pos_++];
    }
    uint16_t u16() {
        const uint16_t a = byte();
        const uint16_t b = byte();
        return static_cast<uint16_t>(a | (b << 8));
    }
    uint32_t u32() {
        const uint32_t a = byte();
        const uint32_t b = byte();
        const uint32_t c = byte();
        const uint32_t d = byte();
        return a | (b << 8) | (c << 16) | (d << 24);
    }
    size_t pos() const { return pos_; }
private:
    const uint8_t* data_;
    size_t size_;
    size_t pos_;
};

void copy_match(std::vector<uint8_t>& out, size_t distance, size_t length) {
    for (size_t i = 0; i < length; ++i) {
        if (distance > 0 && distance <= out.size()) out.push_back(out[out.size() - distance]);
        else out.push_back(0);
    }
}

std::vector<uint8_t> decode_mode0(const uint8_t* payload, size_t payload_size, size_t expected) {
    ByteReader reader(payload, payload_size);
    std::vector<uint8_t> out;
    out.reserve(expected);
    uint32_t flags = 0;
    int bits_left = 0;
    auto bit = [&]() -> int {
        if (bits_left == 0) {
            flags = reader.u32();
            bits_left = 32;
        }
        const int result = static_cast<int>(flags & 1U);
        flags >>= 1;
        --bits_left;
        return result;
    };
    while (out.size() < expected) {
        if (bit() == 0) {
            out.push_back(reader.byte());
        } else {
            int code = bit() | (bit() << 1) | (bit() << 2);
            if (code == 7) code = reader.byte();
            const size_t distance = reader.byte();
            copy_match(out, distance, static_cast<size_t>(code + 3));
        }
    }
    out.resize(expected);
    return out;
}

std::vector<uint8_t> decode_token_mode(const uint8_t* payload, size_t payload_size, size_t expected, int mode) {
    const ModeInfo mi = mode_info(mode);
    const uint32_t window_mask = (1U << mi.window_bits) - 1U;
    const uint32_t length_mask = (1U << (16 - mi.window_bits)) - 1U;
    ByteReader reader(payload, payload_size);
    std::vector<uint8_t> out;
    out.reserve(expected);
    uint32_t flags = 0;
    uint32_t mask = 0;
    auto bit = [&]() -> int {
        mask = (mask << 1) & 0xFFFFFFFFU;
        if (mask == 0) {
            flags = reader.u32();
            mask = 1;
        }
        return (flags & mask) ? 1 : 0;
    };
    while (out.size() < expected) {
        if (bit()) {
            const uint32_t token = reader.u16();
            uint32_t code = (token >> mi.window_bits) & length_mask;
            if (code == length_mask) code = reader.byte();
            copy_match(out, token & window_mask, static_cast<size_t>(code + 3));
        } else if (bit()) {
            const size_t count = static_cast<size_t>(reader.byte()) + 3;
            if (reader.pos() + count > payload_size) throw std::runtime_error("literal run exceeds compressed payload");
            for (size_t i = 0; i < count; ++i) out.push_back(payload[reader.pos() + i]);
            // Consume the literal bytes using the reader's public byte method.
            // This loop is bounded by the payload length check above.
            for (size_t i = 0; i < count; ++i) reader.byte();
        } else {
            out.push_back(reader.byte());
        }
    }
    out.resize(expected);
    return out;
}

class BitReader {
public:
    BitReader(const uint8_t* data, size_t size) : data_(data), size_(size), bit_pos_(0) {}
    int bit() {
        const size_t byte_index = bit_pos_ >> 3;
        const uint8_t value = byte_index < size_ ? data_[byte_index] : 0;
        const int result = (value >> (bit_pos_ & 7U)) & 1U;
        ++bit_pos_;
        return result;
    }
    uint32_t bits(int count) {
        uint32_t value = 0;
        for (int i = 0; i < count; ++i) value |= static_cast<uint32_t>(bit()) << i;
        return value;
    }
private:
    const uint8_t* data_;
    size_t size_;
    size_t bit_pos_;
};

class AdaptiveHuffman {
public:
    explicit AdaptiveHuffman(int symbol_count) {
        leaves_ = (symbol_count + 1) & ~1;
        const int total = leaves_ * 2 - 1;
        root_ = total - 1;
        freq_.assign(total + 1, 0);
        son_.assign(total, 0);
        parent_.assign(total, 0);
        symbol_to_node_.assign(leaves_, 0);
        for (int leaf = 0; leaf < leaves_; ++leaf) {
            freq_[leaf] = 1;
            son_[leaf] = kLeaf | leaf;
            symbol_to_node_[leaf] = leaf;
        }
        int first = 0;
        int node = leaves_;
        while (node < total) {
            freq_[node] = freq_[first] + freq_[first + 1];
            son_[node] = first;
            parent_[first] = parent_[first + 1] = node;
            first += 2;
            ++node;
        }
        parent_[root_] = -1;
        freq_[total] = 0xFFFFFFFFU;
    }

    int decode(BitReader& bits) {
        int node = son_[root_];
        while ((node & kLeaf) == 0) node = son_[node + bits.bit()];
        const int symbol = node & 0x7FFF;
        update(symbol);
        return symbol;
    }

private:
    int leaves_ = 0;
    int root_ = 0;
    std::vector<uint32_t> freq_;
    std::vector<int> son_;
    std::vector<int> parent_;
    std::vector<int> symbol_to_node_;

    void shift_up(int slot) {
        const int child = son_[slot];
        if (child & kLeaf) {
            ++symbol_to_node_[child & 0x7FFF];
        } else {
            ++parent_[child];
            ++parent_[child + 1];
        }
    }

    void update(int symbol) {
        if (freq_[root_] >= 0x8000U) rebuild();
        int node = symbol_to_node_[symbol];
        while (true) {
            ++freq_[node];
            const uint32_t weight = freq_[node];
            if (freq_[node + 1] < weight) {
                int other = node + 2;
                while (freq_[other] < weight) ++other;
                --other;
                const int moved = son_[other];
                const int mine = son_[node];
                if (moved & kLeaf) symbol_to_node_[moved & 0x7FFF] = node;
                else parent_[moved] = parent_[moved + 1] = node;
                if (mine & kLeaf) symbol_to_node_[mine & 0x7FFF] = other;
                else parent_[mine] = parent_[mine + 1] = other;
                freq_[node] = freq_[other];
                freq_[other] = weight;
                son_[node] = moved;
                son_[other] = mine;
                node = other;
            }
            node = parent_[node];
            if (node == root_) break;
        }
        ++freq_[root_];
    }

    void rebuild() {
        const int root = root_;
        int leaves_left = leaves_;
        for (int node = 0; node <= root; ++node) {
            if (son_[node] & kLeaf) freq_[node] = (freq_[node] + 1U) >> 1;
            parent_[node] = -2;
        }
        int slot = 0;
        int pair = 0;
        while (true) {
            while (pair < root && parent_[pair] != -2) ++pair;
            if (pair >= root) break;
            const int first = pair;
            pair += 2;
            while (slot <= root) {
                if (son_[slot] & kLeaf) --leaves_left;
                else if (parent_[slot] == -2) break;
                ++slot;
            }
            const uint32_t weight = freq_[first] + freq_[first + 1];
            int position = slot;
            freq_[position] = weight;
            int following = slot + 1;
            slot = following;
            if (position > 0 && freq_[position - 1] > weight) {
                int walk = position - 1;
                while (true) {
                    shift_up(walk);
                    --walk;
                    if (!(freq_[walk] > weight)) break;
                }
                ++walk;
                for (int i = position; i > walk; --i) {
                    freq_[i] = freq_[i - 1];
                    son_[i] = son_[i - 1];
                }
                position = walk;
            } else if (leaves_left > 0) {
                int walker = following;
                while (true) {
                    while (walker < root && !(son_[walker] & kLeaf)) ++walker;
                    if (walker == root || freq_[walker] >= weight) break;
                    freq_[position] = freq_[walker];
                    son_[position] = son_[walker];
                    parent_[position] = -2;
                    symbol_to_node_[son_[walker] & 0x7FFF] = position;
                    --leaves_left;
                    son_[walker] = 0;
                    position = following;
                    following = position + 1;
                    slot = following;
                    if (leaves_left == 0) break;
                }
            }
            freq_[position] = weight;
            son_[position] = first;
            parent_[first] = parent_[first + 1] = position;
        }
        parent_[root] = -1;
    }
};

std::vector<uint8_t> decode_huffman(const uint8_t* payload, size_t payload_size, size_t expected, int mode) {
    const ModeInfo mi = mode_info(mode);
    const uint32_t window_mask = (1U << mi.window_bits) - 1U;
    BitReader bits(payload, payload_size);
    AdaptiveHuffman literals(kLiteralSymbols);
    AdaptiveHuffman distances(mi.high_symbols);
    std::vector<uint8_t> out;
    out.reserve(expected);
    static constexpr int length_base[16] = {0,1,2,3,4,5,7,9,13,17,25,33,49,65,97,129};
    static constexpr int length_extra[16] = {0,0,0,0,0,1,1,2,2,3,3,4,4,5,5,7};
    while (out.size() < expected) {
        const int symbol = literals.decode(bits);
        if (symbol == kEndOfStream) break;
        if (symbol < kFirstLengthSymbol) {
            out.push_back(static_cast<uint8_t>(symbol));
            continue;
        }
        const int length_index = symbol - kFirstLengthSymbol;
        if (length_index < 0 || length_index >= 16) throw std::runtime_error("invalid Huffman length symbol");
        const size_t length = static_cast<size_t>(length_base[length_index] + bits.bits(length_extra[length_index]) + 3);
        const int high = distances.decode(bits);
        const size_t distance = ((static_cast<uint32_t>(high) << mi.low_bits) + bits.bits(mi.low_bits)) & window_mask;
        copy_match(out, distance, length);
    }
    if (out.size() > expected) out.resize(expected);
    return out;
}

std::vector<uint8_t> decode_blob_impl(const uint8_t* blob, size_t blob_size, uint64_t max_output) {
    if (blob_size < 5) throw std::runtime_error("binary tag is too short for a Trainz compression header");
    const uint32_t expected32 = static_cast<uint32_t>(blob[0]) |
        (static_cast<uint32_t>(blob[1]) << 8) |
        (static_cast<uint32_t>(blob[2]) << 16) |
        (static_cast<uint32_t>(blob[3]) << 24);
    const uint64_t expected64 = expected32;
    if (expected64 > max_output) throw std::runtime_error("declared output size exceeds safety limit");
    const size_t expected = static_cast<size_t>(expected32);
    const uint8_t header = blob[4];
    const int mode = (header >> 4) & 0x03;
    const int method = header & 0x0F;
    const uint8_t* payload = blob + 5;
    const size_t payload_size = blob_size - 5;
    std::vector<uint8_t> decoded;
    if (method == 0) {
        const size_t count = std::min(expected, payload_size);
        decoded.assign(payload, payload + count);
    } else if (mode == 0) {
        decoded = decode_mode0(payload, payload_size, expected);
    } else if (mode == 3) {
        throw std::runtime_error("unsupported LZSS mode 3");
    } else if (method < 7) {
        decoded = decode_token_mode(payload, payload_size, expected, mode);
    } else {
        decoded = decode_huffman(payload, payload_size, expected, mode);
    }
    if (decoded.size() != expected) throw std::runtime_error("decompressed length mismatch");
    return decoded;
}

PyObject* py_decode_blob(PyObject*, PyObject* args, PyObject* kwargs) {
    PyObject* input = nullptr;
    unsigned long long max_output = kDefaultMaxOutput;
    static const char* kwlist[] = {"blob", "max_output_size", nullptr};
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "O|K", const_cast<char**>(kwlist), &input, &max_output)) return nullptr;
    if (!PyBytes_Check(input)) {
        PyErr_SetString(PyExc_TypeError, "blob must be bytes");
        return nullptr;
    }
    char* data = nullptr;
    Py_ssize_t size = 0;
    if (PyBytes_AsStringAndSize(input, &data, &size) < 0) return nullptr;
    try {
        const auto decoded = decode_blob_impl(reinterpret_cast<const uint8_t*>(data), static_cast<size_t>(size), max_output);
        return PyBytes_FromStringAndSize(reinterpret_cast<const char*>(decoded.data()), static_cast<Py_ssize_t>(decoded.size()));
    } catch (const std::exception& exc) {
        PyErr_SetString(PyExc_ValueError, exc.what());
        return nullptr;
    }
}

PyMethodDef methods[] = {
    {"decode_blob", reinterpret_cast<PyCFunction>(py_decode_blob), METH_VARARGS | METH_KEYWORDS,
     "Decode one Trainz CDP binary tag value."},
    {nullptr, nullptr, 0, nullptr}
};

PyModuleDef module = {
    PyModuleDef_HEAD_INIT,
    "_lzss_native",
    "Native LZSS decoder for Trainz CDP data.",
    -1,
    methods
};
}  // namespace

PyMODINIT_FUNC PyInit__lzss_native(void) {
    return PyModule_Create(&module);
}
