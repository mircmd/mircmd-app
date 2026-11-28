from collections.abc import Buffer
from dataclasses import dataclass, field

import numpy as np

from mir_commander.builtin_extensions.utils.data_structures.layout import (
    HEADER_SIZE,
    align8,
    array,
    header,
    read_header,
)

MAGIC = b"MCAC"


def _empty(dtype: str) -> np.ndarray:
    return np.empty(0, dtype=dtype)


@dataclass
class AtomicCoordinates:
    """
    Class of atomic positions defined as Cartesian coordinates.

    We need this separately because a molecule may have multiple sets of
    geometries, for example as a result of optimization,
    (multidimensional) scans, IRC scans, etc.
    Thus, the basic properties of atoms, common for all possible geometries,
    are collected in the Molecule instance and only the different sets of
    geometries are in separate instances of AtomicCoordinates.
    Note, in a similar manner we may design a class for Z-matrices, etc.

    The arrays are views of the node's data in shared memory: they show changes made in place
    by other programs and must not be modified.
    """

    atomic_num: np.ndarray = field(default_factory=lambda: _empty("<i4"))
    x: np.ndarray = field(default_factory=lambda: _empty("<f8"))
    y: np.ndarray = field(default_factory=lambda: _empty("<f8"))
    z: np.ndarray = field(default_factory=lambda: _empty("<f8"))


def offsets(n: int) -> tuple[int, int, int, int, int]:
    """Byte offsets of atomic_num, x, y, z and the total size for n atoms."""
    x = align8(HEADER_SIZE + 4 * n)
    return HEADER_SIZE, x, x + 8 * n, x + 16 * n, x + 24 * n


def bytes_to_atomic_coordinates(data: Buffer) -> AtomicCoordinates:
    if not len(memoryview(data)):
        return AtomicCoordinates()

    n, _ = read_header(data, MAGIC, "atomic coordinates")
    atomic_num, x, y, z, _ = offsets(n)
    what = "atomic coordinates"
    return AtomicCoordinates(
        atomic_num=array(data, "<i4", atomic_num, n, what),
        x=array(data, "<f8", x, n, what),
        y=array(data, "<f8", y, n, what),
        z=array(data, "<f8", z, n, what),
    )


def atomic_coordinates_to_bytes(coordinates: AtomicCoordinates) -> bytes:
    n = len(coordinates.atomic_num)
    _, x, _, _, size = offsets(n)
    out = bytearray(size)
    out[:HEADER_SIZE] = header(MAGIC, n, 0)
    out[HEADER_SIZE : HEADER_SIZE + 4 * n] = np.asarray(coordinates.atomic_num, dtype="<i4").tobytes()
    out[x:] = np.concatenate(
        [np.asarray(a, dtype="<f8") for a in (coordinates.x, coordinates.y, coordinates.z)]
    ).tobytes()
    return bytes(out)
