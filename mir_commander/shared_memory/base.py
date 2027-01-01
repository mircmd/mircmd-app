"""What the segments of all systems have in common."""

import itertools
from typing import ClassVar


class BaseSegment:
    _ids: ClassVar[itertools.count] = itertools.count(1)

    def __init__(self, size: int):
        self.id = next(self._ids)  # the "seg" of the extension protocol
        self.size = size

    def __repr__(self) -> str:
        return f"Segment(id={self.id}, {self.size} bytes)"
