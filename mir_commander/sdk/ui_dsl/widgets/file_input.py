from pathlib import Path
from typing import ClassVar, Literal

from pydantic import PrivateAttr
from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QImageWriter
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QLineEdit, QPushButton, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ActionName, ValueWidget


class FileInput(ValueWidget[QWidget]):
    """A path to save an image to: a field and a button that opens the file dialog of the host.

    A relative path is shown relative to the current directory.
    """

    type: Literal["file_input"]
    text: str
    button_text: str = "Browse..."
    title: str = "Choose file"

    on_change: ActionName = ""

    value_prop: ClassVar[str | None] = "text"

    _edit: QLineEdit | None = PrivateAttr(default=None)
    _button: QPushButton | None = PrivateAttr(default=None)

    def create(self, parent: QWidget | None) -> QWidget:
        widget = QWidget(parent=parent)
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        self._edit = QLineEdit()
        self._edit.textEdited.connect(self.changed)
        self._button = QPushButton()
        self._button.clicked.connect(self._browse)
        layout.addWidget(self._edit, 1)
        layout.addWidget(self._button)
        return widget

    def _browse(self):
        assert self._edit is not None
        dialog = QFileDialog(self.widget, self.title, self._edit.text())
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setMimeTypeFilters([bytes(mime.data()).decode() for mime in QImageWriter.supportedMimeTypes()])
        dialog.selectMimeTypeFilter("image/png")
        dialog.setDefaultSuffix("png")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            path = dialog.selectedFiles()[0]
            self._edit.setText(path)
            self.changed(path)

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        assert self._edit is not None and self._button is not None
        if "text" in changed:
            with QSignalBlocker(self._edit):
                self._edit.setText(str(Path.cwd() / self.text))
        if "button_text" in changed:
            self._button.setText(self.button_text)

    def read(self) -> str:
        assert self._edit is not None
        return self._edit.text()
