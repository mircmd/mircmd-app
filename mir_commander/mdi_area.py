import logging
from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, cast

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QResizeEvent, QStandardItem, QWindowStateChangeEvent
from PySide6.QtWidgets import QApplication, QMdiArea, QMdiSubWindow, QMessageBox, QVBoxLayout, QWidget

from mir_commander.docks.program_control_panel import ProgramControlPanelDock
from mir_commander.errors import ProgramError
from mir_commander.sdk.base_program import MessageChannel
from mir_commander.sdk.widgets import MdiSubWindowBody, MdiSubWindowTitleBar, ResizableContainer

if TYPE_CHECKING:
    from mir_commander.application import Application
    from mir_commander.project_window import ProjectWindow


logger = logging.getLogger(__name__)


class _MdiProgramWindow(QMdiSubWindow):
    _id_counter = 0

    _opened_programs: ClassVar[defaultdict[str, int]] = defaultdict(int)

    def __init__(
        self,
        program_id: str,
        item: QStandardItem,
        program_control_panel_dock: None | ProgramControlPanelDock,
        parent: QWidget,
        kwargs: dict[str, Any],
    ):
        _MdiProgramWindow._id_counter += 1
        self._id = _MdiProgramWindow._id_counter

        self._program_id = program_id

        self.program = (
            cast("Application", QApplication.instance())
            .program.get_program(program_id)
            .program_cls(item=item, **kwargs)
        )
        self.program_control_panel_dock = program_control_panel_dock

        super().__init__(parent=parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)

        self._last_normal_size = QSize(0, 0)

        self._custom_title_bar = MdiSubWindowTitleBar(self)
        self._custom_title_bar.set_icon(self.program.get_icon())
        self._custom_title_bar.set_title(self.program.get_title())

        self._custom_body = MdiSubWindowBody(widget=self.program.get_widget(), parent=self)

        self._container = QWidget(self)
        self._container.setMouseTracking(True)
        container_layout = QVBoxLayout(self._container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)
        container_layout.addWidget(self._custom_title_bar)
        container_layout.addWidget(self._custom_body)

        self._resizable_container = ResizableContainer(parent=self)

        min_width = 50
        min_height = 50
        width = 300
        height = 300

        self.setWidget(self._container)
        self.setWindowTitle(self.program.get_title())
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumSize(min_width, min_height + self._custom_title_bar.size().height())
        self.resize(width, height + self._custom_title_bar.size().height())

        self.windowStateChanged.connect(self._window_state_changed_handler)

        _MdiProgramWindow._opened_programs[self._program_id] += 1
        if _MdiProgramWindow._opened_programs[self._program_id] == 1 and program_control_panel_dock is not None:
            program_control_panel_dock.restore_visibility()
            program_control_panel_dock.toggleViewAction().setVisible(True)

    def _window_state_changed_handler(self, old_state: Qt.WindowState, new_state: Qt.WindowState):
        if new_state == Qt.WindowState.WindowActive:
            self._custom_title_bar.set_active(True)
        elif new_state == Qt.WindowState.WindowNoState:
            self._custom_title_bar.set_active(False)

        if new_state & Qt.WindowState.WindowMinimized:
            self.resize(230, self._custom_title_bar.size().height())
            self._custom_body.setVisible(False)
        elif old_state & Qt.WindowState.WindowMinimized:
            self._custom_body.setVisible(True)

            min_width = 50
            min_height = 50

            self.setMinimumSize(min_width, min_height)
            self.resize(self._last_normal_size)

        self._custom_title_bar.update_state(new_state)

        if self.program_control_panel_dock is not None and new_state == Qt.WindowState.WindowActive:
            self.program_control_panel_dock.control_panel.program_activated(self.program)

    @property
    def id(self) -> int:
        return self._id

    @property
    def program_id(self) -> str:
        return self._program_id

    def update_title(self):
        self.setWindowTitle(self.program.get_title())
        self._custom_title_bar.set_icon(self.program.get_icon())
        self._custom_title_bar.set_title(self.program.get_title())

    def changeEvent(self, event: QEvent):
        super().changeEvent(event)
        if isinstance(event, QWindowStateChangeEvent) and self.isMinimized():
            # NOTE: to prevent
            # "QWidget::setMinimumSize: (/_MdiProgramWindow) Negative sizes (-1,-1) are not possible" error
            self.setMinimumSize(0, 0)

    def resizeEvent(self, event: QResizeEvent):
        self._resizable_container.resize(event.size().width(), event.size().height())
        self._custom_body.resize(event.size().width(), event.size().height() - self._custom_title_bar.size().height())
        super().resizeEvent(event)

    def closeEvent(self, event: QCloseEvent):
        if self.isMaximized():
            self.showNormal()

        self.program.close_event()

        _MdiProgramWindow._opened_programs[self._program_id] -= 1
        if self.program_control_panel_dock is not None and _MdiProgramWindow._opened_programs[self._program_id] == 0:
            self.program_control_panel_dock.hide()
            self.program_control_panel_dock.toggleViewAction().setVisible(False)
        super().closeEvent(event)

    def showMinimized(self):
        if not self.isMaximized():
            self._last_normal_size = self.size()
        super().showMinimized()

    def showMaximized(self):
        if not self.isMinimized():
            self._last_normal_size = self.size()
        super().showMaximized()

    def __repr__(self) -> str:
        return f"MdiProgramWindow(id={self._id}, program_id={self._program_id}, title={self.windowTitle()})"


