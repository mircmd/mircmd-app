from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QLayout, QWidget

from mir_commander.sdk.ui_dsl.bindings import BindCondition, Binding, Bindings, BindValue, sources


class StrictModel(BaseModel):
    """A part of a description: a field the host does not know is an error, so a typo or a description for a newer
    host fails at once instead of being dropped (docs/extensions/README.md, "UI DSL")."""

    model_config = ConfigDict(extra="forbid")


# An event reaches the program as "<id>:<action>": neither part contains ":", so the string splits at it.
Id = Annotated[str, Field(min_length=1, pattern=r"^[^:]+$")]
ActionName = Annotated[str, Field(pattern=r"^[^:]*$")]  # "": the event is not sent


class Align(Enum):
    Left = "left"
    Center = "center"
    Right = "right"
    # The item takes all the space of its cell.
    Fill = "fill"


class Orientation(Enum):
    Horizontal = "horizontal"
    Vertical = "vertical"


AlignLeft = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

ALIGN = {
    Align.Left: AlignLeft,
    Align.Center: Qt.AlignmentFlag.AlignCenter,
    Align.Right: Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
    Align.Fill: Qt.AlignmentFlag(0),
}

ORIENTATION = {
    Orientation.Horizontal: Qt.Orientation.Horizontal,
    Orientation.Vertical: Qt.Orientation.Vertical,
}


@dataclass
class BuildContext:
    extension_path: Path
    emit: Callable[[str, dict[str, Any]], None]
    # Built widgets by id, filled while the view is built.
    widgets: dict[str, "Widget[Any]"] = field(default_factory=dict)
    bindings: Bindings = field(init=False)

    def __post_init__(self):
        self.bindings = Bindings(self.widgets)

    def read(self, id: str) -> Any:
        model = self.widgets[id]
        assert isinstance(model, ValueWidget), f"{id!r} has no value"
        return model.read()


class UiItem(StrictModel):
    id: Id

    def children(self) -> list["UiItem"]:
        """The items inside this one, in the model."""
        return []


class Widget[W: QWidget](UiItem):
    """A model of a Qt widget: create makes the widget and connects its signals, apply sets its properties.

    A model is built into one widget and then stays bound to it; copies made with model_validate are not bound.
    """

    enabled: bool = True
    visible: bool = True
    tooltip: str = ""
    # Properties that follow other widgets, see bindings.py.
    bind: dict[str, Binding] = Field(default={})
    # Ids of widgets whose current values are added to the payload of every event of this widget.
    collect: list[str] = Field(default=[])

    _widget: W | None = PrivateAttr(default=None)
    _context: BuildContext | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _fill_bound_properties(cls, data: Any) -> Any:
        """A required property that is bound need not be in the config: its binding gives the value after the build."""
        if not isinstance(data, dict):
            return data
        for prop in data.get("bind") or {}:
            field_info = cls.model_fields.get(prop)
            if field_info is None or prop in data or not field_info.is_required():
                continue
            annotation = field_info.annotation
            if annotation in (int, float):
                data = {**data, prop: 0}
            elif annotation is str:
                data = {**data, prop: " "}
            elif isinstance(annotation, type) and issubclass(annotation, Enum):
                data = {**data, prop: next(iter(annotation))}
        return data

    @property
    def widget(self) -> W:
        if self._widget is None:
            raise RuntimeError(f"{self.id!r} is not built")
        return self._widget

    @property
    def context(self) -> BuildContext:
        if self._context is None:
            raise RuntimeError(f"{self.id!r} is not built")
        return self._context

    def build(self, context: BuildContext, parent: QWidget | None) -> W:
        if self._widget is not None:
            raise RuntimeError(f"{self.id!r} is already built")
        self._context = context
        self._widget = self.create(parent)
        # Setting the initial values is not an action of the user.
        with QSignalBlocker(self._widget):
            self.apply(set(type(self).model_fields))
        context.widgets[self.id] = self
        return self._widget

    def create(self, parent: QWidget | None) -> W:
        raise NotImplementedError

    def apply(self, changed: set[str]) -> None:
        """Sets the properties named in changed; called with signals of the widget blocked."""
        if "enabled" in changed:
            self.widget.setEnabled(self.enabled)
        if "tooltip" in changed:
            self.widget.setToolTip(self.tooltip)
        # Showing a widget that is not yet in a layout would make it a window.
        if "visible" in changed and (
            not self.visible or self.widget.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)
        ):
            self.widget.setVisible(self.visible)

    def set_property(self, prop: str, value: Any):
        """Sets a property by a binding: not an action of the user."""
        setattr(self, prop, value)
        with QSignalBlocker(self.widget):
            self.apply({prop})

    def check_collect(self, items: Mapping[str, UiItem]) -> None:
        for id in self.collect:
            if id not in items:
                raise ValueError(f"{self.id!r} collects {id!r}, which does not exist")
            if not isinstance(items[id], ValueWidget):
                # Pydantic reports only ValueError as a validation error.
                raise ValueError(f"{self.id!r} collects {id!r}, which has no value")  # noqa: TRY004

    def check_bindings(self, items: Mapping[str, UiItem]) -> None:
        for prop, binding in self.bind.items():
            where = f"{self.id!r}: binding of {prop!r}"
            field_info = type(self).model_fields.get(prop)
            if field_info is None or prop in ("id", "type", "bind", "collect"):
                raise ValueError(f"{where}: there is no such property")
            if isinstance(binding, BindValue):
                if not isinstance(self, ValueWidget) or prop != self.value_prop:
                    raise ValueError(f"{where}: only the property with the value of a widget can have from")
            elif isinstance(binding, BindCondition):
                if field_info.annotation is not bool:
                    raise ValueError(f"{where}: a condition gives a boolean")
            elif field_info.annotation is not str:
                raise ValueError(f"{where}: a template gives a text")
            for source in sources(binding):
                if source == self.id:
                    raise ValueError(f"{where}: a widget cannot follow itself")
                if source not in items:
                    raise ValueError(f"{where}: {source!r} does not exist")
                if not isinstance(items[source], ValueWidget):
                    raise ValueError(f"{where}: {source!r} has no value")  # noqa: TRY004

    def emit(self, action: str, value: Any, **extra: Any):
        # Signals are connected once in create, so an event without an action is dropped here.
        if not action:
            return
        payload = {self.id: value, **extra}
        if self.collect:
            # Read when the event happens: the collected widgets may be built after this one.
            payload |= {id: self.context.read(id) for id in self.collect}
        self.context.emit(f"{self.id}:{action}", payload)


