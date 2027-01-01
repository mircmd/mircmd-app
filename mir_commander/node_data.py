"""Contents of project nodes in shared memory.

A node's data exists once in RAM. The host keeps a writable mapping; extension processes get the same
physical pages mapped read-only (see docs/extensions/README.md), and Python code reads them through
read-only memoryviews / numpy views. Nothing is copied when a node is shown in several windows.

Nodes live in arenas: shared memory segments, each with one host mapping, from which nodes get slices
(an offset and a length). A project may have thousands of small nodes (the frames of a trajectory): one
segment per node would cost descriptors and a mapping each and round every node up to a memory page. A
node larger than LARGE_NODE gets an arena of its own, returned to the system when the node is freed.

The segments themselves, and how a process gets them on every system, are in shared_memory.

Small nodes share memory pages, so a process that maps an arena also sees, read-only, the neighbours.
"""

import bisect
import mmap
import threading
from collections import deque
from collections.abc import Buffer, Iterable

from mir_commander.shared_memory import Segment

ARENA_SIZE = 64 << 20
LARGE_NODE = ARENA_SIZE // 4
ALIGNMENT = 16  # node starts: enough for the f64 arrays of the layouts


def align(n: int, a: int = ALIGNMENT) -> int:
    return (n + a - 1) // a * a


def slice_size(size: int) -> int:
    """What a node of `size` bytes takes in an arena."""
    return align(max(size, 1))


class Arena:
    """A segment and the free space in it. Only the host writes to it, extension processes read."""

    def __init__(self, segment: Segment, dedicated: bool, used: Iterable[tuple[int, int]] = ()):
        """used: (offset, size) of the nodes already in the segment, e.g. written there by an importer."""
        segment.forbid_writing()
        self.segment = segment
        self.dedicated = dedicated  # holds one large node; closed when it is freed
        self._free: list[tuple[int, int]] = []  # (offset, length), sorted, coalesced
        start = 0
        for offset, size in sorted(used):
            if offset > start:
                self._free.append((start, offset - start))
            start = offset + self._span(offset, size)
        if start < segment.size:
            self._free.append((start, segment.size - start))

    @classmethod
    def create(cls, size: int, dedicated: bool) -> "Arena":
        return cls(Segment(size, readonly=True), dedicated)

    @property
    def size(self) -> int:
        return self.segment.size

    def _span(self, offset: int, size: int) -> int:
        """What the node at offset takes: its slice, but not past the end of the segment. A buffer written by an
        importer may end inside its last slice: its size need not be a multiple of ALIGNMENT."""
        return min(slice_size(size), self.size - offset)

    def allocate(self, size: int) -> int | None:
        """First fit; returns the offset of the block or None."""
        size = slice_size(size)
        for i, (offset, length) in enumerate(self._free):
            if length >= size:
                if length == size:
                    del self._free[i]
                else:
                    self._free[i] = (offset + size, length - size)
                return offset
        return None

    def release(self, offset: int, size: int):
        size = self._span(offset, size)
        i = bisect.bisect(self._free, (offset, size))
        self._free.insert(i, (offset, size))
        # merge with the neighbours
        if i + 1 < len(self._free) and offset + size == self._free[i + 1][0]:
            self._free[i] = (offset, size + self._free[i + 1][1])
            del self._free[i + 1]
        if i > 0 and self._free[i - 1][0] + self._free[i - 1][1] == offset:
            self._free[i - 1] = (self._free[i - 1][0], self._free[i - 1][1] + self._free[i][1])
            del self._free[i]

    @property
    def free_bytes(self) -> int:
        return sum(length for _, length in self._free)

    @property
    def empty(self) -> bool:
        return self._free == [(0, self.size)]

    def close(self):
        self.segment.close()


