"""The channel to an extension process: descriptors of segments go with their messages."""

import array
import mmap
import os
import socket
import sys

import pytest

from mir_commander.extensions.process.channel import Channel
from mir_commander.node_data import Segment

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets: Windows is not supported yet")


def test_a_segment_may_be_closed_while_its_message_waits(qapp):
    """A window may be closed, and its frame segment with it, before the writer has sent the segment."""
    host_end, process_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    process_end.settimeout(5)
    channel = Channel(host_end, "test", on_message=lambda _: None, on_closed=lambda _: None)
    segment = Segment(mmap.PAGESIZE)
    segment.view(0, 4)[:] = b"data"
    channel.send({"type": "segment", "seg": segment.id, "size": segment.size, "writable": True}, segment.fd)
    segment.close()  # the writer has not even started
    channel.start()
    _, ancillary, _, _ = process_end.recvmsg(1 << 16, socket.CMSG_SPACE(4))
    assert ancillary, "the descriptor did not come"
    fds = array.array("i")
    fds.frombytes(ancillary[0][2])
    with mmap.mmap(fds[0], mmap.PAGESIZE) as received:
        assert received[:4] == b"data"
    os.close(fds[0])
    channel.close()
    process_end.close()
