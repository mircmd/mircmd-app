from math import ceil, log10
from typing import Any, Literal

from pydantic import Field
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSlider, QWidget

from mir_commander.sdk.ui_dsl.widgets.base import ORIENTATION, Orientation, ValueWidget


class Slider(ValueWidget[QSlider]):
    """A slider; its positions are integers, its values are positions divided by factor."""

    type: Literal["slider"]
    orientation: Orientation
    min_value: float
    max_value: float
    value: float
    step: float = Field(default=1)
    # Positions per unit of the value.
    factor: int = Field(default=1, gt=0)
    # Send on_change while the handle is dragged, not only when it is released. Bindings follow it in any case.
    tracking: bool = False
    # Marks below the slider, every so many of the value; 0: none.
    tick_interval: float = Field(default=0, ge=0)

    on_change: str = ""

    def create(self, parent: QWidget | None) -> QSlider:
        widget = QSlider(parent=parent)
        widget.valueChanged.connect(lambda position: self.changed(self._value(position)))
        widget.sliderMoved.connect(self._moved)
        return widget

    def _moved(self):
        # Without tracking, valueChanged comes only when the handle is released.
        if not self.tracking:
            self.context.bindings.propagate(self.id)

    def _position(self, value: float) -> int:
        return round(value * self.factor)

    def _value(self, position: int) -> float:
        return position if self.factor == 1 else position / self.factor

    def apply(self, changed: set[str]) -> None:
        super().apply(changed)
        widget = self.widget
        if "orientation" in changed:
            widget.setOrientation(ORIENTATION.get(self.orientation, Qt.Orientation.Horizontal))
        # The range before the value, otherwise Qt clamps the value to the old range.
        if changed & {"min_value", "max_value", "factor"}:
            widget.setRange(self._position(self.min_value), self._position(self.max_value))
        if changed & {"value", "factor"}:
            widget.setValue(self._position(self.value))
        if changed & {"step", "factor"}:
            widget.setSingleStep(max(1, self._position(self.step)))
        if "tracking" in changed:
            widget.setTracking(self.tracking)
        if changed & {"tick_interval", "factor"}:
            widget.setTickInterval(self._position(self.tick_interval))
            ticks = QSlider.TickPosition.TicksBelow if self.tick_interval else QSlider.TickPosition.NoTicks
            widget.setTickPosition(ticks)

    def read(self) -> float:
        # The position, not the value: without tracking the value stays behind while the handle is dragged.
        return self._value(self.widget.sliderPosition())

    def display_text(self) -> str:
        return f"{self.read():.{ceil(log10(self.factor))}f}"

    def follow(self, value: Any):
        super().follow(float(value))
