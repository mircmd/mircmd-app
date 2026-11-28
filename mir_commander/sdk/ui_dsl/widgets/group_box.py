from typing import TYPE_CHECKING, Literal

from pydantic import Field
from PySide6.QtWidgets import QGroupBox, QVBoxLayout, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import Layout, UiItem, Widget

if TYPE_CHECKING:
    from mir_commander.sdk.ui_dsl.schema import ITEMS


class GroupBox(Widget[QGroupBox]):
    """A frame with a title around one item, usually a layout."""

    type: Literal["group_box"]
    title: str = ""
    item: "ITEMS" = Field(..., discriminator="type")

    def create(self, parent: QWidget | None) -> QGroupBox:
        widget = QGroupBox(parent=parent)
        if isinstance(self.item, Layout):
            if layout := self.item.build(self.context, widget):
                widget.setLayout(layout)
        else:
            layout = QVBoxLayout(widget)
            layout.addWidget(self.item.build(self.context, widget))
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        if "title" in changed:
            self.widget.setTitle(self.title)

    def children(self) -> list[UiItem]:
        return [self.item]
