"""Programs: windows whose content an extension process draws (docs/extensions/README.md, "Программы").

- One process serves all windows of a program extension (ProgramProcess): they share, e.g., its GPU device.
- A window (ProcessProgram) gets the subtree of the node it was opened on, without data; the program reads the
  data by id (leases, see process.py) and gets the changes of the subtree as `tree_changed`.
- The program draws into a frame segment of the window: two frames, the window shows one while the program draws
  the other; a QImage over the segment shows it without a copy. A program that answers "unchanged" drew nothing:
  the window keeps the frame it shows.
- With the "project.write" capability the program changes nodes of its subtree through the host: the bytes come
  from its staging buffer, the host writes them and notifies the other windows with the program's details. A write
  into bytes other processes lease waits for their release (locks.py).
- The host never interrupts a program: a window without an answer for a while says so and offers "Stop"; a
  stopped process leaves its last frame with "Restart" and "Close".
"""

import itertools
import logging
import math
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, cast

import shiboken6
from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QStandardItem
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMdiSubWindow, QPushButton, QVBoxLayout, QWidget

from mir_commander.extensions.manifest import PROJECT_WRITE, Metadata, ProgramSection
from mir_commander.extensions.process import tree
from mir_commander.extensions.process.locks import LOCKS
from mir_commander.extensions.process.process import EXIT_GRACE_S, ExtensionProcess
from mir_commander.extensions.process.program_ui import ProgramUi
from mir_commander.item import Item
from mir_commander.node_data import NodeData, Segment
from mir_commander.sdk import keys
from mir_commander.sdk.base_program import BaseProgram, MessageChannel

logger = logging.getLogger(__name__)

FRAME_FORMAT = "xrgb8888"  # the pixels of the frame segment: 0xFFRRGGBB, QImage.Format_RGB32

# Messages a program process sends about one of its windows.
_WINDOW_MESSAGES = {
    "node_write",
    "node_replace",
    "node_commit",
    "show_node",
    "panel_patch",
    "dialog",
    "dialog_patch",
    "message_box",
    "save_image",
}
# Messages that do not end a series of writes: after any other message the writes of the program without
# node_commit are announced anyway (node_commit announces its own node with the program's details).
_NOT_ENDING_WRITES = {"node_write", "node_commit", "staging", "release_staging", "node_data", "release", "log"}


@dataclass(frozen=True)
class ProgramPackage:
    metadata: Metadata
    root: Path
    executable: Path
    section: ProgramSection
    protocol: int  # the version of the protocol in the manifest

    @property
    def writable(self) -> bool:
        return PROJECT_WRITE in self.section.capabilities


def _frame_half() -> int:
    """Bytes of one frame: enough for a window as large as the largest screen, in physical pixels."""
    pixels = 3840 * 2400
    for screen in QGuiApplication.screens():
        size, dpr = screen.size(), screen.devicePixelRatio()
        pixels = max(pixels, math.ceil(size.width() * dpr) * math.ceil(size.height() * dpr))
    return pixels * 4


