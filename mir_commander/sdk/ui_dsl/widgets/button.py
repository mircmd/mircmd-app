from typing import Literal

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ActionName, Widget

HOST_ICON = "host:"


class Button(Widget[QPushButton]):
    type: Literal["button"]
    text: str = ""
    # A path in the extension's package, or an icon of the host: "host:eye" (docs/extensions/README.md).
    icon: str = ""
    # Without a border, e.g. an icon in a row of a tree.
    flat: bool = False

    on_click: ActionName = ""

    def create(self, parent: QWidget | None) -> QPushButton:
        widget = QPushButton(parent=parent)
        widget.clicked.connect(lambda: self.emit(self.on_click, {}))
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "text" in changed:
            widget.setText(self.text)
        if "icon" in changed:
            widget.setIcon(QIcon(self._icon_path()) if self.icon else QIcon())
        if "flat" in changed:
            widget.setStyleSheet("QPushButton { border: none; }" if self.flat else "")

    def _icon_path(self) -> str:
        if self.icon.startswith(HOST_ICON):
            return f":/core/icons/{self.icon.removeprefix(HOST_ICON)}.png"
        return str(self.context.extension_path / self.icon)
