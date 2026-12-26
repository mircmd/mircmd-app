"""An extension process and what the host keeps for it (docs/extensions/README.md).

ExtensionProcess starts the executable of a package with one end of a socket pair, says hello, logs its
stdout and stderr, and answers the requests every kind of extension makes: `staging` (writable buffers),
`node_data` (a lease of a node's bytes, see locks.py), `release`, `log`. The rest goes to the owner (an import, an
export, a program) through `on_message`; the owner answers requests with reply(). An error of the owner's
handler (KeyError, TypeError, ValueError for invalid arguments) is the answer "invalid".

The host never interrupts a process by time. A request without an answer for BUSY_AFTER_MS makes the
process "busy", which the owner shows; only the user stops it (stop() or kill()). A process that waits for the
host's answer to its own request (the user is asked something) is not busy, and this wait does not count.

The first message of the process is its hello; another first message or another protocol version ends the
process, and the reason is what the owner shows. Both hellos carry the features their side supports: a feature
added to the protocol later is used only when both sides name it.

The process gets the environment of the user without the variables of the host's packaging (libraries and
plugins of a bundled application would be loaded instead of the system's).
"""

import collections
import itertools
import logging
import os
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import shiboken6
from PySide6.QtCore import QLocale, QObject, QTimer, Signal

from mir_commander import __version__
from mir_commander.extensions.process.channel import Channel, ChannelError, in_gui_thread, weak_method
from mir_commander.extensions.process.locks import LOCKS
from mir_commander.extensions.process.package import platform_key
from mir_commander.node_data import ARENAS, Segment

if TYPE_CHECKING:
    from mir_commander.item import Item

logger = logging.getLogger(__name__)

BUSY_AFTER_MS = 2000
EXIT_GRACE_S = 0.5  # at the exit of the application, the time processes have to end by themselves
STDERR_LINES = 20  # kept for the reason of a crash
HOST_FEATURES: frozenset[str] = frozenset()  # additions to protocol 1 the host supports; none yet
# The messages of the protocol a process may send; one of them from the wrong kind of extension is "denied",
# any other is "unknown".
MESSAGES_FROM_PROCESS = frozenset(
    {
        "hello", "log", "notify", "progress", "staging", "release_staging", "node_data", "release", "node_add",
        "node_write", "node_replace", "node_commit", "show_node", "panel_patch", "dialog", "dialog_patch",
        "message_box", "save_image", "reply",
    }
)  # fmt: skip
# Variables of the host's packaging that would make an extension load the host's libraries or plugins.
_PACKAGING_VARIABLES = ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH")
_PACKAGING_PREFIXES = ("QT_", "PYTHON")


class _SegmentEvents(QObject):
    """Arenas are closed on any thread (when the garbage collector frees their last node)."""

    closed = Signal(int)


SEGMENT_EVENTS = _SegmentEvents()


def _segment_closed(segment_id: int):
    if shiboken6.isValid(SEGMENT_EVENTS):  # at the exit of the interpreter nodes may outlive it
        SEGMENT_EVENTS.closed.emit(segment_id)


ARENAS.closed_callbacks.append(_segment_closed)


