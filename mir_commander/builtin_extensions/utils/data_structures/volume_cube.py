from collections.abc import Buffer
from dataclasses import dataclass, field

import numpy as np

from mir_commander.builtin_extensions.utils.data_structures.layout import align8, array, read_header, string

MAGIC = b"MCVC"
_STRINGS = 128


def _empty_cube_data() -> np.ndarray:
    return np.empty((0, 0, 0), dtype=np.float64)


@dataclass
class VolumeCube:
    """
    Class of 3D volume function represented as a cube of voxels.

    cube_data is a read-only view of the node's data in shared memory, shape (nx, ny, nz).
    """

    comment1: str = field(default="")
    comment2: str = field(default="")
    box_origin: list[float] = field(default_factory=list)
    steps_number: list[int] = field(default_factory=list)
    steps_size: list[list[float]] = field(default_factory=list)
    cube_data: np.ndarray = field(default_factory=_empty_cube_data)


def bytes_to_volume_cube(data: Buffer) -> VolumeCube:
    if not len(memoryview(data)):
        return VolumeCube()

    what = "volume cube"
    nx, ny = read_header(data, MAGIC, what)
    nz = int(array(data, "<u4", 16, 1, what)[0])
    reals = array(data, "<f8", 24, 12, what)
    len1, len2 = (int(v) for v in array(data, "<u4", 120, 2, what))
    values = align8(_STRINGS + len1 + len2)
    return VolumeCube(
        comment1=string(data, _STRINGS, len1, what),
        comment2=string(data, _STRINGS + len1, len2, what),
        box_origin=reals[0:3].tolist(),
        steps_number=[nx, ny, nz],
        steps_size=reals[3:12].reshape(3, 3).tolist(),
        cube_data=array(data, "<f8", values, nx * ny * nz, what).reshape(nx, ny, nz),
    )