class _Arenas:
    """All arenas of the process. Nodes are created and freed on any thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._arenas: list[Arena] = []
        self._released: deque[tuple[Arena, int, int]] = deque()  # slices waiting for the lock
        # Called with the id of a segment that was closed: extension processes that have it drop it.
        self.closed_callbacks: list = []

    def allocate(self, size: int) -> tuple[Arena, int]:
        with self._lock:
            self._free_released()
            if size > LARGE_NODE:
                arena = Arena.create(align(size, mmap.PAGESIZE), dedicated=True)
                self._arenas.append(arena)
                offset = arena.allocate(size)
                assert offset == 0
                return arena, offset
            for arena in self._arenas:
                if not arena.dedicated and (offset := arena.allocate(size)) is not None:
                    return arena, offset
            arena = Arena.create(ARENA_SIZE, dedicated=False)
            self._arenas.append(arena)
            offset = arena.allocate(size)
            assert offset is not None
            return arena, offset

    def adopt(self, arena: Arena):
        """Takes an arena made of a segment that already holds nodes (see Arena's `used`)."""
        with self._lock:
            self._arenas.append(arena)

    def release(self, arena: Arena, offset: int, size: int):
        # Called from NodeData.__del__, which the garbage collector may run anywhere, including inside
        # allocate() on this very thread with the lock held. So the slice is queued and freed when the
        # lock can be taken: now, or by the next allocate() or release().
        self._released.append((arena, offset, size))
        if self._lock.acquire(blocking=False):
            try:
                self._free_released()
            finally:
                self._lock.release()

    def _free_released(self):
        while self._released:  # a collection during this loop only queues more
            arena, offset, size = self._released.popleft()
            arena.release(offset, size)
            shared = [a for a in self._arenas if not a.dedicated]
            # a dedicated arena goes back to the system; of the shared ones, one empty arena is kept
            if arena.empty and (arena.dedicated or len(shared) > 1):
                self._arenas.remove(arena)
                segment_id = arena.segment.id
                arena.close()
                for callback in self.closed_callbacks:
                    callback(segment_id)

    def stats(self) -> list[tuple[int, int, bool]]:
        """(size, free bytes, dedicated) of every arena."""
        with self._lock:
            self._free_released()
            return [(a.size, a.free_bytes, a.dedicated) for a in self._arenas]


ARENAS = _Arenas()


class NodeData:
    """The bytes of one node: a slice of an arena. Immutable size; another size means a new NodeData.

    The slice is freed when the last reference goes, and views count as references: memoryviews from
    view() and numpy arrays built on them keep the NodeData alive, so a freed slice is never read
    through an old view after it was given to another node."""

    def __init__(self, size: int):
        self.size = size
        self._arena: Arena | None = None
        self.offset = 0  # in the arena's segment
        if size:
            self._arena, self.offset = ARENAS.allocate(size)

    @classmethod
    def from_bytes(cls, data: Buffer) -> "NodeData":
        view = memoryview(data).cast("B")
        node_data = cls(len(view))
        node_data.write(0, view)
        return node_data

    @classmethod
    def in_arena(cls, arena: Arena, offset: int, size: int) -> "NodeData":
        """Bytes already in an adopted arena (written there by an importer): nothing is copied."""
        node_data = cls(0)
        node_data.size = size
        if size:
            node_data._arena, node_data.offset = arena, offset
        return node_data

    @property
    def segment(self) -> Segment | None:
        """The arena's segment (None: empty data)."""
        return self._arena.segment if self._arena is not None else None

    def __buffer__(self, flags: int) -> memoryview:
        if self._arena is None:
            return memoryview(b"")
        return self._arena.segment.view(self.offset, self.size).toreadonly()

    def view(self) -> memoryview:
        """The bytes, read-only, without a copy. Changes made in place are visible through it."""
        return memoryview(self)

    def check_write(self, offset: int, length: int):
        """ValueError if `length` bytes at `offset` are not inside the data."""
        if not isinstance(offset, int) or offset < 0 or offset + length > self.size:
            raise ValueError(f"write of {length} bytes at {offset} is outside {self.size} bytes")

    def write(self, offset: int, data: Buffer):
        view = memoryview(data).cast("B")
        self.check_write(offset, len(view))
        if self._arena is not None:
            self._arena.segment.view(self.offset + offset, len(view))[:] = view

    @property
    def address(self) -> int:
        """Address of the bytes in the host's writable mapping (0 for empty data)."""
        return self._arena.segment.address + self.offset if self._arena is not None else 0

    def __del__(self):
        if self._arena is not None:
            ARENAS.release(self._arena, self.offset, self.size)
            self._arena = None

    def __len__(self) -> int:
        return self.size

    def __repr__(self) -> str:
        segment = self.segment
        return f"NodeData({self.size} bytes at {self.offset} of {segment.id if segment else None})"