class ExtensionProcess(QObject):
    """One running process of an extension. Lives on the GUI thread."""

    finished = Signal(str, bool)  # the reason, and whether the host ended it (not a crash)
    busy_changed = Signal(bool)

    _ids = itertools.count(1)

    def __init__(self, extension_id: str, executable: Path, kind: str, package: Path, protocol: int):
        super().__init__()
        self.extension_id = extension_id
        self._executable = executable
        self._kind = kind
        self._package = package
        self._protocol = protocol  # the version in the package's manifest
        self.features: frozenset[str] = frozenset()  # what the process supports, from its hello
        self._channel: Channel | None = None
        self._popen: subprocess.Popen | None = None
        self._requests: dict[int, tuple[Callable[[dict[str, Any]], None], float]] = {}  # sent at, by _clock()
        self._sent_segments: set[int] = set()
        self._staging: dict[int, Segment] = {}
        self._stderr: collections.deque[str] = collections.deque(maxlen=STDERR_LINES)
        self._ended_by_host = False
        self._done = False
        self._greeted = False
        self._failure = ""  # why the host ended the process, e.g. another protocol: the reason of its end
        self._unanswered: set[int] = set()  # requests of the process the host has not answered yet
        self._waits_since = 0.0  # when the first of them came
        self._waited = 0.0  # seconds the process has waited for the host before
        self.busy = False
        self._busy_timer = QTimer(self, interval=BUSY_AFTER_MS // 4)
        self._busy_timer.timeout.connect(self._check_busy)
        # Which nodes the process may read: set by the owner, a function from an id to the node or None.
        self.find_node: Callable[[int], Item | None] = lambda node_id: None
        # The owner's handler of the other messages, requests among them.
        self.on_message: Callable[[dict[str, Any]], None] = self.refuse
        SEGMENT_EVENTS.closed.connect(self.drop_segment)

    # --- lifecycle --------------------------------------------------------------------------------------
    def start(self):
        """Starts the process; raises OSError if it cannot be started."""
        host_end, child_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._popen = subprocess.Popen(
                [str(self._executable)],
                cwd=self._package,
                env=_environment(child_end.fileno()),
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
        # The threads get no reference to this Qt object, only functions that reach it from the GUI thread.
        on_message, on_closed = weak_method(self, "_on_message"), weak_method(self, "_on_channel_closed")
        self._channel = Channel(host_end, self.extension_id, on_message, on_closed)
        self._channel.start()
        name = self.extension_id
        for stream, level, kept in (
            (self._popen.stdout, logging.INFO, None),
            (self._popen.stderr, logging.WARNING, self._stderr),
        ):
            threading.Thread(
                target=_log_output, args=(stream, level, name, kept), name=f"ext-out-{name}", daemon=True
            ).start()
        on_exit = weak_method(self, "_on_exit")
        threading.Thread(target=_wait, args=(self._popen, on_exit), name=f"ext-wait-{name}", daemon=True).start()
        hello = {"type": "hello", "protocol": self._protocol, "host": __version__, "kind": self._kind}
        self.send({**hello, "platform": platform_key(), "locale": locale(), "features": sorted(HOST_FEATURES)})
        self._busy_timer.start()

    def stop(self):
        """Closes the channel: the process exits by itself."""
        self._ended_by_host = True
        if self._channel is not None:
            self._channel.close()

    def fail(self, reason: str):
        """Ends a process that broke the protocol; `reason` becomes the reason of its end."""
        logger.error("[%s] %s", self.extension_id, reason)
        self._failure = reason
        self.kill()

    def kill(self):
        """Stops the process at once (the user pressed Stop or Cancel)."""
        self._ended_by_host = True
        if self._popen is not None and self._popen.poll() is None:
            self._popen.kill()

    def terminate(self, deadline: float):
        """At the exit of the application, after stop(): the process may end by itself on the end of the channel
        until `deadline` (time.monotonic()), then it is asked to end."""
        if self._popen is None or self._popen.poll() is not None:
            return
        try:
            self._popen.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self._popen.terminate()

    @property
    def running(self) -> bool:
        return self._popen is not None and not self._done

    def _on_channel_closed(self, reason: str):
        if reason:
            logger.error("[%s] channel error: %s", self.extension_id, reason)
        if self._popen is not None and self._popen.poll() is None and not self._ended_by_host:
            # the process closed its end or broke the protocol: it must not keep running unseen
            self._popen.kill()

    def _on_exit(self, code: int):
        self._done = True
        self._busy_timer.stop()
        self._requests.clear()
        self._unanswered.clear()
        self._set_busy(False)
        LOCKS.forget(self)
        if self._channel is not None:
            self._channel.close()
        reason = self._reason(code)
        if code != 0 and not self._ended_by_host:
            logger.error("[%s] %s", self.extension_id, reason)
        self.finished.emit(reason, self._ended_by_host and code in (0, -signal.SIGKILL, -signal.SIGTERM))
        for segment in self.take_staging():  # what the owner did not take (an importer's buffers it keeps)
            segment.close()

    def _reason(self, code: int) -> str:
        if self._failure:
            return self._failure
        if code < 0:
            try:
                text = f"killed by signal {signal.Signals(-code).name}"
            except ValueError:
                text = f"killed by signal {-code}"
        else:
            text = f"exit code {code}"
        tail = "\n".join(list(self._stderr)[-5:])
        return f"{text}\n{tail}" if tail and code != 0 else text

    # --- messages ---------------------------------------------------------------------------------------
    def send(self, message: dict[str, Any], fd: int | None = None) -> bool:
        """False if the message cannot be encoded (e.g. a file name that is not UTF-8): it is logged, not sent."""
        if self._channel is None or self._done:
            return True  # nobody to send it to
        try:
            self._channel.send(message, fd)
        except ChannelError as error:
            logger.error("[%s] cannot send %s: %s", self.extension_id, message.get("type"), error)
            return False
        return True

    def request(self, message: dict[str, Any], callback: Callable[[dict[str, Any]], None]):
        """Sends a request; callback gets the reply ({"ok": ..., ...}) on the GUI thread, later than this call."""
        request_id = next(self._ids)
        self._requests[request_id] = (callback, self._clock())
        if not self.send({**message, "id": request_id}):
            del self._requests[request_id]
            reply = {"type": "reply", "re": request_id, "ok": False, "error": "failed"}
            in_gui_thread(callback, {**reply, "text": f"the {message['type']} request cannot be encoded"})

    def refuse(self, message: dict[str, Any]):
        """The answer to a message the owner does not take: "denied" for a message of the protocol this kind of
        extension may not send, "unknown" for one the protocol does not have."""
        kind = message["type"]
        error = "denied" if kind in MESSAGES_FROM_PROCESS else "unknown"
        self.reply_error(message, error, f"{self._kind} extensions cannot send {kind}")

    def reply(self, request: dict[str, Any], **data: Any):
        self._reply(request, {"ok": True, **data})

    def reply_error(self, request: dict[str, Any], error: str, text: str = ""):
        self._reply(request, {"ok": False, "error": error, "text": text})

    def _reply(self, request: dict[str, Any], fields: dict[str, Any]):
        if "id" not in request:
            return  # an event
        self._end_wait(request["id"])
        self.send({"type": "reply", "re": request["id"], **fields})

    def _on_message(self, message: dict[str, Any]):
        kind = message["type"]
        if not self._greeted and kind != "hello":
            self.fail(f"the extension sent {kind} before hello")
            return
        if kind == "reply":
            self._on_reply(message)
            return
        if isinstance(message.get("id"), int):  # the id comes from the extension: it may be anything
            self._begin_wait(message["id"])
        handler = _COMMON.get(kind)
        try:
            if handler is not None:
                handler(self, message)
            else:
                self.on_message(message)
        except (KeyError, TypeError, ValueError) as error:
            logger.error("[%s] invalid %s: %s", self.extension_id, kind, error)
            self.reply_error(message, "invalid", str(error))
        except OSError as error:  # e.g. no memory for a buffer
            logger.error("[%s] %s failed: %s", self.extension_id, kind, error)
            self.reply_error(message, "failed", str(error))

    def _on_reply(self, message: dict[str, Any]):
        entry = self._requests.pop(message.get("re", -1), None)
        if entry is None:
            logger.warning("[%s] a reply to no request: %s", self.extension_id, message.get("re"))
            return
        self._check_busy()
        entry[0](message)

    def _begin_wait(self, request_id: int):
        if not self._unanswered:
            self._waits_since = time.monotonic()
        self._unanswered.add(request_id)

    def _end_wait(self, request_id: Any):
        if not isinstance(request_id, int) or request_id not in self._unanswered:
            return
        self._unanswered.remove(request_id)
        if not self._unanswered:
            self._waited += time.monotonic() - self._waits_since

    def _clock(self) -> float:
        """Seconds that stand still while the process waits for the host."""
        return (self._waits_since if self._unanswered else time.monotonic()) - self._waited

    def _check_busy(self):
        """Busy: a request of the host has waited too long, while the process waits for nothing from the host."""
        now = self._clock()
        waited = any(now - sent >= BUSY_AFTER_MS / 1000 for _, sent in self._requests.values())
        self._set_busy(waited and not self._unanswered)

    def _set_busy(self, busy: bool):
        if busy != self.busy:
            self.busy = busy
            self.busy_changed.emit(busy)

    # --- segments ---------------------------------------------------------------------------------------
    def send_segment(self, segment: Segment, writable: bool):
        """Gives the process a segment once; writable: the read-write descriptor, otherwise the read-only one."""
        if segment.id in self._sent_segments:
            return
        fd = segment.fd if writable else segment.ro_fd
        if fd is None:
            raise OSError("shared memory descriptors are not available on this platform")
        self._sent_segments.add(segment.id)
        self.send({"type": "segment", "seg": segment.id, "size": segment.size, "writable": writable}, fd)

    def drop_segment(self, segment_id: int):
        if segment_id in self._sent_segments:
            self._sent_segments.discard(segment_id)
            self.send({"type": "drop_segment", "seg": segment_id})

    def staging_segment(self, segment_id: Any) -> Segment:
        """A buffer the host gave this process; ValueError otherwise."""
        segment = self._staging.get(segment_id) if isinstance(segment_id, int) else None
        if segment is None:
            raise ValueError(f"no staging buffer {segment_id}")
        return segment

    def take_staging(self) -> list[Segment]:
        """The buffers, which the process no longer writes to (it has exited): the owner keeps them."""
        segments, self._staging = list(self._staging.values()), {}
        return segments

    def grant_lease(self, request: dict[str, Any], item: "Item"):
        """Answers `node_data`: now or, after another process's write, later than the request."""
        data, version = item.get_node_data(), item.get_version()
        segment = data.segment
        try:
            if segment is not None:
                self.send_segment(segment, writable=False)
        except OSError as error:
            self.reply_error(request, "failed", str(error))
            return
        LOCKS.lease(self, item.get_id(), version, data)
        if segment is None:
            self.reply(request, seg=None, offset=0, size=0, version=version)
        else:
            self.reply(request, seg=segment.id, offset=data.offset, size=data.size, version=version)


def _wait(popen: subprocess.Popen, on_exit: Callable[[int], None]):
    in_gui_thread(on_exit, popen.wait())


def _log_output(stream, level: int, name: str, kept: collections.deque[str] | None):
    for raw in stream:
        line = raw.decode(errors="replace").rstrip()
        if kept is not None:
            kept.append(line)  # deque.append is thread-safe
        logger.log(level, "[%s] %s", name, line)


def locale() -> str:
    """The language of the interface as BCP 47, "ru-RU": Qt names it "ru_RU", and its C locale is English."""
    name = QLocale().name()
    return "en-US" if name == "C" else name.replace("_", "-")


def _environment(ipc_fd: int) -> dict[str, str]:
    """The environment of a process: the user's one without the host's packaging, plus the channel."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in _PACKAGING_VARIABLES and not name.startswith(_PACKAGING_PREFIXES)
    }
    return {**env, "MIRCMD_IPC_FD": str(ipc_fd)}


def _hello(process: ExtensionProcess, message: dict[str, Any]):
    process._greeted = True
    if message.get("protocol") != process._protocol:
        process.fail(f"the extension speaks protocol {message.get('protocol')}, its package says {process._protocol}")
        return
    features = message.get("features")
    if isinstance(features, list):
        process.features = frozenset(name for name in features if isinstance(name, str))
    logger.debug("[%s] started, SDK %s", process.extension_id, message.get("sdk"))


def _log(process: ExtensionProcess, message: dict[str, Any]):
    levels = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}
    logger.log(levels.get(message.get("level", "info"), logging.INFO), "[%s] %s", process.extension_id, message["text"])


def _staging(process: ExtensionProcess, message: dict[str, Any]):
    size = message["size"]
    if not isinstance(size, int) or size <= 0:
        raise ValueError(f"invalid size {size}")
    segment = Segment(size, readonly_fd=True)  # read-only too: an importer's buffer becomes an arena
    process._staging[segment.id] = segment
    process.send_segment(segment, writable=True)
    process.reply(message, seg=segment.id)


def _release_staging(process: ExtensionProcess, message: dict[str, Any]):
    if process._kind != "program":
        # an importer's buffers become the arenas of its nodes once it has exited: they are not its to release
        logger.error("[%s] %s extensions cannot release buffers", process.extension_id, process._kind)
        return
    segment = process._staging.pop(message["seg"], None)
    if segment is not None:
        process.drop_segment(segment.id)
        segment.close()


def _node_data(process: ExtensionProcess, message: dict[str, Any]):
    item = process.find_node(message["node"])
    if item is None:
        process.reply_error(message, "denied", f"node {message['node']} is not available")
        return
    LOCKS.read(process, item, lambda: process.grant_lease(message, item))


def _release(process: ExtensionProcess, message: dict[str, Any]):
    LOCKS.release(process, message["node"], message["version"])


_COMMON: dict[str, Callable[[ExtensionProcess, dict[str, Any]], None]] = {
    "hello": _hello,
    "log": _log,
    "staging": _staging,
    "release_staging": _release_staging,
    "node_data": _node_data,
    "release": _release,
}
