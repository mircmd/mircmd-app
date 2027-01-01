"""The channel to an extension process: segments go with their messages."""

import json
import mmap
import os
import sys
from types import SimpleNamespace

import pytest

from mir_commander.extensions.process.channel import Channel, ChannelError, Decoder, encode
from mir_commander.extensions.process.system import ChannelEnd
from mir_commander.shared_memory import Segment

if sys.platform == "win32":
    import msvcrt

    from tests.extensions.windows import Link, Memory
else:
    import socket

    from tests.extensions.unix import Link, Memory


def connected(monkeypatch) -> tuple[ChannelEnd, Link]:
    """The host's end of a channel and the end of a process, which is this process here."""
    if sys.platform == "win32":
        reading, writing = os.pipe()
        host_reading, host_writing = os.pipe()
        monkeypatch.setenv("MIRCMD_IPC_IN", str(msvcrt.get_osfhandle(reading)))
        monkeypatch.setenv("MIRCMD_IPC_OUT", str(msvcrt.get_osfhandle(host_writing)))
        this_process = SimpleNamespace(_handle=-1)  # GetCurrentProcess()
        return ChannelEnd(this_process, host_reading, writing), Link()  # type: ignore[arg-type]
    else:
        host_end, process_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        monkeypatch.setenv("MIRCMD_IPC_FD", str(process_end.detach()))
        return ChannelEnd(host_end), Link()


def test_a_segment_may_be_closed_while_its_message_waits(qapp, monkeypatch):
    """A window may be closed, and its frame segment with it, before the writer has sent the segment."""
    end, link = connected(monkeypatch)
    channel = Channel(end, "test", on_message=lambda _: None, on_closed=lambda _: None)
    segment = Segment(mmap.PAGESIZE)
    segment.view(0, 4)[:] = b"data"
    channel.send_segment(segment, writable=True)
    segment.close()  # the writer has not even started
    channel.start()
    message = json.loads(link.read()[4:])
    memory = Memory(link.take(message), message["size"])
    assert bytes(memory.map(writable=True)[:4]) == b"data"
    memory.close()
    channel.close()
    assert link.read() == b""


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_the_host_takes_only_strict_json(constant):
    """Parsers of other languages reject these, so the host neither sends nor takes them."""
    body = f'{{"type": "log", "text": {constant}}}'.encode()
    with pytest.raises(ChannelError, match="is not JSON"):
        Decoder().feed(len(body).to_bytes(4, "little") + body)
    with pytest.raises(ChannelError, match="cannot be encoded"):
        encode({"type": "log", "text": float(constant.lower().replace("infinity", "inf"))})
