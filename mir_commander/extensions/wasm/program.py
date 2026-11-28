"""Programs on WASM protocol v1: a core module per window that draws the window's content itself.

- The node's shared memory is mapped read-only into the module ("node" region): the program reads
  the data in place and sees changes made by other windows at once.
- The program draws into two frames inside its own memory ("frame" region); the window wraps the
  frame's bytes in a QImage, so pixels are not copied either.
- Each window has a worker thread: calls into the module never block the interface, and a crash
  (trap) or a hang (watchdog) stops only this window.
- With the "project.write" capability the program changes the node through the host: node_write
  changes bytes in place, node_replace swaps the data for new data (another size). The host then
  notifies the other windows of the node, with the details the program gave.
- A program with a control panel in its manifest describes the panel's blocks (program_control_panel),
  gets the events of its widgets as actions (program_action) and changes the shown widgets with patches
  (control_panel_patch); control_panel.py shows them. The context menu, dialogs and message boxes work
  the same way (program_context_menu, dialog, message_box; program_ui.py).
"""

import collections
import json
import logging
import queue
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from PySide6.QtCore import QLocale, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

from mir_commander.extensions.manifest import Metadata
from mir_commander.extensions.wasm import runtime as rt
from mir_commander.extensions.wasm.program_ui import ProgramUi
from mir_commander.node_data import NodeData
from mir_commander.sdk.base_program import BaseProgram, MessageChannel

if TYPE_CHECKING:
    from mir_commander.extensions.wasm.gpu import GpuProgram
    from mir_commander.item import Item

logger = logging.getLogger(__name__)

PROJECT_WRITE = "project.write"
IMAGE_SAVE = "image.save"
CAPABILITIES = {"project.read", PROJECT_WRITE, IMAGE_SAVE}
CALL_TIMEOUT_MS = 3_000
INIT_TIMEOUT_MS = 10_000


class ControlPanelSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The panel offers "Apply for all": its actions go to every window of the program, not only the active one.
    apply_for_all: bool = False


class WasmProgramSection(BaseModel):
    """The `program` section of a protocol v1 manifest."""

    model_config = ConfigDict(extra="forbid")

    supported_node_types: list[str] = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    # "frame": a core module drawing into a frame on the CPU; "gpu": a wasi:webgpu component (gpu.py)
    surface: Literal["frame", "gpu"] = "frame"
    # The program has a control panel; its blocks come from the program itself.
    control_panel: ControlPanelSection | None = None


@dataclass
class WasmProgramExtension:
    metadata: Metadata
    root: Path
    wasm_path: Path
    section: WasmProgramSection

    @property
    def writable(self) -> bool:
        return PROJECT_WRITE in self.section.capabilities

    @property
    def can_save_images(self) -> bool:
        return IMAGE_SAVE in self.section.capabilities


def context_json(item: "Item", writable: bool) -> bytes:
    return json.dumps(
        {
            "node": {"id": item.get_id(), "type": item.get_type(), "name": item.text()},
            "locale": QLocale().name(),
            "config": {},
            "writable": writable,
        }
    ).encode()


class _NodeAccess:
    """Host functions for the node of one window. Runs on the worker thread; references the instance
    only weakly (the Store holds these functions)."""

    def __init__(self, data: NodeData, writable: bool, emit: Callable[[str, Any], None]):
        self.data = data
        self.writable = writable
        self.emit = emit
        self.instance: Callable[[], rt.Instance | None] = lambda: None
        self.dirty = False

    def handlers(self) -> dict[str, Callable[..., int]]:
        return {
            "node_write": self.write,
            "node_commit": self.commit,
            "node_replace": self.replace,
            "notify": self.notify,
            "control_panel_patch": self.control_panel_patch,
            "dialog": lambda text: self.ui("dialog", text),
            "dialog_patch": lambda text: self.ui("dialog_patch", text),
            "message_box": lambda text: self.ui("message_box", text),
            "save_image": self.save_image,
        }

    def write(self, offset: int, chunk) -> int:
        if not self.writable:
            return rt.DENIED
        try:
            self.data.write(offset, chunk)
        except ValueError:
            return rt.INVALID
        if (instance := self.instance()) is not None:
            instance.refresh("node")
        self.dirty = True
        return rt.OK

    def commit(self, details: str | None) -> int:
        if not self.writable:
            return rt.DENIED
        self.emit("changed", details)
        self.dirty = False
        return rt.OK

    def replace(self, chunk, details: str | None) -> int:
        if not self.writable:
            return rt.DENIED
        data = NodeData.from_bytes(chunk)
        if (instance := self.instance()) is None:
            return rt.FAILED
        try:
            pointer, _ = instance.map("node", data)  # in the same region, maybe at another place in its page
        except rt.RegionTooSmall:
            return rt.FAILED
        self.data = data
        self.dirty = False
        self.emit("replaced", (data, details))
        return pointer

    def notify(self, channel: int, text: str) -> int:
        self.emit("notify", (MessageChannel.STATUS if channel == 1 else MessageChannel.CONSOLE, text))
        return rt.OK

    def control_panel_patch(self, ops: str) -> int:
        self.emit("control_panel_patch", ops)
        return rt.OK

    def ui(self, kind: str, text: str) -> int:
        self.emit(kind, text)
        return rt.OK

    def save_image(self, path: str, width: int, height: int, rgba: bytes) -> int:
        if len(rgba) != width * height * 4:
            return rt.INVALID
        self.emit("save_image", (path, width, height, rgba))
        return rt.OK


