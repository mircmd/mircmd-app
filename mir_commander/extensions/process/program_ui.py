"""What a program shows through the host besides its window and control panel: the context menu, dialogs,
message boxes, and images it saves. All of it runs on the GUI thread; the programs only describe it (sdk/ui_dsl)."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColorSpace, QImage, QImageWriter
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from mir_commander.sdk.base_program import MessageChannel
from mir_commander.sdk.ui_dsl.dialog import Dialog, show_message_box
from mir_commander.sdk.ui_dsl.menu import build_menu, discard_menu

logger = logging.getLogger(__name__)


class _Program(Protocol):
    send_message_signal: Any

    @property
    def package(self) -> Any: ...

    def action_event(self, action: str, data: dict[str, Any], instance_index: int) -> None: ...


class ProgramUi:
    def __init__(self, program: _Program, widget: QWidget):
        """widget: what the menu, its shortcuts and the dialogs belong to, the program's view in its window."""
        self._program = program
        self._widget = widget
        self._menu: QMenu | None = None
        self._dialog: Dialog | None = None

    @property
    def _id(self) -> str:
        return self._program.package.metadata.id

    def _emit(self, action: str, payload: dict[str, Any]):
        self._program.action_event(action, payload, 0)

    def handle(self, kind: str, description: Any):
        """A message of the program: "context_menu" (the items or None), "dialog", "dialog_patch", "message_box"."""
        try:
            if kind == "context_menu":
                self._set_menu(description)
            elif kind == "dialog":
                self._show_dialog(description)
            elif kind == "dialog_patch":
                # a late patch of a dialog the user has just closed changes nothing
                if self._dialog is not None:
                    self._dialog.patch(description)
            elif kind == "message_box":
                show_message_box(description, self._widget.window())
        except ValueError as error:  # a description that does not validate
            logger.error("[%s] invalid %s: %s", self._id, kind, error)

    # --- the context menu -------------------------------------------------------------------------------
    def _set_menu(self, description: Any):
        if self._menu is not None:
            discard_menu(self._menu, self._widget)
            self._menu = None
        if description is not None:
            self._menu = build_menu(description, self._emit, self._widget)

    def show_menu(self, position: QPoint):
        if self._menu is not None:
            self._menu.popup(position)

    # --- dialogs ----------------------------------------------------------------------------------------
    def _show_dialog(self, description: Any):
        dialog = Dialog(description, self._program.package.root, self._emit, self._widget.window())
        if self._dialog is not None:
            self._dialog.close()
        self._dialog = dialog
        dialog.finished.connect(lambda: self._dialog_finished(dialog))
        dialog.show()

    def _dialog_finished(self, dialog: Dialog):
        if self._dialog is dialog:
            self._dialog = None
        dialog.deleteLater()

    # --- images -----------------------------------------------------------------------------------------
    def save_image(
        self,
        path: str,
        width: int,
        height: int,
        rgba: bytes,
        saved: Callable[[bool], None],
        failed: Callable[[str], None],
    ):
        """Writes the image, asking the user first if the file exists: saved(True) when it is written, saved(False)
        when the user declines, failed(error) when it cannot be written."""

        def write():
            if (error := self._write_image(path, width, height, rgba)) is None:
                saved(True)
            else:
                failed(error)

        if not Path(path).exists():
            write()
            return
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "Save image",
            f"The file already exists:\n{path}\nDo you want to overwrite it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            self._widget.window(),
        )
        yes = box.button(QMessageBox.StandardButton.Yes)

        def finished():
            overwrite = box.clickedButton() is yes
            box.deleteLater()
            if overwrite:
                write()
            else:
                saved(False)

        box.finished.connect(finished)
        box.setWindowModality(Qt.WindowModality.ApplicationModal)
        box.show()

    def _write_image(self, path: str, width: int, height: int, rgba: bytes) -> str | None:
        """Writes the image; the error, or None. The error goes to the console: the program tells the user."""
        image = QImage(rgba, width, height, width * 4, QImage.Format.Format_RGBA8888)
        image.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
        writer = QImageWriter(path)
        name = self._program.package.metadata.name
        if writer.write(image):
            self._program.send_message_signal.emit(MessageChannel.CONSOLE, f"{name}: {path} saved successfully")
            self._program.send_message_signal.emit(MessageChannel.STATUS, "Image saved")
            return None
        error = writer.errorString()
        logger.error("[%s] cannot save the image %s: %s", self._id, path, error)
        self._program.send_message_signal.emit(MessageChannel.CONSOLE, f"{name}: error saving image {path}: {error}")
        return error
