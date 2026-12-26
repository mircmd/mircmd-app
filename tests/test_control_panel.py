"""Control panels, dialogs and menus of programs: described by the program (sdk/ui_dsl), shown by the host with Qt."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTreeWidget,
    QWidget,
)

from mir_commander.extensions.manifest import ControlPanelSection, Metadata, ProgramSection
from mir_commander.extensions.process.control_panel import ProcessControlPanel
from mir_commander.extensions.process.program import ProgramPackage
from mir_commander.sdk.ui_dsl.builder import Builder, PatchError
from mir_commander.sdk.ui_dsl.dialog import Dialog, show_message_box
from mir_commander.sdk.ui_dsl.menu import build_menu, discard_menu
from mir_commander.sdk.ui_dsl.schema import Root
from mir_commander.sdk.widgets import StackItemLayout

NODE_TYPE = "mircmd:chemistry:atomic_coordinates"


def label(id: str, text: str) -> dict:
    return {"type": "label", "id": id, "text": text}


BLOCKS = [
    {
        "title": "View",
        "item": {
            "type": "vertical_layout",
            "id": "view",
            "items": [
                {"item": {"type": "checkbox", "id": "perspective", "state": "checked", "on_change": "set"}},
                {
                    "item": {
                        "type": "button",
                        "id": "reset",
                        "text": "Reset",
                        "on_click": "click",
                        "collect": ["perspective"],
                    }
                },
            ],
        },
    },
    {
        "title": "Surfaces",
        "expanded": False,
        "item": {"type": "table", "id": "surfaces", "headers": ["Isovalue"]},
        "content": [{"op": "insert_rows", "id": "surfaces", "rows": [["0.05"], ["0.1"]]}],
    },
]


def child[W: QWidget](parent: QWidget, cls: type[W]) -> W:
    widget = parent.findChild(cls)
    assert widget is not None, cls.__name__
    return widget


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "extensions_manager", SimpleNamespace(get_node_type=lambda _: None), raising=False)
    return app


def shown_panel(tmp_path: Path) -> tuple[ProcessControlPanel, list]:
    package = ProgramPackage(
        Metadata(id="test:panel", name="Panel", version="1.0.0", publisher="test", description=""),
        tmp_path,
        tmp_path / "program",
        ProgramSection(supported_node_types=[NODE_TYPE], control_panel=ControlPanelSection()),
        protocol=1,
    )
    panel = ProcessControlPanel(package)
    events: list = []
    panel.program_action_signal.connect(lambda action, payload: events.append((action, payload)))
    return panel, events


def test_panel_shows_blocks_and_patches_any_of_them(qapp, tmp_path):
    panel, events = shown_panel(tmp_path)
    panel.show_blocks(BLOCKS)
    widget = panel.get_widget()
    assert child(widget, QTableWidget).rowCount() == 2  # the content of the config

    child(widget, QPushButton).click()
    assert events == [("reset:click", {"reset": {}, "perspective": "checked"})]

    panel.patch(
        [
            {"op": "set", "id": "perspective", "props": {"state": "unchecked"}},
            {"op": "remove_rows", "id": "surfaces", "index": 0},
        ]
    )
    assert not child(widget, QCheckBox).isChecked() and child(widget, QTableWidget).rowCount() == 1
    assert len(events) == 1  # a value set by the program is not an event

    panel.patch(  # nothing of an invalid patch is applied, and the panel goes on
        [
            {"op": "set", "id": "perspective", "props": {"state": "checked"}},
            {"op": "set", "id": "missing", "props": {}},
        ]
    )
    assert not child(widget, QCheckBox).isChecked()


def test_blocks_stay_as_the_user_left_them_when_shown_again(qapp, tmp_path):
    panel, _ = shown_panel(tmp_path)
    panel.show_blocks(BLOCKS)
    items = panel.get_widget().findChildren(StackItemLayout)
    assert [item.expanded for item in items] == [True, False]  # as in the config
    items[0].toggle_expand()
    panel.show_blocks(BLOCKS)  # another window became active
    items = [item for item in panel.get_widget().findChildren(StackItemLayout) if item in panel._items.values()]
    assert [item.expanded for item in items] == [False, False]


def test_ids_are_unique_across_blocks(qapp, tmp_path, caplog):
    panel, _ = shown_panel(tmp_path)
    panel.show_blocks([{"title": "A", "item": label("x", "a")}, {"title": "B", "item": label("x", "b")}])
    assert "another view" in caplog.text
    assert child(panel.get_widget(), QLabel).text() == "The program described its control panel incorrectly"
    panel.patch([{"op": "set", "id": "x", "props": {"text": "c"}}])  # nothing to change, nothing fails


def test_a_disabled_block(qapp, tmp_path):
    panel, _ = shown_panel(tmp_path)
    panel.show_blocks([{"title": "A", "enabled": False, "item": {"type": "button", "id": "b", "text": "x"}}])
    assert not child(panel.get_widget(), QPushButton).isEnabled()


def test_a_program_without_a_panel(qapp, tmp_path):
    panel, _ = shown_panel(tmp_path)
    panel.show_blocks(None)
    assert child(panel.get_widget(), QLabel).text() == "The program has no settings"


def view(tmp_path, item: dict) -> tuple[Builder, Any, list]:
    events: list = []
    builder = Builder(tmp_path, lambda action, payload: events.append((action, payload)))
    return builder, builder.build(Root.model_validate({"item": item})), events


def pair(on_change: str = "set", value: float = 1.0) -> dict:
    """A slider and a number field bound to each other, the event on the slider."""
    range_ = {"min_value": 0.0, "max_value": 10.0, "value": value}
    return {
        "type": "vertical_layout",
        "id": "pair",
        "items": [
            {
                "item": {
                    "type": "slider",
                    "id": "x",
                    "orientation": "horizontal",
                    "decimals": 2,
                    "while_dragging": True,
                    "on_change": on_change,
                    "bind": {"value": {"from": "x_input"}},
                    **range_,
                }
            },
            {
                "item": {
                    "type": "number_input_float",
                    "id": "x_input",
                    "decimals": 1,
                    "bind": {"value": {"from": "x"}},
                    **range_,
                }
            },
        ],
    }


def widgets_of(builder: Builder) -> Any:
    return lambda id: builder._context.widgets[id].widget


def test_slider_and_field_bound_to_each_other_show_one_value(qapp, tmp_path):
    builder, _, events = view(tmp_path, pair())
    widget = widgets_of(builder)
    assert widget("x").value() == 100 and widget("x_input").value() == 1.0

    widget("x").setValue(250)  # one event, from the slider
    assert widget("x_input").value() == 2.5
    assert events == [("x:set", {"x": 2.5, "previous": 1.0})]

    events.clear()
    widget("x_input").setValue(4.0)  # the same event when the field is changed
    assert widget("x").value() == 400
    assert events == [("x:set", {"x": 4.0, "previous": 2.5})]


def test_a_value_changed_by_the_user_stays_after_a_patch_of_other_properties(qapp, tmp_path):
    builder, _root, _ = view(tmp_path, pair())
    widget = widgets_of(builder)
    widget("x_input").setValue(4.0)
    # A patch of the decimals sets the value again, from the model: it must know what the user entered.
    builder.patch([{"op": "set", "id": "x_input", "props": {"decimals": 2}}])
    assert widget("x_input").value() == 4.0 and widget("x").value() == 400


def test_the_model_has_the_value_the_user_set(qapp, tmp_path):
    builder, _root, _ = view(tmp_path, {"type": "checkbox", "id": "c", "state": "unchecked"})
    builder._context.widgets["c"].widget.setChecked(True)
    assert builder.read(["c"]) == {"c": "checked"}
    builder.patch([{"op": "set", "id": "c", "props": {"text": "x"}}])  # the state is kept through the new model
    assert builder._context.widgets["c"].widget.isChecked()


def test_the_wave_does_not_return_and_rounding_does_not_move_the_slider(qapp, tmp_path):
    builder, _, events = view(tmp_path, pair())
    widget = widgets_of(builder)
    widget("x").setValue(663)
    assert widget("x_input").value() == 6.6  # one decimal in the field
    assert widget("x").value() == 663  # the slider stays where the user put it
    assert events == [("x:set", {"x": 6.63, "previous": 1.0})]


def test_a_patch_spreads_without_events(qapp, tmp_path):
    builder, _, events = view(tmp_path, pair())
    widget = widgets_of(builder)
    builder.patch([{"op": "set", "id": "x", "props": {"value": 7.0}}])
    assert widget("x").value() == 700 and widget("x_input").value() == 7.0 and not events
    widget("x").setValue(800)
    assert events == [("x:set", {"x": 8.0, "previous": 7.0})]  # previous is the value the program set


def test_a_chain_follows(qapp, tmp_path):
    def number(id: str, **fields: Any) -> dict:
        return {"item": {"type": "number_input_float", "id": id, "min_value": 0.0, "max_value": 10.0, **fields}}

    item = {
        "type": "vertical_layout",
        "id": "chain",
        "items": [
            number("a", value=1.0),
            number("b", bind={"value": {"from": "a"}}),
            number("c", bind={"value": {"from": "b"}}),
        ],
    }
    builder, _root, _ = view(tmp_path, item)
    widget = widgets_of(builder)
    assert widget("c").value() == 1.0  # the values not in the config come at the build
    widget("a").setValue(3.0)
    assert (widget("b").value(), widget("c").value()) == (3.0, 3.0)


def test_template_with_two_sources_in_one_pass(qapp, tmp_path):
    item = {
        "type": "vertical_layout",
        "id": "row",
        "items": [
            {"item": {"type": "text_input", "id": "name", "text": "{size}"}},
            {
                "item": {
                    "type": "number_input_float",
                    "id": "size",
                    "min_value": 0.0,
                    "max_value": 10.0,
                    "value": 1.5,
                    "decimals": 2,
                }
            },
            {"item": {"type": "label", "id": "text", "bind": {"text": "{name}: {size} Å"}}},
        ],
    }
    builder, _root, _ = view(tmp_path, item)
    widget = widgets_of(builder)
    # The text of the field with a placeholder in it is not substituted again; the number is as its source shows it.
    assert widget("text").text() == "{size}: 1.50 Å"
    widget("size").setValue(2.0)
    assert widget("text").text() == "{size}: 2.00 Å"


def test_a_slider_in_a_template_follows_while_dragged(qapp, tmp_path):
    item = {
        "type": "vertical_layout",
        "id": "row",
        "items": [
            {
                "item": {
                    "type": "slider",
                    "id": "s",
                    "orientation": "horizontal",
                    "decimals": 1,
                    "min_value": 0.0,
                    "max_value": 10.0,
                    "value": 1.0,
                    "on_change": "set",
                }
            },
            {"item": {"type": "label", "id": "text", "bind": {"text": "{s}"}}},
        ],
    }
    builder, _, events = view(tmp_path, item)
    widget = widgets_of(builder)
    assert widget("text").text() == "1.0"
    widget("s").setSliderDown(True)  # dragged: the position moves, the value and the event wait for the release
    widget("s").setSliderPosition(35)
    assert widget("text").text() == "3.5" and not events
    widget("s").setSliderDown(False)
    assert events == [("s:set", {"s": 3.5, "previous": 1.0})]


def test_conditions(qapp, tmp_path):
    def button(id: str, **condition: Any) -> dict:
        return {"item": {"type": "button", "id": id, "bind": condition}}

    item = {
        "type": "vertical_layout",
        "id": "row",
        "items": [
            {"item": {"type": "checkbox", "id": "on", "state": "unchecked", "on_change": "set"}},
            button("a", enabled={"when": "on", "equals": "checked"}),
            button("b", enabled={"when": "on", "not_equals": "checked"}),
            button("c", visible={"when": "on", "equals": "checked"}),
        ],
    }
    builder, shown, events = view(tmp_path, item)
    shown.show()
    widget = widgets_of(builder)
    assert not widget("a").isEnabled() and widget("b").isEnabled() and not widget("c").isVisible()
    widget("on").setChecked(True)
    assert widget("a").isEnabled() and not widget("b").isEnabled() and widget("c").isVisible()
    assert events == [("on:set", {"on": "checked", "previous": "unchecked"})]
    builder.patch([{"op": "set", "id": "on", "props": {"state": "unchecked"}}])  # by the program too
    assert not widget("a").isEnabled()
    with pytest.raises(PatchError, match="follow other widgets"):  # one owner of a derived property
        builder.patch([{"op": "set", "id": "a", "props": {"enabled": True}}])
    with pytest.raises(PatchError, match="cannot be changed"):
        builder.patch([{"op": "set", "id": "a", "props": {"bind": {}}}])
    shown.close()


@pytest.mark.parametrize(
    ("bind", "error"),
    [
        ({"value": {"from": "missing"}}, "does not exist"),
        ({"value": {"from": "text"}}, "has no value"),
        ({"value": {"from": "n"}}, "cannot follow itself"),
        ({"nothing": {"from": "s"}}, "no such property"),
        ({"enabled": {"from": "s"}}, "only the property with the value"),
        ({"enabled": "{s}"}, "a template gives a text"),
        ({"value": {"when": "s", "equals": 1}}, "a condition gives a boolean"),
        ({"suffix": "{missing}"}, "does not exist"),
        ({"enabled": {"when": "s"}}, "either equals or not_equals"),
    ],
)
def test_invalid_bindings(bind, error):
    item = {
        "type": "vertical_layout",
        "id": "row",
        "items": [
            {"item": {"type": "label", "id": "text", "text": "x"}},
            {"item": {"type": "text_input", "id": "s", "text": ""}},
            {
                "item": {
                    "type": "number_input_float",
                    "id": "n",
                    "min_value": 0.0,
                    "max_value": 1.0,
                    "value": 0.0,
                    "bind": bind,
                }
            },
        ],
    }
    with pytest.raises(ValueError, match=error):
        Root.model_validate({"item": item})


def test_bindings_in_a_dialog(qapp, tmp_path):
    events: list = []
    parent = QWidget()
    description = {"id": "ask", "buttons": ["ok"], "collect": ["x"], "item": pair()}
    window = Dialog(description, tmp_path, lambda action, payload: events.append((action, payload)), parent)
    widget = widgets_of(window._builder)
    widget("x_input").setValue(2.0)
    assert widget("x").value() == 200
    assert events == [("x:set", {"x": 2.0, "previous": 1.0})]


def test_a_widget_in_a_tree_cell_has_no_bindings(qapp, tmp_path):
    builder, _root, _ = view(tmp_path, {"type": "tree", "id": "tree", "headers": ["a", "b"]})
    cell = {"column": 1, "item": {"type": "button", "id": "x", "bind": {"text": "y"}}}
    with pytest.raises(PatchError):
        builder.patch([{"op": "insert_nodes", "id": "tree", "nodes": [{"cells": ["n"], "widgets": [cell]}]}])


def test_group_box_holds_a_layout(qapp, tmp_path):
    inner = {"type": "checkbox", "id": "crop", "state": "checked", "on_change": "set"}
    layout = {"type": "vertical_layout", "id": "options_layout", "items": [{"item": inner}]}
    box = {"type": "group_box", "id": "options", "title": "Options", "item": layout}
    builder, widget, events = view(tmp_path, box)
    assert widget.title() == "Options"
    check = child(widget, QCheckBox)
    check.setChecked(False)
    assert events == [
        ("crop:set", {"crop": "unchecked", "previous": "checked"})
    ]  # the items inside are widgets of the view
    assert builder.read(["crop"]) == {"crop": "unchecked"}
    duplicate = {"type": "group_box", "id": "crop", "title": "", "item": layout}
    with pytest.raises(ValueError, match="more than once"):
        Root.model_validate({"item": duplicate})


def test_combo_box(qapp, tmp_path):
    """The program gets the value of an item, the user sees its text: translating the text changes nothing."""
    items = [{"value": "ball", "text": "Ball and stick"}, {"value": "wire", "text": "Wireframe"}]
    item = {"type": "combo_box", "id": "style", "items": items, "current": "wire", "on_change": "set"}
    builder, widget, events = view(tmp_path, item)
    assert widget.currentText() == "Wireframe"
    widget.setCurrentIndex(0)
    assert events == [("style:set", {"style": "ball", "previous": "wire"})]
    events.clear()
    new = [*items, {"value": "dots", "text": "Dots"}]
    builder.patch([{"op": "set", "id": "style", "props": {"items": new, "current": "dots"}}])
    assert widget.currentText() == "Dots" and widget.count() == 3 and not events
    with pytest.raises(ValidationError, match="is not the value of an item"):
        Root.model_validate({"item": {**item, "current": "Wireframe"}})
    with pytest.raises(ValidationError, match="repeat"):
        Root.model_validate({"item": {**item, "items": [items[0], items[0]], "current": "ball"}})


def test_the_text_of_a_label_is_plain_unless_rich(qapp, tmp_path):
    """Rich text has the documented tags only: what else the toolkit could show is not part of the description."""
    _, plain, _ = view(tmp_path, {"type": "label", "id": "name", "text": "a<b>c</b>"})
    assert plain.textFormat() == Qt.TextFormat.PlainText and plain.text() == "a<b>c</b>"
    rich = {"type": "label", "id": "h2o", "text": 'H<sub>2</sub>O, <a href="more">more</a>', "format": "rich"}
    _, widget, _ = view(tmp_path / "r", rich)
    assert widget.textFormat() == Qt.TextFormat.RichText
    for text in ("<table><tr><td>x</td></tr></table>", '<b style="color: red">x</b>'):
        with pytest.raises(ValidationError, match="markup|cannot have"):
            Root.model_validate({"item": {**rich, "text": text}})


def test_widgets_in_the_cells_of_a_tree(qapp, tmp_path):
    item = {"type": "tree", "id": "tree", "headers": ["Name", "Color", "Delete"], "column_widths": [0, 20, 24]}
    builder, widget, events = view(tmp_path, item)
    assert isinstance(widget, QTreeWidget)
    delete = {"column": 2, "item": {"type": "button", "id": "delete_1", "text": "x", "on_click": "click"}}
    node = {
        "cells": ["0.05"],
        "expanded": True,
        "widgets": [delete],
        "children": [
            {"cells": ["original"], "widgets": [{"column": 1, "item": {"type": "color_picker", "id": "c_2"}}]}
        ],
    }
    builder.patch([{"op": "insert_nodes", "id": "tree", "nodes": [node]}])
    assert {"delete_1", "c_2"} <= builder._context.widgets.keys()

    top = widget.topLevelItem(0)
    assert top is not None
    button = widget.itemWidget(top, 2)
    assert isinstance(button, QPushButton)
    button.click()
    assert events == [("delete_1:click", {"delete_1": {}})]

    builder.patch([{"op": "set", "id": "delete_1", "props": {"text": "y"}}])  # a widget like any other
    assert button.text() == "y"

    builder.patch([{"op": "remove_nodes", "id": "tree", "index": 0}])
    assert not {"delete_1", "c_2"} & builder._context.widgets.keys()  # gone with the node, the children too
    with pytest.raises(PatchError):
        builder.patch([{"op": "set", "id": "delete_1", "props": {"text": "z"}}])


MENU: list[dict[str, Any]] = [
    {
        "type": "menu",
        "text": "Bonds",
        "items": [{"type": "action", "id": "toggle", "text": "Toggle", "shortcut": "Mod+B", "status_tip": "tip"}],
    },
    {"type": "separator"},
    {"type": "action", "id": "save", "text": "Save", "enabled": False},
]


def test_an_unknown_property_is_an_error():
    """A typo, or a property of a newer host, fails the description instead of being dropped."""
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        Root.model_validate({"item": {"type": "label", "id": "x", "text": "t", "tooltp": "y"}})
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        build_menu([{"type": "action", "id": "a", "text": "A", "hint": "?"}], lambda *_: None, QWidget())


@pytest.mark.parametrize(
    "description",
    [
        {"item": {"type": "label", "id": "view:title", "text": "x"}},
        {"item": {"type": "button", "id": "go", "text": "Go", "on_click": "click:now"}},
    ],
)
def test_a_colon_cannot_be_in_an_id_or_an_action(description):
    """An event comes as "<id>:<action>": the program splits it at the colon."""
    with pytest.raises(ValidationError, match="pattern"):
        Root.model_validate(description)
    with pytest.raises(ValueError, match="pattern"):
        build_menu([{"type": "action", "id": "a:b", "text": "A"}], lambda *_: None, QWidget())


def test_an_unknown_icon_of_the_host_is_an_error():
    Root.model_validate({"item": {"type": "button", "id": "b", "icon": "host:eye"}})
    with pytest.raises(ValidationError, match="the host has no icon 'host:eyes'"):
        Root.model_validate({"item": {"type": "button", "id": "b", "icon": "host:eyes"}})


def test_a_message_box_is_checked_like_the_other_descriptions(qapp):
    parent = QWidget()
    box = show_message_box({"icon": "critical", "title": "Error", "text": "No molecules"}, parent)
    assert (box.text(), box.icon()) == ("No molecules", QMessageBox.Icon.Critical)  # macOS drops the title
    box.close()
    for description in ({"icon": "fatal", "text": "x"}, {"text": "x", "body": "y"}, {"title": "no text"}):
        with pytest.raises(ValueError):
            show_message_box(description, parent)


def test_context_menu(qapp):
    events: list = []
    owner = QWidget()
    menu = build_menu(MENU, lambda action, payload: events.append((action, payload)), owner)
    bonds, separator, save = menu.actions()
    assert bonds.text() == "Bonds" and separator.isSeparator() and not save.isEnabled()
    submenu: Any = bonds.menu()
    assert submenu is not None
    toggle = submenu.actions()[0]
    assert toggle.shortcut() == QKeySequence("Ctrl+B") and toggle.statusTip() == "tip"  # Mod: Ctrl of Qt
    assert toggle in owner.actions()  # the shortcut works while the menu is closed
    toggle.trigger()
    assert events == [("toggle:trigger", {})]

    with pytest.raises(ValueError, match="more than once"):
        build_menu([MENU[2], MENU[2]], lambda *_: None, owner)
    with pytest.raises(ValueError):
        build_menu([{"type": "unknown"}], lambda *_: None, owner)
    with pytest.raises(ValueError, match="unknown modifier"):
        build_menu([{**MENU[2], "shortcut": "Hyper+B"}], lambda *_: None, owner)


def test_a_new_menu_replaces_the_shortcuts_of_the_old_one(qapp):
    """The program sends its menu again after each open of the window (Restart, Reload extensions)."""
    owner = QWidget()
    old = build_menu(MENU, lambda *_: None, owner)
    discard_menu(old, owner)
    build_menu(MENU, lambda *_: None, owner)
    shortcuts = [action for action in owner.actions() if action.shortcut() == QKeySequence("Ctrl+B")]
    assert len(shortcuts) == 1  # two actions with one key: Qt calls the shortcut ambiguous and runs neither


def dialog(tmp_path, events: list, parent: QWidget) -> Dialog:
    description = {
        "id": "ask",
        "title": "Ask",
        "buttons": ["ok", "cancel"],
        "collect": ["name"],
        "item": {"type": "text_input", "id": "name", "text": "H", "on_edit": "edit"},
    }
    return Dialog(description, tmp_path, lambda action, payload: events.append((action, payload)), parent)


def test_dialog_sends_its_button_with_the_collected_values(qapp, tmp_path):
    events: list = []
    parent = QWidget()
    window = dialog(tmp_path, events, parent)
    assert window.windowTitle() == "Ask"
    # a window of its own, which can be moved: window modality makes an attached sheet on macOS
    assert window.windowModality() == Qt.WindowModality.ApplicationModal
    window.patch([{"op": "set", "id": "name", "props": {"text": "He"}}])
    ok = child(window, QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
    assert ok is not None
    ok.click()
    assert events == [("ask:ok", {"name": "He"})]
    assert not window.isVisible()


def test_closing_a_dialog_counts_as_cancel_once(qapp, tmp_path):
    events: list = []
    parent = QWidget()
    window = dialog(tmp_path, events, parent)
    window.reject()
    window.reject()
    assert events == [("ask:cancel", {"name": "H"})]
