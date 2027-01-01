"""The channel and the segments of an extension on macOS and Linux."""

import array
import mmap
import os
import socket
import sys
from typing import Any

assert sys.platform != "win32"


class Link:
    """The socket of MIRCMD_IPC_FD; descriptors of segments come through it."""

    def __init__(self):
        self.sock = socket.socket(fileno=int(os.environ["MIRCMD_IPC_FD"]))
        self.fds: list[int] = []

    def write(self, data: bytes):
        self.sock.sendall(data)

    def read(self) -> bytes:
        data, ancillary, _, _ = self.sock.recvmsg(1 << 16, socket.CMSG_SPACE(16 * 4))
        for _, _, payload in ancillary:
            fds = array.array("i")
            fds.frombytes(payload[: len(payload) - len(payload) % fds.itemsize])
            self.fds.extend(fds)
        return data

    def take(self, segment: dict[str, Any]) -> int:
        """What the segment of the message is mapped from."""
        return self.fds.pop(0)


class Memory:
    def __init__(self, fd: int, size: int):
        self.fd, self.size = fd, size

    def map(self, writable: bool) -> memoryview:
        prot = mmap.PROT_READ | (mmap.PROT_WRITE if writable else 0)
        return memoryview(mmap.mmap(self.fd, self.size, flags=mmap.MAP_SHARED, prot=prot))

    def can_write(self) -> bool:
        try:
            self.map(writable=True)
        except PermissionError:
            return False
        return True

    def close(self):
        os.close(self.fd)
