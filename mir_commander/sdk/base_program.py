from enum import Enum
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QIcon, QStandardItem
from PySide6.QtWidgets import QApplication, QWidget

if TYPE_CHECKING:
    from mir_commander.application import Application
    from mir_commander.item import Item


class MessageChannel(Enum):
    CONSOLE = "console"
    STATUS = "status"


class BaseProgram(QObject):
    send_message_signal = Signal(MessageChannel, str)
    # Node id and change details: a JSON object defined by the program that changed the node, or None.
    node_changed_signal = Signal(int, object)
    update_control_panel_signal = Signal()
    update_window_title_signal = Signal(str)

    def __init__(self, item: "Item"):
        super().__init__()
        self.item = item

    @staticmethod
    def get_supported_node_types() -> list[str]:
        raise NotImplementedError

    def get_title(self) -> str:
        return self.item.text()

    def get_icon(self) -> QIcon:
        if icon_path := cast("Application", QApplication.instance()).icons.get_icon_path(self.item.get_type()):
            return QIcon(str(icon_path))
        return QIcon(":/core/icons/unknown_node_type.png")

    def get_config(self) -> bytes:
        raise NotImplementedError

    def set_config(self, data: bytes) -> None:
        raise NotImplementedError

    def get_widget(self) -> QWidget:
        raise NotImplementedError

    def get_state(self) -> bytes:
        raise NotImplementedError

    def node_changed_event(self, node_id: int, details: dict[str, Any] | None) -> None:
        raise NotImplementedError

    def nodes_inserted_event(self, parent: QStandardItem, row: int, item: QStandardItem) -> None:
        """A node was added to the project, e.g. a file was imported into a node."""

    def close_event(self) -> None:
        """The window of the program is closing."""

    def action_event(self, action: str, data: dict[str, Any], instance_index: int) -> None:
        raise NotImplementedError


class BaseControlPanel(QObject):
    program_action_signal = Signal(str, dict)

    def get_widget(self) -> QWidget:
        raise NotImplementedError

    def allows_apply_for_all(self) -> bool:
        raise NotImplementedError

    def update_event(self, program_state: bytes) -> None:
        raise NotImplementedError

    def program_activated(self, program: BaseProgram) -> None:
        """Called when a window of the program becomes active."""
        self.update_event(program.get_state())
