"""Bytes of the chemistry node layouts for the tests (mircmd-chemistry-extensions/chemistry-data, README)."""

import struct

HEADER = struct.Struct("<4sHHII")  # magic, version, reserved, two fields of the type


def atomic_coordinates(numbers: list[int], x: list[float], y: list[float], z: list[float]) -> bytes:
    """MCAC: the header (n, 0), n atomic numbers i32, then x, y, z as f64 arrays aligned to 8 bytes."""
    n = len(numbers)
    data = HEADER.pack(b"MCAC", 1, 0, n, 0) + struct.pack(f"<{n}i", *numbers)
    data += bytes(-len(data) % 8)
    return data + struct.pack(f"<{3 * n}d", *x, *y, *z)
