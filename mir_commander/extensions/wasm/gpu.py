"""GPU programs on WASM protocol v1 (surface "gpu"): WebAssembly components drawing through wasi:webgpu.

The component runs in mir_commander_gpu_host (Rust: wasmtime + wgpu-core). Its GPU calls run on
Metal / Vulkan / DX12 and its frames go straight into the swapchain of a native view inside the
program's window: no pixel passes through the CPU. The node's bytes reach the GPU directly from its
shared memory (the mircmd:gpu/node interface); after a change the host bumps the node's version and
the program uploads it again. The control panel, context menu and dialogs work as for frame programs
(control_panel.py, program_ui.py): the component exports panel-blocks, panel-action and context-menu
and asks for the rest through mircmd:gpu/ui.
"""

import json
import logging
import queue
import sys
import threading
import weakref
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QMouseEvent, QRegion, QSurface, QWheelEvent, QWindow
from PySide6.QtWidgets import QApplication, QLabel, QMdiArea, QMdiSubWindow, QStackedLayout, QWidget
from shiboken6 import isValid

from mir_commander.extensions.wasm.program import WasmProgramExtension, action_payload, deliver_control_panel
from mir_commander.extensions.wasm.program_ui import ProgramUi
from mir_commander.node_data import NodeData
from mir_commander.sdk.base_program import BaseProgram, MessageChannel
from mir_commander.sdk.widgets import ResizableContainer

if TYPE_CHECKING:
    from mir_commander.item import Item

logger = logging.getLogger(__name__)

PLATFORM_MACOS, PLATFORM_WIN32, PLATFORM_WAYLAND, PLATFORM_X11 = 1, 2, 3, 4


