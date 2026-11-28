"""Bindings: properties of widgets that follow the values of other widgets, in the host, without the program.

The field `bind` of a widget maps its properties to where they come from:

    "bind": {
        "value": {"from": "size"},                               the value of another widget
        "text": "Size: {size} Å",                                a template; a placeholder is the id of a widget
        "enabled": {"when": "inverse", "equals": "checked"},     a condition, with equals or not_equals
    }

A change spreads as a wave: from the widget that changed, along the bindings, and never back to a widget whose value
it has already set. So two widgets may be bound to each other, and a slider at 6.63 is not moved to 6.60 by its
number field showing 6.6. The widget the user changed is right, the others show it as they can.

A widget sends its on_change when the user changes its value, directly or through a wave: of a slider and a field
bound to each other, only one needs on_change. A change made by the program (a patch) spreads too, without events.
"""

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from mir_commander.sdk.ui_dsl.widgets.base import ValueWidget, Widget

_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


class BindValue(BaseModel):
    """The value of another widget, for the property that holds the value of this widget."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: str = Field(..., alias="from")


class BindCondition(BaseModel):
    """A comparison of the value of another widget, for a boolean property."""

    model_config = ConfigDict(extra="forbid")

    when: str
    equals: Any = None
    not_equals: Any = None

    @model_validator(mode="after")
    def _check_comparison(self) -> Self:
        if (self.equals is None) == (self.not_equals is None):
            raise ValueError("a condition needs either equals or not_equals")
        return self

    def holds(self, value: Any) -> bool:
        return value == self.equals if self.equals is not None else value != self.not_equals


Binding = str | BindValue | BindCondition


def sources(binding: Binding) -> list[str]:
    """The ids of the widgets a binding depends on."""
    if isinstance(binding, BindValue):
        return [binding.source]
    if isinstance(binding, BindCondition):
        return [binding.when]
    return _PLACEHOLDER.findall(binding)


class Bindings:
    """The bindings of the views of one builder."""

    def __init__(self, widgets: Mapping[str, "Widget[Any]"]):
        self._widgets = widgets
        # By the source: the widgets and their properties that follow it.
        self._followers: dict[str, list[tuple[Widget[Any], str]]] = {}

    def add(self, views: list["Widget[Any]"]):
        """Connects the bindings of newly built widgets and gives them their first values."""
        for widget in views:
            for prop, binding in widget.bind.items():
                for source in dict.fromkeys(sources(binding)):
                    self._followers.setdefault(source, []).append((widget, prop))
        # The widgets that follow nothing go first: the widgets of a cycle stay as configured if they can.
        bound = {widget.id for widget in views if any(isinstance(b, BindValue) for b in widget.bind.values())}
        seen: set[str] = set()
        for id in sorted(self._followers, key=lambda id: id in bound):
            if id not in seen:
                self._spread(id, seen)
        for widget in views:
            for prop, binding in widget.bind.items():
                if not isinstance(binding, BindValue):
                    self._apply_derived(widget, prop, binding)

    def propagate(self, origin: str) -> list[tuple["ValueWidget[Any]", Any]]:
        """Spreads a change of the value of a widget. Returns the widgets whose values it set, with the old values."""
        return self._spread(origin, set())

    def _spread(self, origin: str, seen: set[str]) -> list[tuple["ValueWidget[Any]", Any]]:
        changed: list[tuple[ValueWidget[Any], Any]] = []
        seen.add(origin)
        queue = [origin]
        while queue:
            source = queue.pop(0)
            for target, prop in self._followers.get(source, []):
                binding = target.bind[prop]
                if not isinstance(binding, BindValue):
                    self._apply_derived(target, prop, binding)
                elif target.id not in seen:
                    seen.add(target.id)
                    changed.append(self._apply_value(target, source))
                    queue.append(target.id)
        return changed

    def _value_widget(self, id: str) -> "ValueWidget[Any]":
        widget = self._widgets[id]
        assert hasattr(widget, "read"), f"{id!r} has no value"
        return widget  # type: ignore[return-value]

    def _apply_value(self, target: "Widget[Any]", source: str) -> tuple["ValueWidget[Any]", Any]:
        follower: ValueWidget[Any] = target  # type: ignore[assignment]
        previous = follower.previous
        follower.follow(self._value_widget(source).read())
        return follower, previous

    def _apply_derived(self, target: "Widget[Any]", prop: str, binding: Binding):
        if isinstance(binding, BindCondition):
            value: Any = binding.holds(self._value_widget(binding.when).read())
        else:
            assert isinstance(binding, str)
            # One pass: a value with a placeholder inside (the text of a field) is not substituted again.
            value = _PLACEHOLDER.sub(lambda match: self._value_widget(match[1]).display_text(), binding)
        target.set_property(prop, value)
