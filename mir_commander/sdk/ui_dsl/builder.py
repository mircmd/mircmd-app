from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, ValidationError
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QWidget

from mir_commander.sdk.ui_dsl.bindings import BindValue
from mir_commander.sdk.ui_dsl.schema import Root
from mir_commander.sdk.ui_dsl.widgets.base import BuildContext, ContentWidget, StrictModel, UiItem, ValueWidget, Widget
from mir_commander.sdk.ui_dsl.widgets.table import TableOp
from mir_commander.sdk.ui_dsl.widgets.tree import TreeOp


class SetOp(StrictModel):
    op: Literal["set"]
    id: str
    props: dict[str, Any]


_OPS = TypeAdapter(list[Annotated[SetOp | TableOp | TreeOp, Field(discriminator="op")]])
# Fixed when the widget is built.
_FIXED_PROPS = {"id", "type", "bind"}


class PatchError(ValueError):
    """The patch is invalid; none of its operations is applied."""


class Builder:
    """Builds views from their models and changes the built widgets with patches.

    The views built by one builder are one set of widgets: their ids are unique across all of them, and a patch may
    change widgets of any of them at once. Events of the widgets go to emit
    as "<id>:<action>" and a payload (widgets/base.py).
    """

    def __init__(self, extension_path: Path, emit: Callable[[str, dict[str, Any]], None]):
        self._context = BuildContext(extension_path, emit)
        self._ids: set[str] = set()

    def build(self, root: Root, parent: QWidget | None = None) -> QWidget:
        ids = {item.id for item in root.items()}
        if used := ids & self._ids:
            raise ValueError(f"ids {', '.join(sorted(map(repr, used)))} are used in another view")
        self._ids |= ids
        if isinstance(root.item, Widget):
            view = root.item.build(self._context, parent)
        else:
            view = QWidget(parent=parent)
            if layout := root.item.build(self._context, view):
                view.setLayout(layout)
        self._context.bindings.add([item for item in root.items() if isinstance(item, Widget)])
        return view

    def read(self, ids: list[str]) -> dict[str, Any]:
        """The current values of the given widgets."""
        return {id: self._context.read(id) for id in ids}

    def patch(self, ops: Any) -> None:
        """Applies a list of operations to the built widgets, in order.

        {"op": "set", "id": ..., "props": {...}} changes properties of any widget; the operations on the rows
        and columns of a table and on the nodes of a tree are described in widgets/table.py and widgets/tree.py.
        The whole list is checked first and applied only if every operation is valid.
        """
        try:
            parsed = _OPS.validate_python(ops)
        except ValidationError as error:
            raise PatchError(f"invalid operations: {error}") from error

        # Each operation applies to the result of the previous ones: the models and the shapes of the content
        # of widgets after the operations checked so far, by id.
        models: dict[str, Widget[Any]] = {}
        shapes: dict[str, Any] = {}
        # What to apply, in order: id, the model after the operation, and the properties changed by a set
        # operation or the content operation.
        steps: list[tuple[str, Widget[Any], set[str] | TableOp | TreeOp]] = []
        for op in parsed:
            if op.id not in self._context.widgets:
                raise PatchError(f"{op.id!r} is not a widget of the view")
            model = models.get(op.id, self._context.widgets[op.id])
            try:
                if isinstance(op, SetOp):
                    if fixed := _FIXED_PROPS & op.props.keys():
                        raise PatchError(f"{op.id!r}: {', '.join(sorted(fixed))} cannot be changed")
                    if unknown := op.props.keys() - type(model).model_fields.keys():
                        raise PatchError(f"{op.id!r} has no properties {', '.join(sorted(unknown))}")
                    # A value may be bound to another widget and still be set: the other one follows.
                    derived = {prop for prop, binding in model.bind.items() if not isinstance(binding, BindValue)}
                    if bound := derived & op.props.keys():
                        raise PatchError(f"{op.id!r}: {', '.join(sorted(bound))} follow other widgets")
                    model = type(model).model_validate({**model.model_dump(), **op.props})
                    steps.append((op.id, model, set(op.props)))
                else:
                    built = self._context.widgets[op.id]
                    if not isinstance(model, ContentWidget) or not isinstance(built, ContentWidget):
                        raise PatchError(f"{op.id!r} has no content, {op.op} does not apply to it")
                    # The content is kept only by the widget, so its shape is taken from the built one.
                    shape = shapes[op.id] if op.id in shapes else built.shape()
                    model, shapes[op.id] = model.edited(op, shape)
                    steps.append((op.id, model, op))
            except PatchError:
                raise
            except ValueError as error:
                raise PatchError(f"{op.id!r}: {error}") from error
            models[op.id] = model

        # collect may now refer to other widgets.
        items: dict[str, UiItem] = {**self._context.widgets, **models}
        for model in models.values():
            try:
                model.check_collect(items)
            except ValueError as error:
                raise PatchError(str(error)) from error

        changed_values: list[str] = []
        for id, model, change in steps:
            built = self._context.widgets[id]
            # Update the built model in place: the connected signals refer to it.
            for name in type(built).model_fields:
                setattr(built, name, getattr(model, name))
            # A value set by the program is not an action of the user.
            with QSignalBlocker(built.widget):
                if isinstance(change, set):
                    built.apply(change)
                else:
                    assert isinstance(built, ContentWidget)
                    built.apply_op(change)
            if isinstance(change, set) and isinstance(built, ValueWidget):
                built.value_set()
                if built.value_prop in change:
                    changed_values.append(id)

        # The widgets bound to the changed ones follow; there are no events, as the changes are the program's.
        for id in changed_values:
            self._context.bindings.propagate(id)
