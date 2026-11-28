from collections.abc import Buffer
from dataclasses import dataclass, field

import numpy as np

from mir_commander.builtin_extensions.utils.data_structures.layout import HEADER_SIZE, array, read_header, string

MAGIC = b"MCMO"


@dataclass
class Molecule:
    n_atoms: int = field(default=0)
    atomic_num: np.ndarray = field(default_factory=lambda: np.empty(0, dtype="<i4"))
    charge: int = field(default=0)
    multiplicity: int = field(default=1)
    contribution: float = field(default=0.0)
    name: str = field(default="")


def bytes_to_molecule(data: Buffer) -> Molecule:
    if not len(memoryview(data)):
        return Molecule()

    what = "molecule"
    n, charge = read_header(data, MAGIC, what)
    at = HEADER_SIZE + 4 * n
    (name_len,) = array(data, "<u4", at, 1, what)
    return Molecule(
        n_atoms=n,
        atomic_num=array(data, "<i4", HEADER_SIZE, n, what),
        charge=int(np.int32(np.uint32(charge))),
        name=string(data, at + 4, int(name_len), what),
    )