class SurfaceWindow(QWindow):
    """The native surface of the program: wgpu presents into it, Qt does not paint it.

    It is a QWindow inside QWidget.createWindowContainer, not a native QWidget: a native widget makes
    Qt create native views for all its ancestors and their siblings (the MDI windows, the docks), and
    then the MDI window's masked resize overlay, a native view too, takes every click. The container
    keeps the rest of the interface alien and moves the window when its MDI window moves.

    The surface fills the MDI window up to its edges, above the window's resize border; so within
    that border it resizes the window itself, through the border's ResizableContainer.

    Being native, it lies above all the widgets of the application and Qt does not clip it. So its mask leaves
    only what is visible (_SurfaceClipper), and what falls on the rest goes to the widgets seen there."""

    def __init__(self, program: "GpuProgram"):
        super().__init__()
        self._program = weakref.ref(program)
        self._resizing = False
        self._visible: QRegion | None = None  # None: all of it
        self._forward_target: QWidget | None = None  # the widget that got a press on the hidden part
        if sys.platform == "darwin":
            self.setSurfaceType(QSurface.SurfaceType.MetalSurface)

    def surface_size(self) -> tuple[int, int]:
        dpr = self.devicePixelRatio()
        return max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr))

    def native_window(self) -> tuple[int, int, int, int, int]:
        win_id = int(self.winId())
        width, height = self.surface_size()
        if sys.platform == "darwin":
            return PLATFORM_MACOS, win_id, 0, width, height
        if sys.platform == "win32":
            return PLATFORM_WIN32, win_id, 0, width, height
        native = QGuiApplication.instance().platformNativeInterface()  # type: ignore[union-attr]
        if QGuiApplication.platformName().lower() == "wayland":
            display = int(native.nativeResourceForWindow("display", self) or 0)
            surface = int(native.nativeResourceForWindow("surface", self) or 0)
            return PLATFORM_WAYLAND, surface, display, width, height
        display = int(native.nativeResourceForWindow("connection", self) or 0)
        return PLATFORM_X11, win_id, display, width, height

    def set_visible_region(self, region: QRegion, whole: bool):
        self._visible = None if whole else region
        # An empty mask means no mask: an empty region is a point outside the window.
        self.setMask(QRegion() if whole else region if not region.isEmpty() else QRegion(-1, -1, 1, 1))

    def _forward(self, event) -> bool:
        """Passes an event on the hidden part of the surface to the widget seen there."""
        if self._resizing:
            return False
        position = event.position().toPoint()
        global_position = event.globalPosition().toPoint()
        target = self._forward_target
        if target is None:
            # a drag that began on the visible part stays with the surface
            if (
                self._visible is None
                or self._visible.contains(position)
                or event.buttons() != Qt.MouseButton.NoButton
                and event.type() != QEvent.Type.MouseButtonPress
            ):
                return False
            target = QApplication.widgetAt(global_position)
            if target is None:
                return True
        if event.type() == QEvent.Type.MouseButtonPress:
            self._forward_target = target
            _activate_mdi_window(target)
        elif event.type() == QEvent.Type.MouseButtonRelease:
            self._forward_target = None
        else:
            self.setCursor(target.cursor())
        forwarded = QMouseEvent(
            event.type(),
            QPointF(target.mapFromGlobal(global_position)),
            event.globalPosition(),
            event.button(),
            event.buttons(),
            event.modifiers(),
        )
        QApplication.sendEvent(target, forwarded)
        return True

    def _forward_wheel(self, event) -> bool:
        position = event.position().toPoint()
        if self._visible is None or self._visible.contains(position):
            return False
        global_position = event.globalPosition().toPoint()
        if (target := QApplication.widgetAt(global_position)) is not None:
            forwarded = QWheelEvent(
                QPointF(target.mapFromGlobal(global_position)),
                event.globalPosition(),
                event.pixelDelta(),
                event.angleDelta(),
                event.buttons(),
                event.modifiers(),
                event.phase(),
                event.inverted(),
            )
            QApplication.sendEvent(target, forwarded)
        return True

    def _position(self, event) -> tuple[int, int]:
        dpr = self.devicePixelRatio()
        return round(event.position().x() * dpr), round(event.position().y() * dpr)

    def _mouse(self, kind: int, event):
        if program := self._program():
            program.input("mouse", kind, *self._position(event), event.buttons().value)

    def _key(self, kind: int, event):
        # Qt's own repeat is not passed: the program knows a key is held from the press to the release
        if not event.isAutoRepeat() and (program := self._program()):
            program.input("key", kind, event.key(), event.modifiers().value)

    def _border(self) -> ResizableContainer | None:
        program = self._program()
        return program.resize_border() if program else None

    def mousePressEvent(self, event):
        if self._forward(event):
            return
        if program := self._program():
            program.activate()  # a click here does not reach the MDI window through Qt's widgets
        self.requestActivate()  # the keyboard and the shortcuts of the context menu
        border = self._border()
        position = event.globalPosition().toPoint()
        if border and event.button() == Qt.MouseButton.LeftButton and (edge := border.edge_at(position)):
            border.begin_resize(edge, position)
            self._resizing = True
            return
        self._mouse(0, event)

    def mouseMoveEvent(self, event):
        if self._forward(event):
            return
        border = self._border()
        position = event.globalPosition().toPoint()
        if self._resizing and border:
            border.resize_to(position)
            return
        edge = border.edge_at(position) if border else ""
        if edge:
            self.setCursor(ResizableContainer.cursor_for(edge))
        else:
            self.unsetCursor()
        self._mouse(1, event)

    def mouseReleaseEvent(self, event):
        if self._forward(event):
            return
        if self._resizing:
            self._resizing = False
            if border := self._border():
                border.end_resize()
            return
        self._mouse(2, event)
        if event.button() == Qt.MouseButton.RightButton and (program := self._program()):
            program.ui.show_menu(event.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, event):
        if self._forward(event):
            return
        self._mouse(3, event)

    def wheelEvent(self, event):
        if self._forward_wheel(event):
            return
        if program := self._program():
            program.input("wheel", *self._position(event), event.angleDelta().y())

    def keyPressEvent(self, event):
        self._key(0, event)

    def keyReleaseEvent(self, event):
        self._key(1, event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if program := self._program():
            program.input("key", 2, 0, 0)  # the releases of held keys will not come here

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if program := self._program():
            program.input("resize", *self.surface_size())


def _activate_mdi_window(widget: QWidget):
    """A press forwarded to a widget does not activate its MDI window by itself."""
    window: QWidget | None = widget
    while window is not None and not isinstance(window, QMdiSubWindow):
        window = window.parentWidget()
    if isinstance(window, QMdiSubWindow) and window.mdiArea() is not None:
        window.mdiArea().setActiveSubWindow(window)


class _SurfaceClipper(QObject):
    """Keeps the masks of the GPU surfaces of an MDI area up to date when its windows move, change their order,
    or the area changes. One for an area, its child."""

    _EVENTS = (
        QEvent.Type.Move,
        QEvent.Type.Resize,
        QEvent.Type.Show,
        QEvent.Type.Hide,
        QEvent.Type.ZOrderChange,
        QEvent.Type.ChildRemoved,
    )

    def __init__(self, area: QMdiArea):
        super().__init__(area)
        self._area = area
        area.viewport().installEventFilter(self)
        for window in area.subWindowList():
            window.installEventFilter(self)

    @classmethod
    def attach(cls, area: QMdiArea):
        if area.findChild(_SurfaceClipper) is None:
            cls(area)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isValid(self._area):  # the application is closing
            return False
        if event.type() == QEvent.Type.ChildAdded and isinstance(child := event.child(), QMdiSubWindow):  # type: ignore[attr-defined]
            child.installEventFilter(self)
        if event.type() in self._EVENTS or event.type() == QEvent.Type.ChildAdded:
            for window in self._area.subWindowList():
                if isinstance(program := getattr(window, "program", None), GpuProgram):
                    program.update_clip()
        return False


class _MessageLabel(QLabel):
    """Shown instead of the native view while the program starts or after it stopped."""

    def __init__(self, program: "GpuProgram"):
        super().__init__(alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        self._program = weakref.ref(program)

    def mouseDoubleClickEvent(self, event):
        if (program := self._program()) and program.state == "dead":
            program.start()


class _Bridge(QObject):
    delivered = Signal(int, str, object)


class _Worker(threading.Thread):
    """Calls into one component, in order, off the GUI thread (frames wait for vsync)."""

    def __init__(self, instance: Any, emit):
        super().__init__(daemon=True, name="wasm-gpu")
        self.instance, self.emit = instance, emit
        self.commands: queue.Queue = queue.Queue()

    def run(self):
        import mir_commander_gpu_host as host

        while (command := self.commands.get()) is not None:
            command = self._latest(command)
            name, *args = command
            try:
                if name == "set_node":
                    self.instance.set_node(*args)
                    continue
                if name == "panel_blocks":
                    self.emit("control_panel", self.instance.panel_blocks())
                elif name == "context_menu":
                    self.emit("context_menu", self.instance.context_menu())
                elif name == "frame":
                    self.emit("done", self.instance.frame())
                else:
                    getattr(self.instance, name)(*args)
            except host.GpuTrap as error:
                message, interrupted = error.args if len(error.args) == 2 else (str(error), False)
                self.instance.close()
                return self.emit("trap", (message, interrupted))
            for kind, payload in self.instance.take_ui_events():
                self.emit(kind, payload)

    def _latest(self, command: tuple) -> tuple:
        """Skips mouse moves that newer moves have made stale: a move may read back from the GPU (the atom
        under the cursor), so working through each of a fast movement would lag behind the cursor."""
        with self.commands.mutex:
            pending = self.commands.queue
            while _is_move(command) and pending and _is_move(pending[0]) and pending[0][4] == command[4]:
                command = pending.popleft()
        return command

    def send(self, *command: Any):
        self.commands.put(command)

    def stop(self):
        self.commands.put(None)


def _is_move(command: tuple | None) -> bool:
    """("mouse", 1, x, y, buttons): a move."""
    return command is not None and command[0] == "mouse" and command[1] == 1


class GpuProgram(BaseProgram):
    """A program window drawn on the GPU by a WASM component (protocol v1, surface "gpu")."""

    # To the control panel, as FrameProgram.control_panel_signal.
    control_panel_signal = Signal(str, object)

    def __init__(self, item: "Item", extension: WasmProgramExtension, **kwargs: Any):
        super().__init__(item)
        self.node = item
        self.extension = extension
        self.state = "starting"
        self._generation = 0
        self._worker: _Worker | None = None
        self._data: NodeData | None = None  # kept alive while the GPU host reads it
        self._inflight = self._pending = False
        self._bridge = _Bridge()
        self._bridge.delivered.connect(self._on_event)

        self._widget = QWidget()
        self._layout = QStackedLayout(self._widget)
        self._surface = SurfaceWindow(self)
        self._viewport = QWidget.createWindowContainer(self._surface)
        # the container moves the window with its MDI window itself: no native ancestors needed
        self._viewport.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self._viewport.setMinimumSize(QSize(80, 60))
        self.ui = ProgramUi(self, self._viewport)
        self._message = _MessageLabel(self)
        self._layout.addWidget(self._viewport)
        self._layout.addWidget(self._message)
        self._show_message(self.tr("Starting…"))
        self._widget.destroyed.connect(lambda *_: self._stop())
        QTimer.singleShot(0, self._widget, self.start)  # the native view needs a window first

    def get_widget(self) -> QWidget:
        return self._widget

    def get_title(self) -> str:
        return self._full_name()

    def _full_name(self) -> str:
        names = [self.node.text()]
        parent = self.node.parent()
        while parent is not None:
            names.append(parent.text())
            parent = parent.parent()
        return "/".join(reversed(names))

    def get_state(self) -> bytes:
        return b""

    def action_event(self, action: str, data: dict[str, Any], instance_index: int):
        self.input("panel_action", action, json.dumps(action_payload(data, instance_index)))

    def request_control_panel(self):
        if self._worker and self.state == "running":
            self._worker.send("panel_blocks")

    def node_changed_event(self, node_id: int, details: dict[str, Any] | None):
        if node_id == self.node.get_id() and self._worker:
            self._data = self.node.get_node_data()
            changes = json.dumps(details) if details is not None else None
            self._worker.send("set_node", self._data.address, self._data.size, changes)
            self.request_frame()

    # --- lifecycle --------------------------------------------------------------------------------------
    def start(self):
        import mir_commander_gpu_host as host

        self._stop()
        self._generation += 1
        gen = self._generation
        self._layout.setCurrentWidget(self._viewport)
        self._data = self.node.get_node_data()
        try:
            host.prepare_view(int(self._surface.winId()))  # AppKit: a layer for Metal (main thread)
            instance = host.GpuProgram(
                str(self.extension.wasm_path),
                self._surface.native_window(),
                self.node.get_type(),
                self._data.address,
                self._data.size,
                self._full_name(),
            )
            instance.set_device_pixel_ratio(self._surface.devicePixelRatio())
        except host.GpuTrap as error:
            self._fail(str(error.args[0] if error.args else error))
            return
        bridge = weakref.ref(self._bridge)

        def emit(kind: str, payload: Any):
            if (b := bridge()) is not None:
                b.delivered.emit(gen, kind, payload)

        self._worker = _Worker(instance, emit)
        self._worker.start()
        self.state = "running"
        self._inflight = self._pending = False
        self.input("resize", *self._surface.surface_size())
        if (window := self._mdi_window()) is not None and window.mdiArea() is not None:
            _SurfaceClipper.attach(window.mdiArea())
            self.update_clip()
        self.request_control_panel()  # a new instance: the panel shows its values
        self._worker.send("context_menu")

    def _stop(self):
        if self._worker:
            self._worker.stop()
            self._worker = None

    def _fail(self, text: str):
        self.state = "dead"
        self._stop()
        message = self.tr("The program has stopped: {}").format(text)
        logger.error("[%s] %s", self.extension.metadata.id, text)
        self.send_message_signal.emit(MessageChannel.CONSOLE, f"{self.extension.metadata.name}: {text}")
        self._show_message(message + "\n\n" + self.tr("Double-click to restart the program."))

    def _show_message(self, text: str):
        self._message.setText(text)
        self._layout.setCurrentWidget(self._message)

    def _on_event(self, gen: int, kind: str, payload: Any):
        if gen != self._generation:
            return
        if kind == "done":
            self._inflight = False
            if self._pending or payload:  # payload: the program wants the next frame by itself (a held key)
                QTimer.singleShot(0 if self._pending else payload, self._widget, self.request_frame)
        elif kind in ("control_panel", "control_panel_patch"):
            deliver_control_panel(self, kind, payload)
        elif kind == "notify":
            channel = MessageChannel.STATUS if payload[0] == 1 else MessageChannel.CONSOLE
            self.send_message_signal.emit(channel, payload[1])
        elif kind in ("context_menu", "dialog", "dialog_patch", "message_box", "save_image"):
            self.ui.handle(kind, payload)
        elif kind == "trap":
            text, interrupted = payload
            self._fail(self.tr("ran too long and was interrupted") if interrupted else text)

    def _mdi_window(self) -> QMdiSubWindow | None:
        window = self._widget.parentWidget()
        while window is not None and not isinstance(window, QMdiSubWindow):
            window = window.parentWidget()
        return window

    def activate(self):
        if (window := self._mdi_window()) is not None and window.mdiArea() is not None:
            window.mdiArea().setActiveSubWindow(window)

    def update_clip(self):
        """Leaves visible the part of the surface inside the MDI area and not under the windows above this one."""
        window = self._mdi_window()
        area = window.mdiArea() if window is not None else None
        if window is None or area is None:
            return
        viewport = area.viewport()
        origin = self._viewport.mapTo(viewport, QPoint(0, 0))
        surface = QRect(origin, self._viewport.size())
        region = QRegion(surface & viewport.rect())
        above = False
        for other in area.subWindowList(QMdiArea.WindowOrder.StackingOrder):
            if above and other.isVisible():
                region -= QRegion(other.geometry())
            above = above or other is window
        self._surface.set_visible_region(region.translated(-origin), region == QRegion(surface))

    def resize_border(self) -> ResizableContainer | None:
        """The resize border of the MDI window, if the window has one."""
        window = self._mdi_window()
        return window.findChild(ResizableContainer) if window is not None else None

    # --- frames and input -------------------------------------------------------------------------------
    def input(self, name: str, *args: Any):
        if self._worker and self.state == "running":
            self._worker.send(name, *args)
            self.request_frame()

    def request_frame(self):
        if not self._worker or self.state != "running":
            return
        if self._inflight:
            self._pending = True
            return
        self._inflight, self._pending = True, False
        self._worker.send("frame")
