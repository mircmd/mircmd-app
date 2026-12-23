"""The channel between the host and an extension process (docs/extensions/README.md, "Channel").

A message is a JSON object framed by its length, u32 little-endian. File descriptors of segments go with
their `segment` message through SCM_RIGHTS, one sendmsg per such frame. A reader and a writer thread keep
the GUI thread from ever blocking on the socket: a busy process that does not read cannot stall it.

A descriptor given to send() is duplicated at once and the copy is closed once it is sent: the caller may close
its own descriptor (e.g. the segment of a window that was closed) while the message still waits in the queue.

The threads hold no Qt objects: what they report goes to the GUI thread through one dispatcher that lives as
long as the application (in_gui_thread). A Qt object whose last reference went away in a worker thread would
be destroyed there, while its timers and posted events belong to the GUI thread.
"""

import array
import json
import logging
import os
import queue
import socket
import struct
import threading
import weakref
from collections.abc import Callable
from functools import partial
from typing import Any

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)

MAX_MESSAGE = 64 << 20
_HEADER = struct.Struct("<I")
_MAX_FDS = 16  # ancillary space of one recvmsg


class ChannelError(Exception):
    pass


def encode(message: dict[str, Any]) -> bytes:
    try:
        body = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except ValueError as error:  # NaN or infinity; a lone surrogate, e.g. of a file name that is not UTF-8
        raise ChannelError(f"the message cannot be encoded: {error}") from error
    if len(body) > MAX_MESSAGE:
        raise ChannelError(f"message of {len(body)} bytes is too large")
    return _HEADER.pack(len(body)) + body


class Decoder:
    """Splits the byte stream into messages."""

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        self._buffer += data
        messages = []
        while len(self._buffer) >= _HEADER.size:
            (length,) = _HEADER.unpack_from(self._buffer)
            if length > MAX_MESSAGE:
                raise ChannelError(f"message of {length} bytes is too large")
            if len(self._buffer) < _HEADER.size + length:
                break
            body = bytes(self._buffer[_HEADER.size : _HEADER.size + length])
            del self._buffer[: _HEADER.size + length]
            message = json.loads(body, parse_constant=_reject_constant)
            if not isinstance(message, dict) or not isinstance(message.get("type"), str):
                raise ChannelError("a message must be a JSON object with a string 'type'")
            messages.append(message)
        return messages


def _reject_constant(name: str) -> Any:
    raise ChannelError(f"{name} is not JSON")  # the protocol is strict JSON (RFC 8259) in both directions


class _Dispatcher(QObject):
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(self._run)  # the receiver is this object: queued from other threads

    @staticmethod
    def _run(function: Callable[[], None]):
        function()


_dispatcher: _Dispatcher | None = None


def in_gui_thread(function: Callable[..., None], *args: Any):
    """Runs function(*args) on the GUI thread; may be called from any thread. At the exit of the application,
    when the dispatcher is gone, the call is dropped."""
    assert _dispatcher is not None, "the dispatcher is created by the first channel, on the GUI thread"
    try:
        _dispatcher.call.emit(partial(function, *args))
    except RuntimeError:  # the Qt object of the dispatcher was deleted at exit
        pass


def weak_method(obj: object, name: str) -> Callable[..., None]:
    """A function that calls obj.name(...) if obj still exists: it does not keep obj alive."""
    ref = weakref.ref(obj)

    def call(*args: Any):
        if (target := ref()) is not None:
            getattr(target, name)(*args)

    return call


class Channel:
    """The host's end of the socket. Create it on the GUI thread; send() may be called from any thread.

    on_message(message) and on_closed(reason) run on the GUI thread; reason is "" at the end of the stream."""

    def __init__(
        self,
        sock: socket.socket,
        name: str,
        on_message: Callable[[dict[str, Any]], None],
        on_closed: Callable[[str], None],
    ):
        global _dispatcher
        if _dispatcher is None:
            _dispatcher = _Dispatcher()
        self._sock = sock
        self._name = name
        self._outgoing: queue.Queue[tuple[bytes, int | None] | None] = queue.Queue()
        self._on_message, self._on_closed = on_message, on_closed
        # Guards _closing against the writer: no descriptor is queued after the writer has drained the queue.
        self._lock = threading.Lock()
        self._closing = False
        self._reader = threading.Thread(target=self._read, name=f"ext-read-{name}", daemon=True)
        self._writer = threading.Thread(target=self._write, name=f"ext-write-{name}", daemon=True)

    def start(self):
        self._reader.start()
        self._writer.start()

    def send(self, message: dict[str, Any], fd: int | None = None):
        """Queues a message; a copy of `fd` goes with it (a segment). ChannelError: it cannot be encoded."""
        data = encode(message)
        with self._lock:
            if not self._closing:
                self._outgoing.put((data, None if fd is None else os.dup(fd)))

    def close(self):
        """Ends the channel: the process sees the end of the stream and exits."""
        with self._lock:
            if self._closing:
                return
            self._closing = True
            self._outgoing.put(None)

    # --- threads ----------------------------------------------------------------------------------------
    def _write(self):
        try:
            while (item := self._outgoing.get()) is not None:
                self._send_item(*item)
        except OSError as error:
            logger.debug("[%s] channel write ended: %s", self._name, error)
        finally:
            self._drain()
            try:
                self._sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _send_item(self, data: bytes, fd: int | None):
        if fd is None:
            self._sock.sendall(data)
            return
        try:
            fds = array.array("i", [fd])
            sent = self._sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)])
            if sent < len(data):
                self._sock.sendall(data[sent:])
        finally:
            os.close(fd)

    def _drain(self):
        """Closes the copies of descriptors that will not be sent: the channel ended."""
        with self._lock:
            self._closing = True
            while True:
                try:
                    item = self._outgoing.get_nowait()
                except queue.Empty:
                    return
                if item is not None and item[1] is not None:
                    os.close(item[1])

    def _read(self):
        decoder = Decoder()
        reason = ""
        try:
            while True:
                data, ancillary, _, _ = self._sock.recvmsg(1 << 16, socket.CMSG_SPACE(_MAX_FDS * 4))
                _close_received_fds(ancillary)  # processes have no descriptors to give the host
                if not data:
                    break
                for message in decoder.feed(data):
                    in_gui_thread(self._on_message, message)
        except (OSError, ChannelError, ValueError) as error:
            reason = str(error)
        in_gui_thread(self._on_closed, reason)
        self._sock.close()


def _close_received_fds(ancillary: list[tuple[int, int, bytes]]):
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds = array.array("i")
            fds.frombytes(data[: len(data) - len(data) % fds.itemsize])
            for fd in fds:
                os.close(fd)
