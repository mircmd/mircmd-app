from typing import ClassVar, Literal

from pydantic import Field
from PySide6.QtWidgets import QComboBox, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ValueWidget


class ComboBox(ValueWidget[QComboBox]):
    type: Literal["combo_box"]
    items: list[str] = Field(..., min_length=1)
    current: str

    on_change: str = ""

    value_prop: ClassVar[str | None] = "current"

    def create(self, parent: QWidget | None) -> QComboBox:
        widget = QComboBox(parent=parent)
        widget.currentTextChanged.connect(self.changed)
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "items" in changed and [widget.itemText(i) for i in range(widget.count())] != self.items:
            widget.clear()
            widget.addItems(self.items)
        if changed & {"items", "current"}:
            widget.setCurrentText(self.current)

    def read(self) -> str:
        return self.widget.currentText()
