from typing import Any, Literal

from pydantic import Field
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSlider, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ORIENTATION, ActionName, Orientation, ValueWidget


class Slider(ValueWidget[QSlider]):
    """A slider for a value with `decimals` digits after the point: a position for each such step."""

    type: Literal["slider"]
    orientation: Orientation
    min_value: float
    max_value: float
    value: float
    step: float = Field(default=1)
    # Digits after the point the value has: 2 lets the handle stop at 0.01.
    decimals: int = Field(default=0, ge=0, le=6)
    # Send on_change while the handle is dragged, not only when it is released. Bindings follow it in any case.
    while_dragging: bool = False
    # Marks below the slider, every so many of the value; 0: none.
    tick_interval: float = Field(default=0, ge=0)

    on_change: ActionName = ""

    def create(self, parent: QWidget | None) -> QSlider:
        widget = QSlider(parent=parent)
        widget.valueChanged.connect(lambda position: self.changed(self._value(position)))
        widget.sliderMoved.connect(self._moved)
        return widget

    def _moved(self):
        # Otherwise valueChanged comes only when the handle is released.
        if not self.while_dragging:
            self.context.bindings.propagate(self.id)

    @property
    def _scale(self) -> int:
        return 10**self.decimals

    def _position(self, value: float) -> int:
        return round(value * self._scale)

    def _value(self, position: int) -> float:
        return position if self.decimals == 0 else position / self._scale

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "orientation" in changed:
            widget.setOrientation(ORIENTATION.get(self.orientation, Qt.Orientation.Horizontal))
        # The range before the value, otherwise Qt clamps the value to the old range.
        if changed & {"min_value", "max_value", "decimals"}:
            widget.setRange(self._position(self.min_value), self._position(self.max_value))
        if changed & {"value", "decimals"}:
            widget.setValue(self._position(self.value))
        if changed & {"step", "decimals"}:
            widget.setSingleStep(max(1, self._position(self.step)))
        if "while_dragging" in changed:
            widget.setTracking(self.while_dragging)
        if changed & {"tick_interval", "decimals"}:
            widget.setTickInterval(self._position(self.tick_interval))
            ticks = QSlider.TickPosition.TicksBelow if self.tick_interval else QSlider.TickPosition.NoTicks
            widget.setTickPosition(ticks)

    def read(self) -> float:
        # The position, not the value: the value stays behind while the handle is dragged, unless while_dragging.
        return self._value(self.widget.sliderPosition())

    def display_text(self) -> str:
        return f"{self.read():.{self.decimals}f}"

    def follow(self, value: Any):
        super().follow(float(value))