class _Worker(threading.Thread):
    """Owns one instance and runs every call to it, in order (a Store is single-threaded)."""

    def __init__(
        self, extension: WasmProgramExtension, context: bytes, data: NodeData, emit: Callable[[str, Any], None]
    ):
        super().__init__(daemon=True, name=f"wasm-{extension.metadata.id}")
        self.extension, self.context, self.emit = extension, context, emit
        self.access = _NodeAccess(data, extension.writable, emit)
        self.commands: queue.Queue = queue.Queue()

    def run(self):
        try:
            instance = self._start()
        except rt.Trapped as error:
            return self.emit("trap", (str(error), error.interrupted))
        except rt.ExtensionError as error:
            return self.emit("error", str(error))
        self.emit("ready", instance)
        while (command := self.commands.get()) is not None:
            name, *args = command
            try:
                self._handle(instance, name, args)
            except rt.Trapped as error:
                return self.emit("trap", (str(error), error.interrupted))
            except rt.RegionTooSmall:
                return self.emit("restart", None)
            if self.access.dirty:  # writes without a commit: notify after the call
                self.access.commit(None)

    def _start(self) -> rt.Instance:
        module = rt.compile_module(self.extension.wasm_path)
        size = self.access.data.size
        reserve = max(64 * rt.MIB, 4 * size) if self.extension.writable else max(16 * rt.MIB, 2 * size)
        instance = rt.Instance(
            module,
            self.extension.metadata.id,
            self.access.handlers(),
            {"frame": 2 * rt.FB_HALF, "node": reserve},
            timeout_ms=CALL_TIMEOUT_MS,
        )
        self.access.instance = weakref.ref(instance)
        offset, size = instance.map("node", self.access.data)
        frame = instance.regions["frame"]
        ptr, length = instance.put(self.context)
        rc = instance.call(
            "program_init", ptr, length, offset, size, frame.offset, 2 * rt.FB_HALF, timeout_ms=INIT_TIMEOUT_MS
        )
        if rc != 0:
            raise rt.ExtensionError((instance.result() or b"").decode(errors="replace") or f"init failed ({rc})")
        instance.free(ptr, length)
        return instance

    def _handle(self, instance: rt.Instance, name: str, args: list[Any]):
        if name == "render":
            t0 = time.perf_counter()
            again_ms = instance.call("program_render", *args)
            self.emit("done", (time.perf_counter() - t0) * 1000)
            if again_ms and again_ms > 0:
                self.emit("again", again_ms)
        elif name == "data_changed":
            data, details = args
            if data is not self.access.data:
                self.access.data = data
                instance.map("node", data)
            else:
                instance.refresh("node")
            region = instance.regions["node"]
            ptr, length = instance.put(details.encode()) if details else (0, 0)
            instance.call("program_data_changed", region.pointer, region.size, ptr, length)
            instance.free(ptr, length)
        elif name == "key":
            kind, key, mods, text = args
            ptr, length = instance.put(text.encode())
            instance.call("program_key", kind, key, mods, ptr, length)
            instance.free(ptr, length)
        elif name == "control_panel":
            blocks = None
            if instance.has("program_control_panel") and instance.call("program_control_panel") == 0:
                blocks = (instance.result() or b"").decode(errors="replace")
            self.emit("control_panel", blocks)
        elif name == "context_menu":
            menu = None
            if instance.has("program_context_menu") and instance.call("program_context_menu") == 0:
                menu = (instance.result() or b"").decode(errors="replace")
            self.emit("context_menu", menu)
        elif name == "action":
            if not instance.has("program_action"):
                return
            action, payload = (instance.put(text.encode()) for text in args)
            instance.call("program_action", *action, *payload)
            instance.free(*action)
            instance.free(*payload)
        else:
            instance.call("program_" + name, *args)

    def send(self, *command: Any):
        self.commands.put(command)

    def stop(self):
        self.commands.put(None)


class _Bridge(QObject):
    """Delivers worker events to the GUI thread (a queued signal)."""

    delivered = Signal(int, str, object)