class ValueWidget[W: QWidget](Widget[W]):
    """A widget with a value that events of other widgets can collect and bindings can follow."""

    # The property with the value, for bindings; None: the value cannot be set by a binding.
    value_prop: ClassVar[str | None] = "value"

    _previous: Any = PrivateAttr(default=None)

    @property
    def previous(self) -> Any:
        """The value before the last change."""
        return self._previous

    def build(self, context: BuildContext, parent: QWidget | None) -> W:
        widget = super().build(context, parent)
        self._previous = self.read()
        return widget

    def read(self) -> Any:
        raise NotImplementedError

    def display_text(self) -> str:
        """The value in a template, the way the widget shows it."""
        return str(self.read())

    def value_action(self) -> str:
        """The action of a change of the value."""
        return getattr(self, "on_change", "")

    def changed(self, value: Any):
        """The user changed the value: the widgets bound to it follow, then the events go out.

        Each event has the value before the change as "previous".
        """
        previous, self._previous = self._previous, value
        self.remember(value)
        followers = self.context.bindings.propagate(self.id)
        self.emit(self.value_action(), value, previous=previous)
        for follower, follower_previous in followers:
            follower.emit(follower.value_action(), follower.read(), previous=follower_previous)

    def remember(self, value: Any):
        """Keeps the value the user set in the model: a patch of another property may apply the value again."""
        if self.value_prop is not None:
            setattr(self, self.value_prop, value)

    def follow(self, value: Any):
        """Takes a value through a binding."""
        assert self.value_prop is not None
        self.set_property(self.value_prop, value)
        self.value_set()

    def value_set(self):
        """The value was set not by the user: there was no event with the old value."""
        self._previous = self.read()


def check_range(what: str, index: int, count: int, size: int):
    if index + count > size:
        raise ValueError(f"{what} {index}..{index + count - 1} are out of range, there are {size}")


def check_insert(what: str, index: int, size: int):
    if index > size:
        raise ValueError(f"cannot insert {what} at {index}, there are only {size}")


class ContentWidget[W: QWidget, Op, Shape](Widget[W]):
    """A widget whose content (rows, nodes) is kept only by the Qt widget and changed by patch operations.

    The model describes only the structure, e.g. the headers. A patch is checked against the shape of the
    content taken from the widget and changed operation by operation, and applied only if all of it is valid.
    """

    def shape(self) -> Shape:
        """The shape of the content of the built widget, enough to check operations."""
        raise NotImplementedError

    def edited(self, op: Op, shape: Shape) -> tuple[Self, Shape]:
        """Checks the operation; returns the model and the shape after it. Raises ValueError if it is invalid."""
        raise NotImplementedError

    def apply_op(self, op: Op) -> None:
        """Shows a checked operation in the widget; called with signals of the widget blocked."""
        raise NotImplementedError


class Layout(UiItem):
    def build(self, context: BuildContext, parent: QWidget) -> QLayout | None:
        return None
