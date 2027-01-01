"""Extension processes on macOS and Linux: a socket pair, descriptors of segments go through it."""

import array
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from mir_commander.shared_memory import Segment

assert sys.platform != "win32"

_MAX_FDS = 16  # ancillary space of one recvmsg


class ChannelEnd:
    """The host's end of the socket pair."""

    def __init__(self, sock: socket.socket):
        self._sock = sock

    def share(self, segment: Segment, writable: bool) -> tuple[dict[str, Any], int | None]:
        """What gives the process a segment: fields of the `segment` message and a descriptor to write with it.
        The descriptor is a copy, which the caller closes: the segment may be closed before the message is sent."""
        fd = segment.fd if writable else segment.ro_fd
        if fd is None:
            raise OSError(f"{segment} is closed or has no read-only descriptor")
        return {}, os.dup(fd)

    def read(self) -> bytes:
        """The next bytes of the process; b"" at the end of the stream."""
        data, ancillary, _, _ = self._sock.recvmsg(1 << 16, socket.CMSG_SPACE(_MAX_FDS * 4))
        _close_received_fds(ancillary)  # processes have no descriptors to give the host
        return data

    def write(self, data: bytes, fd: int | None):
        """Writes one frame, with its descriptor in one sendmsg."""
        if fd is not None:
            fds = array.array("i", [fd])
            sent = self._sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)])
            data = data[sent:]
        self._sock.sendall(data)

    def finish(self):
        """The end of writing: the process sees the end of the stream."""
        try:
            self._sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def close(self):
        """The end of reading, after finish()."""
        self._sock.close()


def _close_received_fds(ancillary: list[tuple[int, int, bytes]]):
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds = array.array("i")
            fds.frombytes(data[: len(data) - len(data) % fds.itemsize])
            for fd in fds:
                os.close(fd)


def start(executable: Path, directory: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, ChannelEnd]:
    """Starts the process with its end of a new channel; OSError if it cannot be started."""
    host_end, child_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        popen = subprocess.Popen(
            [str(executable)],
            cwd=directory,
            env={**environment, "MIRCMD_IPC_FD": str(child_end.fileno())},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(child_end.fileno(),),
        )
    except OSError:
        host_end.close()
        raise
    finally:
        child_end.close()
    return popen, ChannelEnd(host_end)


def was_killed(code: int, by_host: bool) -> bool:
    """Whether the process was stopped from outside; by_host: the host did stop it, the signal tells as much here."""
    return code in (-signal.SIGKILL, -signal.SIGTERM)


def exit_text(code: int, by_host: bool) -> str:
    """How a process with this exit code ended, for the user; by_host: as in was_killed()."""
    if code >= 0:
        return f"exit code {code}"
    try:
        return f"killed by signal {signal.Signals(-code).name}"
    except ValueError:
        return f"killed by signal {-code}"
