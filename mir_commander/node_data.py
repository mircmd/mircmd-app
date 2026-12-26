"""Contents of project nodes in shared memory.

A node's data exists once in RAM. The host keeps a writable mapping; extension processes get the same
physical pages mapped read-only (see docs/extensions/README.md), and Python code reads them through
read-only memoryviews / numpy views. Nothing is copied when a node is shown in several windows.

Nodes live in arenas: shared memory segments, each with one host mapping, from which nodes get slices
(an offset and a length). A project may have thousands of small nodes (the frames of a trajectory): one
segment per node would cost descriptors and a mapping each and round every node up to a memory page. A
node larger than LARGE_NODE gets an arena of its own, returned to the system when the node is freed.

A segment is an anonymous shared memory object with file descriptors: memfd on Linux, an immediately
unlinked POSIX shm object on macOS, so nothing is left behind if the process dies. Besides the writable
descriptor a segment may have a read-only one, the one extension processes get for arenas: a write
through their mapping is a crash of the extension, not a change of the data. On Linux that descriptor can
be opened again for writing through /proc, so seals keep the promise there. Windows has no such
descriptors here; there the segments are anonymous mappings, and extension processes are not supported.

Small nodes share memory pages, so a process that maps an arena also sees, read-only, the neighbours.
"""

import bisect
import ctypes
import itertools
import logging
import mmap
import os
import secrets
import sys
import threading
from collections import deque
from collections.abc import Buffer, Iterable

if sys.platform == "linux":
    import fcntl

logger = logging.getLogger(__name__)

ARENA_SIZE = 64 << 20
DESCRIPTORS = 10240  # the soft limit of open descriptors the host asks for
LARGE_NODE = ARENA_SIZE // 4
ALIGNMENT = 16  # node starts: enough for the f64 arrays of the layouts

# Linux: <linux/memfd.h> and <linux/fcntl.h>. Not taken from `os` and `fcntl`: the AppImage runs in the Python
# of cx_Freeze, which is built for glibc 2.17 and has neither these constants nor os.memfd_create.
MFD_CLOEXEC = 0x1
MFD_ALLOW_SEALING = 0x2
F_ADD_SEALS = 1033
F_SEAL_SEAL = 0x1
F_SEAL_SHRINK = 0x2
F_SEAL_GROW = 0x4
F_SEAL_FUTURE_WRITE = 0x10

_segment_ids = itertools.count(1)


def raise_descriptor_limit() -> int:
    """Raises the soft limit of open descriptors to DESCRIPTORS if the system allows; returns the limit.

    An arena takes two descriptors in the host, and an application started from the Finder on macOS may open
    only 256. Extension processes inherit the limit, and they hold descriptors of segments too."""
    if sys.platform == "win32":
        return 0
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = DESCRIPTORS if hard == resource.RLIM_INFINITY else min(DESCRIPTORS, hard)
    if soft == resource.RLIM_INFINITY or soft >= wanted:
        return soft
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    except (ValueError, OSError):  # the system refuses: keep what there is
        return soft
    return wanted


def align(n: int, a: int = ALIGNMENT) -> int:
    return (n + a - 1) // a * a


def slice_size(size: int) -> int:
    """What a node of `size` bytes takes in an arena."""
    return align(max(size, 1))


def _memfd_create(name: str) -> int:
    """An empty shared memory object of Linux which can be sealed."""
    fd = ctypes.CDLL(None, use_errno=True).memfd_create(name.encode(), MFD_CLOEXEC | MFD_ALLOW_SEALING)
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def _anonymous_fds(size: int, readonly: bool) -> tuple[int | None, int | None]:
    """A new shared memory object of `size` bytes: its writable descriptor and, if asked, a read-only one."""
    if sys.platform == "win32":
        return None, None
    if sys.platform == "linux":
        fd = _memfd_create("mircmd-nodes")
        ro_fd = os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_CLOEXEC) if readonly else None
    else:
        import _posixshmem

        # A name nobody can guess, since another process could open it before the unlink; macOS: at most 31 characters.
        name = f"/mircmd-{secrets.token_hex(8)}"
        fd = _posixshmem.shm_open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        try:
            ro_fd = _posixshmem.shm_open(name, os.O_RDONLY, 0) if readonly else None
        finally:
            _posixshmem.shm_unlink(name)  # the descriptors keep the memory alive
    try:
        os.ftruncate(fd, size)  # macOS: only once, the size of a segment is fixed
        if sys.platform == "linux":  # the same: a process that shrank a segment would crash the host with SIGBUS
            fcntl.fcntl(fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_GROW)
    except OSError:
        os.close(fd)
        if ro_fd is not None:
            os.close(ro_fd)
        raise
    return fd, ro_fd


class Segment:
    """One shared memory object and the host's writable mapping of it. RAM is taken only by pages written to."""

    def __init__(self, size: int, readonly_fd: bool = False):
        self.id = next(_segment_ids)  # the "seg" of the extension protocol
        self.size = size
        self.fd, self.ro_fd = _anonymous_fds(size, readonly_fd)
        self.map = mmap.mmap(-1 if self.fd is None else self.fd, size)
        anchor = ctypes.c_char.from_buffer(self.map)
        self.address = ctypes.addressof(anchor)  # stays valid while the mapping is open
        del anchor

    def forbid_writing(self):
        """From now on nobody can map the segment for writing; the mappings there are, the host's one, still write.

        Only Linux needs it: on macOS a read-only descriptor cannot be opened again for writing."""
        if sys.platform == "linux" and self.fd is not None:
            try:
                fcntl.fcntl(self.fd, F_ADD_SEALS, F_SEAL_FUTURE_WRITE | F_SEAL_SEAL)
            except OSError as e:  # Linux older than 5.1
                logger.warning("Extensions can write to the shared memory of nodes, it cannot be sealed: %s", e)

    def view(self, offset: int, size: int) -> memoryview:
        return memoryview(self.map)[offset : offset + size]

    def close(self):
        try:
            self.map.close()
        except BufferError:
            pass  # still exported somewhere: the mapping goes with its last view
        for fd in (self.fd, self.ro_fd):
            if fd is not None:
                os.close(fd)
        self.fd = self.ro_fd = None

    def __repr__(self) -> str:
        return f"Segment(id={self.id}, {self.size} bytes)"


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
        return cls(Segment(size, readonly_fd=True), dedicated)

    @property
    def size(self) -> int:
        return self.segment.size

    @property
    def map(self) -> mmap.mmap:
        return self.segment.map

    @property
    def address(self) -> int:
        return self.segment.address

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
        if node_data._arena is not None:
            node_data._arena.map[node_data.offset : node_data.offset + node_data.size] = view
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
        return memoryview(self._arena.map)[self.offset : self.offset + self.size].toreadonly()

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
            start = self.offset + offset
            self._arena.map[start : start + len(view)] = view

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
        segment = self.segment
        return f"NodeData({self.size} bytes at {self.offset} of {segment.id if segment else None})"