class SubWindowListFn(Protocol):
    def __call__(self, /, order: QMdiArea.WindowOrder = ...) -> list[_MdiProgramWindow]: ...


class MdiArea(QMdiArea):
    program_send_message_signal = Signal(MessageChannel, str)
    subWindowList: SubWindowListFn  # type: ignore[assignment]
    currentSubWindow: Callable[[], _MdiProgramWindow]

    def __init__(self, project_window: "ProjectWindow", *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._project_window = project_window

        self.setBackground(QBrush(QColor("#bbbbbb")))
        self.setActivationOrder(QMdiArea.WindowOrder.ActivationHistoryOrder)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def _node_changed_handler(self, node_id: int, window_id: int, details: dict[str, Any] | None):
        for window in self.subWindowList():
            if window.id != window_id:
                window.program.node_changed_event(node_id, details)

    def _update_control_panel_handler(self, window: _MdiProgramWindow):
        w = self.currentSubWindow()
        # TODO: why do we need to check if w is not None and w.id == window.id?
        if window.program_control_panel_dock is not None and w is not None and w.id == window.id:
            window.program_control_panel_dock.control_panel.program_activated(window.program)

    def open_program(self, item: QStandardItem, program_id: str, kwargs: dict[str, Any]):
        for window in self.subWindowList():
            # checking if program for this item already opened
            if window.program_id == program_id and window.program.item == item:
                self.setActiveSubWindow(window)
                window.show()
                return

        error_title = None
        error_message = None

        try:
            program_control_panel_dock = self._project_window.add_program_control_panel(program_id)
            window = _MdiProgramWindow(
                program_id=program_id,
                item=item,
                program_control_panel_dock=program_control_panel_dock,
                parent=self,
                kwargs=kwargs,
            )
            self.addSubWindow(window)
            window.program.node_changed_signal.connect(
                lambda node_id, details: self._node_changed_handler(node_id, window.id, details)
            )
            window.program.send_message_signal.connect(self.program_send_message_signal.emit)
            window.program.update_control_panel_signal.connect(lambda: self._update_control_panel_handler(window))
            window.program.update_window_title_signal.connect(lambda _title: window.update_title())
            window.show()
        except ProgramError as e:
            logger.error("Failed to open program `%s`: %s", program_id, e)
            error_title = "Program Error"
            error_message = f"Failed to open program '{program_id}':\n{e!s}"
        # except Exception as e:
        #     logger.error("Failed to open program `%s`: %s", program_id, e)
        #     error_title = "Unexpected Error"
        #     error_message = f"Failed to open program '{program_id}':\n{str(e)}"

        if error_title and error_message:
            error_dialog = QMessageBox(self)
            error_dialog.setIcon(QMessageBox.Icon.Critical)
            error_dialog.setWindowTitle(error_title)
            error_dialog.setText(error_title)
            error_dialog.setInformativeText(error_message)
            error_dialog.show()

    def nodes_inserted(self, parent: QStandardItem, row: int, item: QStandardItem):
        """Nodes were added to the project: programs that show the parent get them."""
        for window in self.subWindowList():
            window.program.nodes_inserted_event(parent, row, item)

    def update_program_event(self, program_id: str, apply_for_all: bool, key: str, data: dict[str, Any]):
        if apply_for_all is False:
            # NOTE: at this point subWindowList has unsorted windows, so use currentSubWindow() to get the active window
            if (w := self.currentSubWindow()) is not None and w.program_id == program_id:
                w.program.action_event(key, data, 0)
        else:
            # instance_index: the place of the window among the windows of this program, the active one first
            windows = reversed(self.subWindowList(QMdiArea.WindowOrder.ActivationHistoryOrder))
            for i, window in enumerate(w for w in windows if w.program_id == program_id):
                window.program.action_event(key, data, i)