class FrameView(QWidget):
    """Shows the frames a program draws into its linear memory and forwards input to it."""

    def __init__(self, program: "FrameProgram"):
        super().__init__()
        self._program = weakref.ref(program)
        self.extension = program.extension
        self.bridge = _Bridge()
        self.bridge.delivered.connect(self._on_event)
        self.generation = 0
        self.worker: _Worker | None = None
        self.instance: rt.Instance | None = None  # kept after a crash: its memory holds the last frame
        self.state, self.message = "starting", ""
        self.frame: tuple[int, int, float, int] | None = None  # w, h, dpr, buffer
        self.inflight: tuple[int, int, float, int] | None = None
        self.pending = False
        self.render_ms: collections.deque[float] = collections.deque(maxlen=30)
        self.setMinimumSize(80, 60)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        # without an answer for this long the program is considered stuck (the watchdog should trap first)
        self.stuck = QTimer(self, singleShot=True, interval=CALL_TIMEOUT_MS + 2000)
        self.stuck.timeout.connect(lambda: self._fail("The program does not respond", False))
        self.destroyed.connect(self._destroyed)

    # --- lifecycle --------------------------------------------------------------------------------------
    def start(self):
        if self.worker:
            self.worker.stop()
        program = self._program()
        if program is None:
            return
        self.generation += 1
        gen = self.generation
        self.state, self.message = "starting", self.tr("Starting…")
        self.inflight, self.pending, self.frame = None, False, None
        # weak: the Store holds the host functions, which hold this function
        bridge = weakref.ref(self.bridge)

        def emit(kind: str, payload: Any):
            if (b := bridge()) is not None:
                b.delivered.emit(gen, kind, payload)

        self.worker = _Worker(
            self.extension, context_json(program.node, self.extension.writable), program.node.get_node_data(), emit
        )
        self.worker.start()
        self.update()

    def _destroyed(self, *_):
        if self.worker:
            self.worker.stop()
        self.worker = None

    def send(self, *command: Any):
        if self.worker and self.state == "running":
            self.worker.send(*command)

    def data_changed(self, data: NodeData, details: dict[str, Any] | None):
        self.send("data_changed", data, json.dumps(details) if details is not None else None)
        self.request_render()

    def _on_event(self, gen: int, kind: str, payload: Any):
        if gen != self.generation:
            return  # from a worker that was replaced
        program = self._program()
        if kind == "ready":
            self.instance, self.state, self.message = payload, "running", ""
            self.setMouseTracking(True)  # hover effects of the program's interface
            self.request_render()
            self.send("control_panel")  # a new instance: the panel shows its values
            self.send("context_menu")
        elif kind == "done" and self.inflight:
            self.stuck.stop()
            self.render_ms.append(payload)
            self.frame, self.inflight = self.inflight, None
            self.update()
            if self.pending:
                self.request_render()
        elif kind == "again":
            QTimer.singleShot(payload, self, self.request_render)
        elif kind == "changed" and program:
            program.node_written(None, json.loads(payload) if payload else None)
        elif kind == "replaced" and program:
            data, details = payload
            program.node_written(data, json.loads(details) if details else None)
        elif kind == "notify" and program:
            program.send_message_signal.emit(payload[0], f"{self.extension.metadata.name}: {payload[1]}")
        elif kind in ("control_panel", "control_panel_patch") and program:
            deliver_control_panel(program, kind, payload)
        elif kind in ("context_menu", "dialog", "dialog_patch", "message_box", "save_image") and program:
            program.ui.handle(kind, payload)
        elif kind == "restart":
            self.start()  # the node grew beyond the region reserved for it: map it into a new instance
        elif kind == "trap":
            text, interrupted = payload
            self._fail(
                self.tr("The program ran too long and was interrupted")
                if interrupted
                else self.tr("The program crashed: {}").format(text),
                True,
            )
        elif kind == "error":
            self._fail(self.tr("The program failed to start: {}").format(payload), True)

    def _fail(self, text: str, report: bool):
        self.stuck.stop()
        self.state, self.inflight = "dead", None
        self.message = text + "\n\n" + self.tr("Double-click to restart the program.")
        if report and (program := self._program()):
            program.send_message_signal.emit(MessageChannel.CONSOLE, f"{self.extension.metadata.name}: {text}")
        logger.error("[%s] %s", self.extension.metadata.id, text)
        self.update()

    # --- rendering --------------------------------------------------------------------------------------
    def request_render(self):
        if self.state != "running" or not self.worker:
            return
        if self.inflight:
            self.pending = True
            return
        dpr = self.devicePixelRatioF()
        # beyond the frame buffer the program draws at a lower resolution, Qt scales it up
        dpr = min(dpr, rt.FB_MAX_W / max(1, self.width()), rt.FB_MAX_H / max(1, self.height()))
        w, h = max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))
        buf = 1 - self.frame[3] if self.frame else 0  # draw into the frame that is not on screen
        self.inflight, self.pending = (w, h, dpr, buf), False
        self.worker.send("render", w, h, buf, dpr)
        self.stuck.start()

    def resizeEvent(self, event):
        self.request_render()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().window())
        if self.frame and self.instance:
            w, h, dpr, buf = self.frame
            # a QImage over the program's memory: no copy of the pixels
            image = QImage(memoryview(self.instance.frame(buf, w, h)), w, h, w * 4, QImage.Format.Format_RGB32)
            image.setDevicePixelRatio(dpr)
            p.drawImage(0, 0, image)
        if self.state != "running":
            p.fillRect(self.rect(), QColor(0, 0, 0, 150 if self.frame else 0))
            p.setPen(QColor(255, 120, 100) if self.state == "dead" else self.palette().text().color())
            p.drawText(
                self.rect().adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self.message,
            )
        p.end()

    # --- input: calls into the program, in physical pixels of the frame ---------------------------------
    def _position(self, event) -> tuple[int, int]:
        dpr = self.frame[2] if self.frame else self.devicePixelRatioF()
        return round(event.position().x() * dpr), round(event.position().y() * dpr)

    def _mouse(self, kind: int, event):
        self.send("mouse", kind, *self._position(event), event.buttons().value, event.modifiers().value)
        self.request_render()

    def mousePressEvent(self, event):
        self._mouse(0, event)

    def mouseMoveEvent(self, event):
        self._mouse(1, event)

    def mouseReleaseEvent(self, event):
        self._mouse(2, event)

    def mouseDoubleClickEvent(self, event):
        if self.state == "dead":
            self.start()
        else:
            self._mouse(3, event)

    def wheelEvent(self, event):
        delta = event.angleDelta()
        self.send("wheel", *self._position(event), delta.x(), delta.y(), event.modifiers().value)
        self.request_render()

    def keyPressEvent(self, event):
        if self.state != "running":
            return super().keyPressEvent(event)
        self.send("key", 0, event.key(), event.modifiers().value, event.text())
        self.request_render()

    def keyReleaseEvent(self, event):
        if self.state != "running":
            return super().keyReleaseEvent(event)
        self.send("key", 1, event.key(), event.modifiers().value, "")
        self.request_render()

    def contextMenuEvent(self, event):
        if program := self._program():
            program.ui.show_menu(event.globalPos())

    def focusNextPrevChild(self, next_child: bool) -> bool:
        return False if self.state == "running" else super().focusNextPrevChild(next_child)  # Tab goes to the program


