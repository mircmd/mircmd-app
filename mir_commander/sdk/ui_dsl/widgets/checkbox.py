from enum import Enum
from typing import Any, ClassVar, Literal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ActionName, ValueWidget


class CheckState(Enum):
    Unchecked = "unchecked"
    PartiallyChecked = "partially_checked"
    Checked = "checked"


CHECK_STATE = {
    CheckState.Unchecked: Qt.CheckState.Unchecked,
    CheckState.PartiallyChecked: Qt.CheckState.PartiallyChecked,
    CheckState.Checked: Qt.CheckState.Checked,
}

_FROM_QT_CHECK_STATE = {qt_state: state for state, qt_state in CHECK_STATE.items()}


class Checkbox(ValueWidget[QCheckBox]):
    type: Literal["checkbox"]
    state: CheckState
    text: str = ""

    on_change: ActionName = ""

    value_prop: ClassVar[str | None] = "state"

    def create(self, parent: QWidget | None) -> QCheckBox:
        widget = QCheckBox(parent=parent)
        widget.checkStateChanged.connect(lambda state: self.changed(_FROM_QT_CHECK_STATE[state].value))
        return widget

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "state" in changed:
            widget.setCheckState(CHECK_STATE[self.state])
        if "text" in changed:
            widget.setText(self.text)

    def read(self) -> str:
        return _FROM_QT_CHECK_STATE[self.widget.checkState()].value

    def remember(self, value: Any):
        super().remember(CheckState(value))

    def follow(self, value: Any):
        super().follow(CheckState(value))
