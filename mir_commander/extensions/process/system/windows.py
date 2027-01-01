"""Extension processes on Windows: two anonymous pipes, handles of segments are duplicated into the process."""

import msvcrt
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from mir_commander.shared_memory import Segment

assert sys.platform == "win32"

_KILLED = 1  # the exit code of a process ended by Popen.kill() and Popen.terminate()
_CRASH = 0xC0000000  # exit codes from here on are NTSTATUS errors: the process has crashed
_CRASHES = {
    0xC0000005: "access violation",
    0xC000001D: "illegal instruction",
    0xC0000094: "integer division by zero",
    0xC00000FD: "stack overflow",
    0xC0000135: "a DLL it needs is missing",
    0xC0000142: "a DLL it needs cannot be initialized",
    0xC0000374: "heap corruption",
    0xC0000409: "aborted",
}


class ChannelEnd:
    """The host's ends of the two pipes."""

    def __init__(self, popen: subprocess.Popen, reading: int, writing: int):
        self._popen = popen
        self._reading, self._writing = reading, writing  # file descriptors

    def share(self, segment: Segment, writable: bool) -> tuple[dict[str, Any], int | None]:
        """What gives the process a segment: fields of the `segment` message; there is no descriptor to write.
        The handle is in the process at once, so the segment may be closed before the message is sent."""
        try:
            handle = segment.duplicate(int(self._popen._handle), writable)  # type: ignore[attr-defined]
        except PermissionError:  # the process is ending: nobody will read the message
            return {}, None
        return {"handle": handle}, None

    def read(self) -> bytes:
        """The next bytes of the process; b"" at the end of the stream."""
        return os.read(self._reading, 1 << 16)

    def write(self, data: bytes, fd: int | None):
        """Writes one frame; fd is always None, see share()."""
        view = memoryview(data)
        while view:
            view = view[os.write(self._writing, view) :]

    def finish(self):
        """The end of writing: the process sees the end of the stream."""
        os.close(self._writing)

    def close(self):
        """The end of reading, after finish()."""
        os.close(self._reading)


def start(executable: Path, directory: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, ChannelEnd]:
    """Starts the process with its ends of a new channel; OSError if it cannot be started."""
    child_reading, writing = os.pipe()
    reading, child_writing = os.pipe()
    try:
        handles = []
        for fd in (child_reading, child_writing):
            os.set_inheritable(fd, True)
            handles.append(msvcrt.get_osfhandle(fd))
        popen = subprocess.Popen(
            [str(executable)],
            cwd=directory,
            env={**environment, "MIRCMD_IPC_IN": str(handles[0]), "MIRCMD_IPC_OUT": str(handles[1])},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles}),  # nothing else is inherited
            creationflags=subprocess.CREATE_NO_WINDOW,  # no console window for a console program
        )
    except OSError:
        os.close(reading)
        os.close(writing)
        raise
    finally:
        os.close(child_reading)
        os.close(child_writing)
    return popen, ChannelEnd(popen, reading, writing)


def was_killed(code: int, by_host: bool) -> bool:
    """Whether the process was stopped from outside; by_host: the host did stop it. There are no signals: the exit
    code alone does not tell a stopped process from one that failed by itself."""
    return by_host and code == _KILLED


def exit_text(code: int, by_host: bool) -> str:
    """How a process with this exit code ended, for the user; by_host: as in was_killed()."""
    if was_killed(code, by_host):
        return "killed"
    if code < _CRASH:
        return f"exit code {code}"
    return f"{_CRASHES.get(code, 'error')} (0x{code:08X})"
