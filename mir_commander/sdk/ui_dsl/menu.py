"""Context menus described by extensions: JSON from the extension, a QMenu of the host.

The items are actions, separators and submenus. An action sends "<id>:<on_trigger>" like the events of widgets.
Its shortcut ("Mod+ArrowRight", see sdk/keys.py) works while the focus is in the given widget, whether or not the
menu is open, until the menu is discarded (discard_menu).
"""

from collections.abc import Callable, Iterator
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, field_validator
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from mir_commander.sdk.keys import shortcut_sequence
from mir_commander.sdk.ui_dsl.widgets.base import ActionName, Id, StrictModel


class MenuAction(StrictModel):
    type: Literal["action"]
    id: Id
    text: str = Field(..., min_length=1)
    shortcut: str = ""
    status_tip: str = ""
    enabled: bool = True
    on_trigger: ActionName = "trigger"

    @field_validator("shortcut")
    @classmethod
    def validate_shortcut(cls, shortcut: str) -> str:
        shortcut_sequence(shortcut)  # raises ValueError for an unknown key or modifier
        return shortcut


class MenuSeparator(StrictModel):
    type: Literal["separator"]


class Submenu(StrictModel):
    type: Literal["menu"]
    text: str = Field(..., min_length=1)
    items: list["MenuItem"]


MenuItem = Annotated[MenuAction | MenuSeparator | Submenu, Field(discriminator="type")]
_MENU = TypeAdapter(list[MenuItem])


def _actions(items: list[Any]) -> Iterator[MenuAction]:
    for item in items:
        if isinstance(item, MenuAction):
            yield item
        elif isinstance(item, Submenu):
            yield from _actions(item.items)


def build_menu(description: Any, emit: Callable[[str, dict[str, Any]], None], shortcuts_widget: QWidget) -> QMenu:
    """description: the items, parsed JSON. Raises ValueError if they are invalid."""
    items = _MENU.validate_python(description)
    ids = [action.id for action in _actions(items)]
    if duplicates := {id for id in ids if ids.count(id) > 1}:
        raise ValueError(f"ids {', '.join(sorted(duplicates))} are used more than once")
    menu = QMenu(shortcuts_widget)
    _fill(menu, items, emit, shortcuts_widget)
    return menu


def discard_menu(menu: QMenu, shortcuts_widget: QWidget):
    """Removes a menu made by build_menu: its shortcuts stop working at once, not when the menu is deleted."""
    for action in menu.findChildren(QAction):
        shortcuts_widget.removeAction(action)
    menu.deleteLater()


def _fill(menu: QMenu, items: list[Any], emit: Callable[[str, dict[str, Any]], None], shortcuts_widget: QWidget):
    for item in items:
        if isinstance(item, MenuSeparator):
            menu.addSeparator()
        elif isinstance(item, Submenu):
            _fill(menu.addMenu(item.text), item.items, emit, shortcuts_widget)
        else:
            menu.addAction(_action(menu, item, emit, shortcuts_widget))


def _action(
    menu: QMenu, item: MenuAction, emit: Callable[[str, dict[str, Any]], None], shortcuts_widget: QWidget
) -> QAction:
    # The menu owns the action: a menu built anew for the same widget does not leave the old shortcuts on it.
    action = QAction(item.text, menu)
    action.setEnabled(item.enabled)
    action.setStatusTip(item.status_tip)
    action.triggered.connect(lambda: emit(f"{item.id}:{item.on_trigger}", {}))
    if item.shortcut:
        action.setShortcut(shortcut_sequence(item.shortcut))
        action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcuts_widget.addAction(action)
    return action