class ProgramProcess:
    """The process of a program extension and the windows it serves."""

    running: ClassVar[dict[str, "ProgramProcess"]] = {}  # by extension id

    @classmethod
    def of(cls, package: ProgramPackage) -> "ProgramProcess":
        if (process := cls.running.get(package.metadata.id)) is None:
            process = cls.running[package.metadata.id] = cls(package)
        return process

    @classmethod
    def stop_all(cls):
        """At the exit of the application: the processes see the end of their channels and have EXIT_GRACE_S to end
        by themselves, all of them at once; then the rest are asked to end."""
        processes = [p._process for p in cls.running.values() if p._process is not None]
        for program in cls.running.values():
            program.windows.clear()
        for process in processes:
            process.stop()
        deadline = time.monotonic() + EXIT_GRACE_S
        for process in processes:
            process.terminate(deadline)
        cls.running.clear()

    def __init__(self, package: ProgramPackage):
        self.package = package
        self.windows: dict[int, ProcessProgram] = {}
        self._process: ExtensionProcess | None = None
        self._dirty: dict[int, tuple[ProcessProgram, Item]] = {}  # written without node_commit, by node id
        # Windows the program has not yet answered close_window for: it may still read their nodes for a frame.
        self._closing: dict[int, ProcessProgram] = {}
        self._restart_when_stopped = False

    # --- lifecycle --------------------------------------------------------------------------------------
    def open_window(self, window: "ProcessProgram"):
        self.windows[window.window_id] = window
        if self._start():
            self._open(window)

    def close_window(self, window: "ProcessProgram"):
        """close_window is a request: until the program answers it, it may still draw a frame of the window and read
        its nodes. Then the frame segment is dropped and, after the last window, the channel closed."""
        if self.windows.pop(window.window_id, None) is None:
            return
        if not self.windows and ProgramProcess.running.get(self.package.metadata.id) is self:
            del ProgramProcess.running[self.package.metadata.id]
        process = self._process
        if process is None:
            return
        self._closing[window.window_id] = window

        def closed(_reply: dict[str, Any]):
            self._closing.pop(window.window_id, None)
            process.drop_segment(window.frame.id)
            if not self.windows and not self._closing:
                process.stop()

        self.request({"type": "close_window", "window": window.window_id}, closed)

    def stop(self):
        """The user's Stop: the process ends at once."""
        if self._process is not None:
            self._process.kill()

    def restart(self):
        """A new process for all the windows (after a crash, a Stop, or a new version of the package)."""
        if self._process is not None and self._process.running:
            self._restart_when_stopped = True
            self._process.stop()
            return
        if self._start():
            for window in self.windows.values():
                self._open(window)

    def reload(self, package: ProgramPackage):
        """A new version of the package: the windows open again in a process of it."""
        self.package = package
        for window in self.windows.values():
            window.package = package
        self.restart()

    def remove(self):
        """The package is gone: its windows say so."""
        ProgramProcess.running.pop(self.package.metadata.id, None)
        for window in self.windows.values():
            window.view.show_state("removed", window.tr("The extension was removed"))
        if self._process is not None:
            self._process.stop()

    def _start(self) -> bool:
        if self._process is not None and self._process.running:
            return True
        package = self.package
        process = ExtensionProcess(package.metadata.id, package.executable, "program", package.root, package.protocol)
        process.find_node = self._find_node
        process.on_message = self._on_message
        process.finished.connect(lambda reason, _by_host: self._on_finished(process, reason))
        process.busy_changed.connect(self._on_busy)
        try:
            process.start()
        except OSError as error:
            logger.error("[%s] cannot start: %s", package.metadata.id, error)
            for window in self.windows.values():
                window.view.show_state("stopped", window.tr("{} cannot start: {}").format(package.metadata.name, error))
            return False
        self._process = process
        return True

    def _open(self, window: "ProcessProgram"):
        assert self._process is not None
        window.view.show_state("starting", window.tr("Starting…"))
        self._process.send_segment(window.frame, writable=True)
        message = {
            "type": "open_window",
            "window": window.window_id,
            "tree": tree.node_json(window.root),
            "writable": self.package.writable,
            "frame": {"seg": window.frame.id, "size": window.frame.size, "format": FRAME_FORMAT},
        }
        self.request(message, window.opened)

    def _on_finished(self, process: ExtensionProcess, reason: str):
        if process is not self._process:
            return
        self._process, self._dirty, self._closing = None, {}, {}
        if self._restart_when_stopped:
            self._restart_when_stopped = False
            self.restart()
            return
        for window in self.windows.values():
            if window.view.state != "removed":
                window.view.show_state(
                    "stopped", window.tr("{} crashed: {}").format(self.package.metadata.name, reason)
                )

    def _on_busy(self, busy: bool):
        for window in self.windows.values():
            window.view.set_busy(busy)

    # --- messages ---------------------------------------------------------------------------------------
    def send(self, message: dict[str, Any]):
        if self._process is not None:
            self._process.send(message)

    def request(self, message: dict[str, Any], callback):
        if self._process is None:
            return

        def answered(reply: dict[str, Any]):
            self._announce_writes()
            callback(reply)

        self._process.request(message, answered)

    def _find_node(self, node_id: int) -> "Item | None":
        for window in [*self.windows.values(), *self._closing.values()]:
            if (item := tree.find(window.root, node_id)) is not None:
                return item
        return None

    def _on_message(self, message: dict[str, Any]):
        process = self._process
        if process is None:
            return
        kind = message["type"]
        if kind not in _NOT_ENDING_WRITES:
            self._announce_writes()
        if kind == "notify" and message.get("window") is None:
            logger.info("[%s] %s", self.package.metadata.id, message.get("text"))
            return
        if kind not in _WINDOW_MESSAGES and kind != "notify":
            process.refuse(message)
            return
        window = self.windows.get(message.get("window", -1))
        if window is None:
            process.reply_error(message, "invalid", f"no window {message.get('window')}")
        elif kind == "notify":
            window.notify(message.get("channel"), str(message.get("text")))
        else:
            getattr(self, f"_{kind}")(process, window, message)

    def _node(self, window: "ProcessProgram", message: dict[str, Any], writes: bool) -> Item:
        if writes and not self.package.writable:
            raise PermissionError(f"the program has no {PROJECT_WRITE} capability")
        item = tree.find(window.root, message["node"])
        if item is None:
            raise PermissionError(f"node {message['node']} is not in the window's subtree")
        return item

    def _staged(self, process: ExtensionProcess, message: dict[str, Any]) -> memoryview:
        """The bytes a message points to in a staging buffer; no buffer (seg null) for no bytes."""
        src, length = message.get("src", 0), message["len"]
        if message["seg"] is None:
            if length != 0:
                raise ValueError(f"{length} bytes without a buffer")
            return memoryview(b"")
        segment = process.staging_segment(message["seg"])
        if (
            not isinstance(src, int)
            or not isinstance(length, int)
            or src < 0
            or length < 0
            or src + length > segment.size
        ):
            raise ValueError(f"{length} bytes at {src} are outside the buffer")
        return segment.view(src, length)

    def _node_write(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        try:
            item = self._node(window, message, writes=True)
        except PermissionError as error:
            process.reply_error(message, "denied", str(error))
            return
        offset = message["offset"]
        item.get_node_data().check_write(offset, len(self._staged(process, message)))  # ValueError: invalid, at once

        def apply():  # now, or after the leases of other processes
            try:
                item.get_node_data().write(offset, self._staged(process, message))
            except ValueError as error:  # the buffer or the data changed while the write waited
                process.reply_error(message, "invalid", str(error))
                return
            item.data_written()
            self._dirty[item.get_id()] = (window, item)
            process.reply(message, version=item.get_version())

        def refuse():
            process.reply_error(message, "busy", "the node is leased by another process, and this one holds leases")

        LOCKS.write(process, item, apply, refuse)

    def _node_replace(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        try:
            item = self._node(window, message, writes=True)
        except PermissionError as error:
            process.reply_error(message, "denied", str(error))
            return
        item.set_data(NodeData.from_bytes(self._staged(process, message)))
        self._end_writes(item.get_id())
        process.reply(message, version=item.get_version())
        window.node_changed_signal.emit(item.get_id(), message.get("details"))

    def _node_commit(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        try:
            item = self._node(window, message, writes=True)
        except PermissionError as error:
            logger.error("[%s] %s", self.package.metadata.id, error)
            return
        self._end_writes(item.get_id())
        window.node_changed_signal.emit(item.get_id(), message.get("details"))

    def _announce_writes(self):
        dirty, self._dirty = self._dirty, {}
        for node_id, (window, _) in dirty.items():
            self._end_writes(node_id)
            window.node_changed_signal.emit(node_id, None)

    def _end_writes(self, node_id: int):
        """The program's writes into the node end: other processes may lease it again (locks.py)."""
        self._dirty.pop(node_id, None)
        if self._process is not None:
            LOCKS.end(self._process, node_id)

    def _show_node(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        try:
            window.show_node(self._node(window, message, writes=False))
        except PermissionError as error:
            logger.error("[%s] %s", self.package.metadata.id, error)

    def _panel_patch(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        window.control_panel_signal.emit("patch", message["ops"])

    def _dialog(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        window.ui.handle("dialog", message["description"])

    def _dialog_patch(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        window.ui.handle("dialog_patch", message["ops"])

    def _message_box(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        window.ui.handle("message_box", message["description"])

    def _save_image(self, process: ExtensionProcess, window: "ProcessProgram", message: dict[str, Any]):
        width, height = message["width"], message["height"]
        rgba = bytes(self._staged(process, {**message, "len": width * height * 4}))
        window.ui.save_image(
            str(message["path"]),
            width,
            height,
            rgba,
            lambda saved: process.reply(message, saved=saved),
            lambda error: process.reply_error(message, "failed", error),
        )


class ProcessProgram(BaseProgram):
    """A window of a program extension."""

    # To the control panel: "blocks" (a list of configs, or None) or "patch" (operations), see control_panel.py.
    control_panel_signal = Signal(str, object)

    _window_ids = itertools.count(1)

    def __init__(self, item: Item, package: ProgramPackage):
        super().__init__(item)
        self.root = item
        self.package = package
        self.window_id = next(self._window_ids)
        half = _frame_half()
        self.frame = Segment(2 * half)
        self.frame_half = half
        self._shown: Item = item  # the node of the subtree the window shows now: its title
        self.view = ProgramView(self)
        self.ui = ProgramUi(self, self.view)
        self._process = ProgramProcess.of(package)
        self._process.open_window(self)

    @property
    def process(self) -> ProgramProcess:
        return self._process

    def get_widget(self) -> QWidget:
        return self.view

    def get_title(self) -> str:
        return tree.full_name(self._shown)

    def get_state(self) -> bytes:
        return b""

    def opened(self, reply: dict[str, Any]):
        if not shiboken6.isValid(self.view) or self.view.state == "closed":
            return  # closed meanwhile
        if not reply["ok"]:
            text = str(reply.get("text") or reply.get("error"))
            self.view.show_state(
                "stopped", self.tr("{} cannot open the window: {}").format(self.package.metadata.name, text)
            )
            return
        self.view.show_state("running", "")
        self._process.request({"type": "context_menu", "window": self.window_id}, self._menu_received)
        self.update_control_panel_signal.emit()  # the panel asks for the blocks if this window is active

    def _menu_received(self, reply: dict[str, Any]):
        if not shiboken6.isValid(self.view):
            return
        self.ui.handle("context_menu", reply.get("items") if reply["ok"] else None)

    def request_control_panel(self):
        """Asks for the blocks of the control panel; a window that is not running answers nothing yet."""
        if self.view.state != "running":
            return
        ref = weakref.ref(self)

        def received(reply: dict[str, Any]):
            if (program := ref()) is not None:
                program.control_panel_signal.emit("blocks", reply.get("blocks") if reply["ok"] else None)

        self._process.request({"type": "panel", "window": self.window_id}, received)

    def send(self, message: dict[str, Any]):
        if self.view.state == "running":
            self._process.send({**message, "window": self.window_id})

    def action_event(self, action: str, data: dict[str, Any], instance_index: int):
        self.send({"type": "action", "action": action, "payload": {**data, "instance_index": instance_index}})
        self.view.request_render()

    def node_changed_event(self, node_id: int, details: dict[str, Any] | None):
        if (item := tree.find(self.root, node_id)) is None:
            return
        op = {"op": "data", "id": node_id, "size": item.get_node_data().size, "version": item.get_version()}
        self.send({"type": "tree_changed", "ops": [{**op, "details": details}]})
        self.view.request_render()

    def nodes_inserted_event(self, parent: QStandardItem, row: int, item: QStandardItem):
        if isinstance(item, Item) and tree.contains(self.root, parent):
            op = {"op": "insert", "parent": cast(Item, parent).get_id(), "index": row, "node": tree.node_json(item)}
            self.send({"type": "tree_changed", "ops": [op]})
            self.view.request_render()

    def close_event(self):
        """The window is closed: after close_window the program hears nothing about it, and its frame is freed."""
        self.view.closed()
        self._process.close_window(self)
        self.frame.close()

    def show_node(self, item: Item):
        self._shown = item
        self.update_window_title_signal.emit(self.get_title())

    def notify(self, channel: Any, text: str):
        target = MessageChannel.STATUS if channel == "status" else MessageChannel.CONSOLE
        self.send_message_signal.emit(target, f"{self.package.metadata.name}: {text}")


class ProgramView(QWidget):
    """Shows the frames the program draws and forwards the input to it, in physical pixels of the frame."""

    def __init__(self, program: ProcessProgram):
        super().__init__()
        self._program = weakref.ref(program)
        self.state, self.busy = "starting", False
        self.frame: tuple[int, int, float, int] | None = None  # w, h, dpr, offset of the frame on screen
        self.inflight: tuple[int, int, float, int] | None = None
        self.pending = False
        self.setMinimumSize(80, 60)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._overlay = _Overlay(self)

    # --- state ------------------------------------------------------------------------------------------
    def show_state(self, state: str, text: str):
        """ "starting", "running", "stopped" (Restart, Close) or "removed" (Close); see also closed()."""
        self.state, self.inflight, self.pending = state, None, False
        self.setMouseTracking(state == "running")  # hover effects of the program's interface
        self.busy = False
        self._overlay.show_state(state, text)
        if state == "running":
            self.request_render()
        self.update()

    def closed(self):
        """The window is closed: nothing goes to the program any more, and the frame is no longer shown."""
        self.state, self.frame, self.inflight, self.pending, self.busy = "closed", None, None, False, False
        self._overlay.hide()

    def set_busy(self, busy: bool):
        if self.state != "running":
            return
        self.busy = busy
        program = self._program()
        name = program.package.metadata.name if program else ""
        self._overlay.show_state("busy" if busy else "running", self.tr("{} is not responding").format(name))
        self.update()

    def close_window(self):
        widget = self.parentWidget()
        while widget is not None and not isinstance(widget, QMdiSubWindow):
            widget = widget.parentWidget()
        if widget is not None:
            widget.close()

    # --- rendering --------------------------------------------------------------------------------------
    def request_render(self):
        program = self._program()
        if self.state != "running" or program is None:
            return
        if self.inflight:
            self.pending = True
            return
        dpr = self.devicePixelRatioF()
        w, h = max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))
        if w * h * 4 > program.frame_half:  # beyond the frame buffer the program draws smaller, Qt scales it up
            scale = math.sqrt(program.frame_half / (w * h * 4))
            dpr *= scale
            w, h = max(1, int(w * scale)), max(1, int(h * scale))
        offset = program.frame_half - self.frame[3] if self.frame else 0  # the frame that is not on screen
        self.inflight, self.pending = (w, h, dpr, offset), False
        message = {"type": "render", "window": program.window_id, "width": w, "height": h, "dpr": dpr, "offset": offset}
        program.process.request(message, self._rendered)

    def _rendered(self, reply: dict[str, Any]):
        if not shiboken6.isValid(self) or self.inflight is None:
            return  # the window stopped meanwhile
        if reply["ok"]:
            if not reply.get("unchanged"):
                self.frame = self.inflight
            elif self.frame is None or self.frame[:3] != self.inflight[:3]:
                logger.error("render answered unchanged, but there is no frame of this size to keep")
            if (again := reply.get("again_ms")) and again > 0:
                QTimer.singleShot(int(again), self, self.request_render)
        else:
            logger.error("render failed: %s", reply.get("text") or reply.get("error"))
        self.inflight = None
        self.update()
        if self.pending:
            self.request_render()

    def resizeEvent(self, event):
        self._overlay.resize(self.size())
        self.request_render()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().window())
        program = self._program()
        if self.frame and program is not None:
            w, h, dpr, offset = self.frame
            # a QImage over the frame segment: no copy of the pixels
            image = QImage(program.frame.view(offset, w * h * 4), w, h, w * 4, QImage.Format.Format_RGB32)
            image.setDevicePixelRatio(dpr)
            p.drawImage(0, 0, image)
        if self.state != "running" or self.busy:
            p.fillRect(self.rect(), QColor(0, 0, 0, 150 if self.frame else 0))
        p.end()

    # --- input ------------------------------------------------------------------------------------------
    def _send(self, message: dict[str, Any]):
        if (program := self._program()) is not None:
            program.send(message)
            self.request_render()

    def _dpr(self) -> float:
        """Physical pixels of the frame per logical pixel of the window: input is in pixels of the frame."""
        return self.frame[2] if self.frame else self.devicePixelRatioF()

    def _position(self, event) -> tuple[int, int]:
        dpr = self._dpr()
        return round(event.position().x() * dpr), round(event.position().y() * dpr)

    def _pointer(self, kind: str, event, button: str | None):
        x, y = self._position(event)
        buttons, mods = keys.buttons(event.buttons()), keys.modifiers(event.modifiers())
        self._send(
            {"type": "pointer", "kind": kind, "x": x, "y": y, "button": button, "buttons": buttons, "modifiers": mods}
        )

    def mousePressEvent(self, event):
        self.setFocus()
        self._pointer("press", event, keys.button(event.button()))

    def mouseMoveEvent(self, event):
        self._pointer("move", event, None)

    def mouseReleaseEvent(self, event):
        self._pointer("release", event, keys.button(event.button()))

    def mouseDoubleClickEvent(self, event):
        self._pointer("double_click", event, keys.button(event.button()))

    def leaveEvent(self, event: QEvent):
        if self.state == "running":
            self._send(
                {"type": "pointer", "kind": "leave", "x": 0, "y": 0, "button": None, "buttons": [], "modifiers": []}
            )

    def wheelEvent(self, event):
        x, y = self._position(event)
        angle, pixels, dpr = event.angleDelta(), event.pixelDelta(), self._dpr()
        message = {
            "type": "wheel",
            "x": x,
            "y": y,
            "dx": angle.x() / 120,
            "dy": angle.y() / 120,
            "px": round(pixels.x() * dpr),  # Qt gives logical pixels
            "py": round(pixels.y() * dpr),
            "modifiers": keys.modifiers(event.modifiers()),
        }
        self._send(message)

    def _key(self, kind: str, event):
        key, code = keys.key_names(event)
        text = event.text() if kind == "press" and event.text().isprintable() else ""
        mods = keys.modifiers(event.modifiers())
        message = {"type": "key", "kind": kind, "key": key, "code": code, "text": text, "repeat": event.isAutoRepeat()}
        self._send({**message, "modifiers": mods})

    def keyPressEvent(self, event):
        if self.state != "running":
            return super().keyPressEvent(event)
        self._key("press", event)

    def keyReleaseEvent(self, event):
        if self.state != "running":
            return super().keyReleaseEvent(event)
        self._key("release", event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._send({"type": "focus", "focused": True})

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._send({"type": "focus", "focused": False})

    def contextMenuEvent(self, event):
        if (program := self._program()) is not None and self.state == "running":
            program.ui.show_menu(event.globalPos())

    def focusNextPrevChild(self, next_child: bool) -> bool:
        return False if self.state == "running" else super().focusNextPrevChild(next_child)  # Tab goes to the program


class _Overlay(QWidget):
    """Over the last frame: what happens to the program, and what the user can do about it."""

    def __init__(self, view: ProgramView):
        super().__init__(view)
        self._view = view
        self._text = QLabel(alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self._text.setStyleSheet("color: white;")
        self._stop = QPushButton(self.tr("Stop"))
        self._restart = QPushButton(self.tr("Restart"))
        self._close = QPushButton(self.tr("Close"))
        self._stop.clicked.connect(lambda: self._program_call("stop"))
        self._restart.clicked.connect(lambda: self._program_call("restart"))
        self._close.clicked.connect(view.close_window)
        buttons = QHBoxLayout()
        buttons.addStretch()
        for button in (self._stop, self._restart, self._close):
            buttons.addWidget(button)
        buttons.addStretch()
        layout = QVBoxLayout(self)
        layout.addStretch()
        layout.addWidget(self._text)
        layout.addLayout(buttons)
        layout.addStretch()
        self.hide()

    def _program_call(self, name: str):
        if (program := self._view._program()) is not None:
            getattr(program.process, name)()

    def show_state(self, state: str, text: str):
        if state == "running":
            self.hide()
            return
        self._text.setText(text)
        self._stop.setVisible(state == "busy")
        self._restart.setVisible(state == "stopped")
        self._close.setVisible(state in ("stopped", "removed"))
        self.resize(self._view.size())
        self.show()
        self.raise_()


def extensions_reloaded(changed: set[str], removed: set[str], packages: dict[str, ProgramPackage]):
    """After the extensions were read again: windows of changed programs open in new processes."""
    for extension_id, process in list(ProgramProcess.running.items()):
        if extension_id in removed or extension_id not in packages:
            process.remove()
        elif extension_id in changed:
            process.reload(packages[extension_id])
