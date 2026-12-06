"""Dialogs described by extensions: a view of ui_dsl with a title and buttons, a QDialog of the host.

The events of the widgets go out while the dialog is open. A button closes the dialog and
sends "<dialog id>:<button>" with the values of the widgets in `collect`; closing the window counts as "cancel".
A dialog does not wait: the extension goes on working. It is a window of its own, which the user can move away
from the program's window; the rest of the application is blocked meanwhile, as with QDialog.exec().
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QMessageBox, QVBoxLayout, QWidget

from mir_commander.sdk.ui_dsl.builder import Builder
from mir_commander.sdk.ui_dsl.schema import Root
from mir_commander.sdk.ui_dsl.widgets.base import Id, Layout, StrictModel

_BUTTONS = {
    "ok": QDialogButtonBox.StandardButton.Ok,
    "cancel": QDialogButtonBox.StandardButton.Cancel,
    "save": QDialogButtonBox.StandardButton.Save,
    "close": QDialogButtonBox.StandardButton.Close,
    "yes": QDialogButtonBox.StandardButton.Yes,
    "no": QDialogButtonBox.StandardButton.No,
}


class DialogConfig(Root):
    id: Id
    title: str = ""
    buttons: list[Literal["ok", "cancel", "save", "close", "yes", "no"]] = Field(..., min_length=1)
    collect: list[str] = Field(default=[])


class Dialog(QDialog):
    def __init__(
        self, description: Any, extension_path: Path, emit: Callable[[str, dict[str, Any]], None], parent: QWidget
    ):
        """description: parsed JSON; raises ValueError if it is invalid."""
        super().__init__(parent)
        self._config = DialogConfig.model_validate(description)
        self._emit = emit
        self._finished = False
        self._builder = Builder(extension_path, emit)
        self.setWindowTitle(self._config.title)
        # Window modality makes a sheet on macOS, attached to the parent and not movable.
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        view = self._builder.build(self._config)
        # The view lies right in the dialog's margins.
        if isinstance(self._config.item, Layout) and (view_layout := view.layout()) is not None:
            view_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)
        box = QDialogButtonBox()
        for name in self._config.buttons:
            box.addButton(_BUTTONS[name]).clicked.connect(lambda _=False, name=name: self._finish(name))
        layout.addWidget(box)

    def _finish(self, button: str):
        if self._finished:
            return
        self._finished = True
        self._emit(f"{self._config.id}:{button}", self._builder.read(self._config.collect))
        self.accept()

    def reject(self):
        self._finish("cancel")
        super().reject()

    def patch(self, ops: Any) -> None:
        """Changes the widgets of the open dialog, see Builder.patch; raises PatchError."""
        self._builder.patch(ops)


_ICONS = {
    "information": QMessageBox.Icon.Information,
    "warning": QMessageBox.Icon.Warning,
    "critical": QMessageBox.Icon.Critical,
}


class MessageBoxConfig(StrictModel):
    icon: Literal["information", "warning", "critical"] | None = None
    title: str = ""
    text: str


def show_message_box(description: Any, parent: QWidget) -> QMessageBox:
    """{"icon": "critical", "title": ..., "text": ...}; raises ValueError for another description. Does not wait,
    like a dialog."""
    config = MessageBoxConfig.model_validate(description)
    icon = _ICONS[config.icon] if config.icon is not None else QMessageBox.Icon.NoIcon
    box = QMessageBox(icon, config.title, config.text, QMessageBox.StandardButton.Ok, parent)
    box.setWindowModality(Qt.WindowModality.ApplicationModal)
    box.show()
    return box
