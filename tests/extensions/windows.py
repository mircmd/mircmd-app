"""The channel and the segments of an extension on Windows."""

import ctypes
import msvcrt
import os
import sys
from ctypes import wintypes
from typing import Any

assert sys.platform == "win32"

WRITE, READ = 0x02, 0x04  # FILE_MAP_WRITE, FILE_MAP_READ
WRITE_DAC = 0x40000

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.MapViewOfFile.restype = ctypes.c_void_p
kernel32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.DuplicateHandle.argtypes = [
    *(wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE)),
    *(wintypes.DWORD, wintypes.BOOL, wintypes.DWORD),
]


class Link:
    """The pipes of MIRCMD_IPC_IN and MIRCMD_IPC_OUT; handles of segments are fields of their messages."""

    def __init__(self):
        self.reading = msvcrt.open_osfhandle(int(os.environ["MIRCMD_IPC_IN"]), os.O_RDONLY)
        self.writing = msvcrt.open_osfhandle(int(os.environ["MIRCMD_IPC_OUT"]), 0)

    def write(self, data: bytes):
        while data:
            data = data[os.write(self.writing, data) :]

    def read(self) -> bytes:
        return os.read(self.reading, 1 << 16)

    def take(self, segment: dict[str, Any]) -> int:
        """What the segment of the message is mapped from."""
        return segment["handle"]


class Memory:
    def __init__(self, handle: int, size: int):
        self.handle, self.size = handle, size

    def map(self, writable: bool) -> memoryview:
        address = kernel32.MapViewOfFile(self.handle, READ | (WRITE if writable else 0), 0, 0, self.size)
        if not address:
            raise ctypes.WinError(ctypes.get_last_error())
        return memoryview((ctypes.c_ubyte * self.size).from_address(address)).cast("B")

    def can_write(self) -> bool:
        """Also through another handle, with more rights than the host gave."""
        return any(self._allowed(access) for access in (READ | WRITE, WRITE_DAC)) or self._maps_for_writing()

    def _maps_for_writing(self) -> bool:
        return bool(kernel32.MapViewOfFile(self.handle, READ | WRITE, 0, 0, self.size))

    def _allowed(self, access: int) -> bool:
        process, copy = kernel32.GetCurrentProcess(), wintypes.HANDLE()
        return bool(kernel32.DuplicateHandle(process, self.handle, process, ctypes.byref(copy), access, False, 0))

    def close(self):
        kernel32.CloseHandle(self.handle)
