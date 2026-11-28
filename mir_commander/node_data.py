"""Contents of project nodes in shared memory.

A node's data exists once in RAM. The host keeps a writable mapping; WASM extensions get the same
physical pages mapped read-only into their linear memory (see extensions/wasm/runtime.py), and
Python code reads them through read-only memoryviews / numpy views. Nothing is copied when a node
is shown in several windows.

Nodes live in arenas: shared memory segments of ARENA_SIZE bytes, each with one file descriptor and
one host mapping, from which nodes get slices (an offset and a length). A project may have thousands
of small nodes (the frames of a trajectory): one segment per node would cost a descriptor and a
mapping each and round every node up to a memory page. A node larger than LARGE_NODE gets an arena
of its own, returned to the system when the node is freed.

A segment is an anonymous shared memory object with a file descriptor: memfd on Linux, an
immediately unlinked POSIX shm object on macOS, so nothing is left behind if the process dies.
Windows has no such descriptor for MAP_FIXED; there the arenas are anonymous mappings and
extensions get a copy (`fd` is None).

Small nodes share memory pages, so an extension that maps a node also sees, read-only, the bytes of
neighbours in its first and last page.
"""

import bisect
import ctypes
import itertools
import mmap
import os
import sys
import threading
from collections import deque
from collections.abc import Buffer

ARENA_SIZE = 64 << 20
LARGE_NODE = ARENA_SIZE // 4
ALIGNMENT = 16  # node starts: enough for the f64 arrays of the layouts

_names = itertools.count()


def _align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def _anonymous_fd(size: int) -> int | None:
    if sys.platform == "win32":
        return None
    if hasattr(os, "memfd_create"):
        fd = os.memfd_create("mircmd-nodes", getattr(os, "MFD_CLOEXEC", 1))
    else:
        import _posixshmem

        name = f"/mircmd-{os.getpid()}-{next(_names)}"  # macOS: at most 31 characters
        fd = _posixshmem.shm_open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        _posixshmem.shm_unlink(name)  # the descriptor keeps the memory alive
    try:
        os.ftruncate(fd, size)
    except OSError:
        os.close(fd)
        raise
    return fd


class Arena:
    """One shared memory segment and the free space in it. RAM is taken only by pages written to."""

    def __init__(self, size: int, dedicated: bool):
        self.size = size
        self.dedicated = dedicated  # holds one large node; closed when it is freed
        self.fd = _anonymous_fd(size)
        self.map = mmap.mmap(-1 if self.fd is None else self.fd, size)
        anchor = ctypes.c_char.from_buffer(self.map)
        self.address = ctypes.addressof(anchor)  # stays valid while the mapping is open
        del anchor
        self._free: list[tuple[int, int]] = [(0, size)]  # (offset, length), sorted, coalesced

    def allocate(self, size: int) -> int | None:
        """First fit; returns the offset of the block or None."""
        size = _align(max(size, 1), ALIGNMENT)
        for i, (offset, length) in enumerate(self._free):
            if length >= size:
                if length == size:
                    del self._free[i]
                else:
                    self._free[i] = (offset + size, length - size)
                return offset
        return None

    def release(self, offset: int, size: int):
        size = _align(max(size, 1), ALIGNMENT)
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
    def empty(self) -> bool:
        return self._free == [(0, self.size)]

    def close(self):
        try:
            self.map.close()
        except BufferError:
            pass  # still exported somewhere: the mapping goes with its last view
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class _Arenas:
    """All arenas of the process. Nodes are created and freed on any thread (WASM workers too)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._arenas: list[Arena] = []
        self._released: deque[tuple[Arena, int, int]] = deque()  # slices waiting for the lock

    def allocate(self, size: int) -> tuple[Arena, int]:
        with self._lock:
            self._free_released()
            if size > LARGE_NODE:
                arena = Arena(_align(size, mmap.PAGESIZE), dedicated=True)
                self._arenas.append(arena)
                offset = arena.allocate(size)
                assert offset == 0
                return arena, offset
            for arena in self._arenas:
                if not arena.dedicated and (offset := arena.allocate(size)) is not None:
                    return arena, offset
            arena = Arena(ARENA_SIZE, dedicated=False)
            self._arenas.append(arena)
            offset = arena.allocate(size)
            assert offset is not None
            return arena, offset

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
                arena.close()

    def stats(self) -> list[tuple[int, int, bool]]:
        """(size, free bytes, dedicated) of every arena."""
        with self._lock:
            self._free_released()
            return [(a.size, sum(length for _, length in a._free), a.dedicated) for a in self._arenas]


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
        if node_data._arena is not None:
            node_data._arena.map[node_data.offset : node_data.offset + node_data.size] = view
        return node_data

    @property
    def fd(self) -> int | None:
        """Descriptor of the arena's segment (None: empty data, or no descriptors on this platform)."""
        return self._arena.fd if self._arena is not None else None

    def __buffer__(self, flags: int) -> memoryview:
        if self._arena is None:
            return memoryview(b"")
        return memoryview(self._arena.map)[self.offset : self.offset + self.size].toreadonly()

    def view(self) -> memoryview:
        """The bytes, read-only, without a copy. Changes made in place are visible through it."""
        return memoryview(self)

    def write(self, offset: int, data: Buffer):
        view = memoryview(data).cast("B")
        if offset < 0 or offset + len(view) > self.size:
            raise ValueError(f"write of {len(view)} bytes at {offset} is outside {self.size} bytes")
        if self._arena is not None:
            start = self.offset + offset
            self._arena.map[start : start + len(view)] = view

    def copy_to(self, address: int):
        """Copies the bytes to a raw address (an extension's memory where mapping is not possible)."""
        if self.size:
            ctypes.memmove(address, self.address, self.size)

    @property
    def address(self) -> int:
        """Address of the bytes in the host's writable mapping (0 for empty data)."""
        return self._arena.address + self.offset if self._arena is not None else 0

    def __del__(self):
        if self._arena is not None:
            ARENAS.release(self._arena, self.offset, self.size)
            self._arena = None

    def __len__(self) -> int:
        return self.size

    def __repr__(self) -> str:
        return f"NodeData({self.size} bytes at {self.offset}, fd={self.fd})"
