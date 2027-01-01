"""Original synthetic fixtures for format and library acceptance."""

import struct


def blank_font() -> bytes:
    """Build a minimal SFNT with an empty glyph and deterministic family/style names."""
    head = struct.pack(">IIIIHHQQhhhhHHhhh", 0x10000, 0x10000, 0, 0x5F0F3CF5, 0, 1000,
                       0, 0, 0, 0, 0, 0, 0, 8, 2, 0, 0)
    hhea = bytearray(36)
    struct.pack_into(">IhhH", hhea, 0, 0x10000, 800, -200, 0)
    struct.pack_into(">H", hhea, 34, 1)
    names = [(1, "Depot Fixture"), (2, "Regular")]
    name_records = bytearray()
    name_text = bytearray()
    for name_id, label in names:
        text = label.encode("utf-16-be")
        name_records.extend(struct.pack(">6H", 3, 1, 0x409, name_id, len(text), len(name_text)))
        name_text.extend(text)
    name = struct.pack(">3H", 0, len(names), 6 + len(name_records)) + name_records + name_text
    cmap = struct.pack(">HHHHI7H", 0, 1, 3, 1, 12, 4, 24, 0, 2, 2, 0, 0)
    cmap += struct.pack(">HHHhH", 65535, 0, 65535, 1, 0)
    tables = {
        b"head": head, b"hhea": hhea, b"maxp": struct.pack(">IH", 0x10000, 1) + bytes(26),
        b"hmtx": struct.pack(">Hh", 500, 0), b"loca": struct.pack(">HH", 0, 5),
        b"glyf": bytes(10), b"cmap": cmap, b"name": name, b"post": struct.pack(">I", 0x30000) + bytes(28),
    }
    size = len(tables)
    records = bytearray()
    contents = bytearray()
    for tag, data in sorted(tables.items()):
        records.extend(struct.pack(">4sIII", tag, 0, 12 + 16 * size + len(contents), len(data)))
        contents.extend(data)
        contents.extend(bytes(-len(data) % 4))
    return struct.pack(">I4H", 0x10000, size, 128, 3, size * 16 - 128) + records + contents
