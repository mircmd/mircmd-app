"""Binary layouts of the chemistry node types (see mircmd-chemistry-extensions/chemistry-data).

The data of a node lives once in shared memory; the readers return numpy views of it, not copies.
Every layout starts with a 16-byte header: magic (4 bytes), version (u16), reserved (u16) and two
type-specific u32 fields; the arrays that follow are little-endian and aligned to 8 bytes.
"""

import struct
from collections.abc import Buffer

import numpy as np

HEADER_SIZE = 16
VERSION = 1
_HEADER = struct.Struct("<4sHHII")


class LayoutError(ValueError):
    pass


def align8(n: int) -> int:
    return (n + 7) & ~7


def read_header(data: Buffer, magic: bytes, what: str) -> tuple[int, int]:
    """Checks the header and returns its two type-specific fields."""
    if len(memoryview(data)) < HEADER_SIZE:
        raise LayoutError(f"{what}: the data is too short for the header")
    found, version, _, a, b = _HEADER.unpack_from(data)
    if found != magic:
        raise LayoutError(f"{what}: unknown layout {found!r}")
    if version != VERSION:
        raise LayoutError(f"{what}: layout version {version} is not supported")
    return a, b


def header(magic: bytes, a: int, b: int) -> bytes:
    return _HEADER.pack(magic, VERSION, 0, a, b)


def array(data: Buffer, dtype: str, offset: int, count: int, what: str) -> np.ndarray:
    """A view of `count` elements at `offset`: no copy; read-only when the data is."""
    if offset + count * np.dtype(dtype).itemsize > len(memoryview(data)):
        raise LayoutError(f"{what}: the data is shorter than its header says")
    return np.frombuffer(data, dtype=dtype, count=count, offset=offset)


def string(data: Buffer, offset: int, length: int, what: str) -> str:
    raw = memoryview(data)[offset : offset + length]
    if len(raw) != length:
        raise LayoutError(f"{what}: a string is out of range")
    return bytes(raw).decode("utf-8")
