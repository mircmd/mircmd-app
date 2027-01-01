"""Segments on Windows: unnamed file mapping objects.

A process gets a segment as a handle that the host duplicates into it, for arenas with the right to read
only. A handle can be duplicated again with more rights if the access list of the object allows them, so the
list of a segment allows nothing, its owner included: the rights of a handle are the ones the host gave it.

Unlike on macOS and Linux, a segment counts against the memory limit of the system (RAM and the page files)
with its whole size from the start; RAM is taken only by pages written to, as there.
"""

import ctypes
import sys
import weakref
from ctypes import wintypes

from mir_commander.shared_memory.base import BaseSegment

assert sys.platform == "win32"

PAGE_READWRITE = 0x04
FILE_MAP_WRITE = 0x02
FILE_MAP_READ = 0x04
SDDL_REVISION_1 = 1
# An access list with one entry: the owner (OW) may read the list (RC). Without an entry for the owner the system
# would let it change the list.
ACCESS_LIST = "D:(A;;RC;;;OW)"


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileMappingW.restype = wintypes.HANDLE
_kernel32.CreateFileMappingW.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(SECURITY_ATTRIBUTES),
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
]
_kernel32.MapViewOfFile.restype = ctypes.c_void_p
_kernel32.MapViewOfFile.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
_kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.DuplicateHandle.argtypes = [
    wintypes.HANDLE,
    wintypes.HANDLE,
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
]
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.ULONG),
]


def raise_descriptor_limit() -> int:
    """Nothing to raise: a process may have millions of handles. 0: there is no limit like on macOS and Linux."""
    return 0


def _last_error() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


def _security_attributes() -> SECURITY_ATTRIBUTES:
    """The attributes of every segment: ACCESS_LIST, not inherited by processes."""
    descriptor = wintypes.LPVOID()  # lives as long as the application
    if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        ACCESS_LIST, SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise _last_error()
    return SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False)


_ATTRIBUTES = _security_attributes()


class Segment(BaseSegment):
    """One shared memory object and the host's writable mapping of it."""

    def __init__(self, size: int, readonly: bool = False):
        """readonly: for the interface of the other systems; here any segment can be given read-only."""
        super().__init__(size)
        self._handle: int | None = _kernel32.CreateFileMappingW(
            wintypes.HANDLE(-1),  # INVALID_HANDLE_VALUE: memory, not a file
            ctypes.byref(_ATTRIBUTES),
            PAGE_READWRITE,
            size >> 32,
            size & 0xFFFFFFFF,
            None,
        )
        if not self._handle:
            raise _last_error()
        address = _kernel32.MapViewOfFile(self._handle, FILE_MAP_READ | FILE_MAP_WRITE, 0, 0, size)
        if not address:
            error = _last_error()
            _kernel32.CloseHandle(self._handle)
            raise error
        self.address: int = address
        self._memory: ctypes.Array | None = (ctypes.c_ubyte * size).from_address(address)
        # Every view refers to the array, so the mapping goes with the last of them. Not at the exit of the
        # interpreter, when views may still be used: the system unmaps it then.
        self._unmap = weakref.finalize(self._memory, _kernel32.UnmapViewOfFile, address)
        self._unmap.atexit = False  # type: ignore[misc]

    def forbid_writing(self):
        """Nothing to do: a process that has exited has no handles, and nobody else can get one for writing."""

    def view(self, offset: int, size: int) -> memoryview:
        if self._memory is None:
            raise ValueError("the segment is closed")
        return memoryview(self._memory).cast("B")[offset : offset + size]

    def duplicate(self, process: int, writable: bool) -> int:
        """A handle of the segment in the process with this handle, which owns it from now on."""
        duplicate = wintypes.HANDLE()
        access = FILE_MAP_READ | FILE_MAP_WRITE if writable else FILE_MAP_READ
        if not _kernel32.DuplicateHandle(
            _kernel32.GetCurrentProcess(), self._handle, process, ctypes.byref(duplicate), access, False, 0
        ):
            raise _last_error()
        assert duplicate.value is not None
        return duplicate.value

    @property
    def closed(self) -> bool:
        """Closed, and no view holds the mapping."""
        return self._handle is None and not self._unmap.alive

    def close(self):
        self._memory = None
        if self._handle is not None:
            _kernel32.CloseHandle(self._handle)
            self._handle = None
