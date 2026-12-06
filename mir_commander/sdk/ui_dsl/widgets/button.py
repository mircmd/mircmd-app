from typing import Literal

from pydantic import field_validator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QPushButton, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ActionName, Widget

HOST_ICON = "host:"
# The icons of the host an extension may name, frozen in protocol 1 (docs/extensions/README.md): ":/core/icons/<name>.png".
HOST_ICONS = frozenset({"eye", "square", "delete", "cross", "settings", "more", "arrow-down", "arrow-right"})


class Button(Widget[QPushButton]):
    type: Literal["button"]
    text: str = ""
    # A path in the extension's package, or an icon of the host: "host:eye" (docs/extensions/README.md).
    icon: str = ""
    # Without a border, e.g. an icon in a row of a tree.
    flat: bool = False

    on_click: ActionName = ""

    @field_validator("icon")
    @classmethod
    def _known_host_icon(cls, icon: str) -> str:
        if icon.startswith(HOST_ICON) and icon.removeprefix(HOST_ICON) not in HOST_ICONS:
            raise ValueError(f"the host has no icon {icon!r}; it has {', '.join(sorted(HOST_ICONS))}")
        return icon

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
