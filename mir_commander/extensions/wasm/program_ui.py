"""What a WASM program shows through the host besides its window and control panel: the context menu, dialogs,
message boxes, and images it saves. All of it runs on the GUI thread; the programs only describe it (sdk/ui_dsl)."""

import json
import logging
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColorSpace, QImage, QImageWriter
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from mir_commander.sdk.base_program import MessageChannel
from mir_commander.sdk.ui_dsl.dialog import Dialog, show_message_box
from mir_commander.sdk.ui_dsl.menu import build_menu

logger = logging.getLogger(__name__)


class _Program(Protocol):
    extension: Any
    send_message_signal: Any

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
        return self._program.extension.metadata.id

    def _emit(self, action: str, payload: dict[str, Any]):
        self._program.action_event(action, payload, 0)

    def handle(self, kind: str, payload: Any):
        """An event of the program's worker, on the GUI thread."""
        try:
            if kind == "context_menu":
                self._set_menu(json.loads(payload) if payload else None)
            elif kind == "dialog":
                self._show_dialog(json.loads(payload))
            elif kind == "dialog_patch":
                # a late patch of a dialog the user has just closed changes nothing
                if self._dialog is not None:
                    self._dialog.patch(json.loads(payload))
            elif kind == "message_box":
                show_message_box(json.loads(payload), self._widget.window())
            elif kind == "save_image":
                self._save_image(*payload)
        except ValueError as error:  # invalid JSON, or a description that does not validate
            logger.error("[%s] invalid %s: %s", self._id, kind, error)

    # --- the context menu -------------------------------------------------------------------------------
    def _set_menu(self, description: Any):
        if self._menu is not None:
            self._menu.deleteLater()
            self._menu = None
        if description is not None:
            self._menu = build_menu(description, self._emit, self._widget)

    def show_menu(self, position: QPoint):
        if self._menu is not None:
            self._menu.popup(position)

    # --- dialogs ----------------------------------------------------------------------------------------
    def _show_dialog(self, description: Any):
        dialog = Dialog(description, self._program.extension.root, self._emit, self._widget.window())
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
    def _save_image(self, path: str, width: int, height: int, rgba: bytes):
        if not self._program.extension.can_save_images:
            logger.error("[%s] saves an image without the image.save capability", self._id)
            return
        if not Path(path).exists():
            self._write_image(path, width, height, rgba)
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
            if box.clickedButton() is yes:
                self._write_image(path, width, height, rgba)
            box.deleteLater()

        box.finished.connect(finished)
        box.setWindowModality(Qt.WindowModality.ApplicationModal)
        box.show()

    def _write_image(self, path: str, width: int, height: int, rgba: bytes):
        image = QImage(rgba, width, height, width * 4, QImage.Format.Format_RGBA8888)
        image.setColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
        writer = QImageWriter(path)
        name = self._program.extension.metadata.name
        if writer.write(image):
            self._program.send_message_signal.emit(MessageChannel.CONSOLE, f"{name}: {path} saved successfully")
            self._program.send_message_signal.emit(MessageChannel.STATUS, "Image saved")
            return
        logger.error("[%s] cannot save the image %s: %s", self._id, path, writer.errorString())
        self._program.send_message_signal.emit(MessageChannel.CONSOLE, f"{name}: error saving image {path}")
        show_message_box(
            {
                "icon": "critical",
                "title": "Save image",
                "text": f"Could not save image:\n{path}\n{writer.errorString()}",
            },
            self._widget.window(),
        )
