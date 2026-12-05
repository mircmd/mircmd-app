from typing import ClassVar, Literal, Self

from pydantic import Field, model_validator
from PySide6.QtWidgets import QComboBox, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ActionName, StrictModel, ValueWidget


class ComboItem(StrictModel):
    value: str  # what the program gets: it stays the same when the text is translated
    text: str  # what the user sees


class ComboBox(ValueWidget[QComboBox]):
    type: Literal["combo_box"]
    items: list[ComboItem] = Field(..., min_length=1)
    # The value of the chosen item.
    current: str

    on_change: ActionName = ""

    value_prop: ClassVar[str | None] = "current"

    @model_validator(mode="after")
    def _check_values(self) -> Self:
        values = [item.value for item in self.items]
        if len(set(values)) != len(values):
            raise ValueError(f"{self.id!r}: the values of the items repeat")
        if self.current not in values and "current" not in self.bind:  # a bound current comes after the build
            raise ValueError(f"{self.id!r}: {self.current!r} is not the value of an item")
        return self

    def create(self, parent: QWidget | None) -> QComboBox:
        widget = QComboBox(parent=parent)
        widget.currentIndexChanged.connect(lambda _index: self.changed(self.read()))
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        shown = [(widget.itemData(i), widget.itemText(i)) for i in range(widget.count())]
        if "items" in changed and shown != [(item.value, item.text) for item in self.items]:
            widget.clear()
            for item in self.items:
                widget.addItem(item.text, item.value)
        if changed & {"items", "current"}:
            widget.setCurrentIndex(widget.findData(self.current))

    def read(self) -> str:
        return widget.currentData() if (widget := self.widget).currentIndex() >= 0 else ""

    def display_text(self) -> str:
        return self.widget.currentText()
