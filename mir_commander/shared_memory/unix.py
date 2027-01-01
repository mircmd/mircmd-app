"""Segments on macOS and Linux: file descriptors.

memfd on Linux, an immediately unlinked POSIX shm object on macOS. Besides the writable descriptor a segment
may have a read-only one, the one extension processes get for arenas. On Linux that descriptor can be opened
again for writing through /proc, so seals keep the promise there.
"""

import ctypes
import logging
import mmap
import os
import secrets
import sys

from mir_commander.shared_memory.base import BaseSegment

assert sys.platform != "win32"

if sys.platform == "linux":
    import fcntl

logger = logging.getLogger(__name__)

DESCRIPTORS = 10240  # the soft limit of open descriptors the host asks for

# Linux: <linux/memfd.h> and <linux/fcntl.h>. Not taken from `os` and `fcntl`: the AppImage runs in the Python
# of cx_Freeze, which is built for glibc 2.17 and has neither these constants nor os.memfd_create.
MFD_CLOEXEC = 0x1
MFD_ALLOW_SEALING = 0x2
F_ADD_SEALS = 1033
F_SEAL_SEAL = 0x1
F_SEAL_SHRINK = 0x2
F_SEAL_GROW = 0x4
F_SEAL_FUTURE_WRITE = 0x10


def raise_descriptor_limit() -> int:
    """Raises the soft limit of open descriptors to DESCRIPTORS if the system allows; returns the limit.

    An arena takes two descriptors in the host, and an application started from the Finder on macOS may open
    only 256. Extension processes inherit the limit, and they hold descriptors of segments too."""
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


def _memfd_create(name: str) -> int:
    """An empty shared memory object of Linux which can be sealed."""
    fd = ctypes.CDLL(None, use_errno=True).memfd_create(name.encode(), MFD_CLOEXEC | MFD_ALLOW_SEALING)
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


def _anonymous_fds(size: int, readonly: bool) -> tuple[int, int | None]:
    """A new shared memory object of `size` bytes: its writable descriptor and, if asked, a read-only one."""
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


class Segment(BaseSegment):
    """One shared memory object and the host's writable mapping of it. RAM is taken only by pages written to."""

    def __init__(self, size: int, readonly: bool = False):
        """readonly: processes can get the segment read-only too."""
        super().__init__(size)
        self.fd: int | None
        self.fd, self.ro_fd = _anonymous_fds(size, readonly)
        self._map = mmap.mmap(self.fd, size)
        anchor = ctypes.c_char.from_buffer(self._map)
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
        return memoryview(self._map)[offset : offset + size]

    @property
    def closed(self) -> bool:
        """Closed, and no view holds the mapping."""
        return self.fd is None and self._map.closed

    def close(self):
        try:
            self._map.close()
        except BufferError:
            pass  # still exported somewhere: the mapping goes with its last view
        for fd in (self.fd, self.ro_fd):
            if fd is not None:
                os.close(fd)
        self.fd = self.ro_fd = None