def action_payload(data: dict[str, Any], instance_index: int) -> dict[str, Any]:
    """What a program gets with an action: instance_index is the place of its window among those the action goes to
    with "Apply for all", 0 otherwise."""
    return {**data, "instance_index": instance_index}


def deliver_control_panel(program: "FrameProgram | GpuProgram", kind: str, text: str | None):
    """An answer of a program about its control panel, on the GUI thread: the blocks ("control_panel", None
    if there is no panel) or a patch ("control_panel_patch"), both JSON."""
    try:
        value = json.loads(text) if text is not None else None
    except json.JSONDecodeError as error:
        logger.error("[%s] invalid JSON of the control panel: %s", program.extension.metadata.id, error)
        return
    program.control_panel_signal.emit("blocks" if kind == "control_panel" else "patch", value)


class FrameProgram(BaseProgram):
    """A program window whose content a WASM module draws (protocol v1, surface "frame")."""

    # To the control panel: "blocks" (a list of configs, or None) or "patch" (operations), see control_panel.py.
    control_panel_signal = Signal(str, object)

    def __init__(self, item: "Item", extension: WasmProgramExtension, **kwargs: Any):
        super().__init__(item)
        self.node = item
        self.extension = extension
        self._view = FrameView(self)
        self.ui = ProgramUi(self, self._view)
        self._view.start()

    def get_widget(self) -> QWidget:
        return self._view

    def get_state(self) -> bytes:
        return b""

    def action_event(self, action: str, data: dict[str, Any], instance_index: int):
        self._view.send("action", action, json.dumps(action_payload(data, instance_index)))
        self._view.request_render()

    def request_control_panel(self):
        """Asks for the blocks of the control panel; a starting program sends them once it runs."""
        self._view.send("control_panel")

    def node_changed_event(self, node_id: int, details: dict[str, Any] | None):
        if node_id == self.node.get_id():
            self._view.data_changed(self.node.get_node_data(), details)

    def node_written(self, data: NodeData | None, details: dict[str, Any] | None):
        """This program changed its node: in place (data None) or with new data."""
        if data is not None:
            self.node.set_data(data)
        self.node_changed_signal.emit(self.node.get_id(), details)
