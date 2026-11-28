"""Control panels of WASM programs: blocks described by the program (sdk/ui_dsl), shown by the host with Qt."""

import json
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import wasmtime as wt
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QKeySequence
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

from mir_commander.builtin_extensions.utils.data_structures.atomic_coordinates import (
    AtomicCoordinates,
    atomic_coordinates_to_bytes,
)
from mir_commander.extensions.manifest import Metadata
from mir_commander.extensions.wasm.control_panel import WasmControlPanel
from mir_commander.extensions.wasm.program import (
    ControlPanelSection,
    FrameProgram,
    WasmProgramExtension,
    WasmProgramSection,
)
from mir_commander.sdk.ui_dsl.builder import Builder, PatchError
from mir_commander.sdk.ui_dsl.dialog import Dialog
from mir_commander.sdk.ui_dsl.menu import build_menu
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
    monkeypatch.setattr(app, "icons", SimpleNamespace(get_icon_path=lambda _: None), raising=False)
    return app


def shown_panel(tmp_path) -> tuple[WasmControlPanel, list]:
    extension = WasmProgramExtension(
        Metadata(id="test:panel", name="Panel", version="1", publisher="test", description=""),
        tmp_path,
        tmp_path / "extension.wasm",
        WasmProgramSection(supported_node_types=[NODE_TYPE], control_panel=ControlPanelSection()),
    )
    panel = WasmControlPanel(extension)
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


def wat_string(text: str) -> str:
    return "".join(f"\\{b:02x}" for b in text.encode())


def panel_program(tmp_path) -> WasmProgramExtension:
    """A frame program with a control panel: a label and a button; a click patches the label."""
    blocks = json.dumps(
        [
            {
                "title": "Counter",
                "item": {
                    "type": "horizontal_layout",
                    "id": "row",
                    "items": [
                        {"item": label("count", "none")},
                        {"item": {"type": "button", "id": "more", "on_click": "click"}},
                    ],
                },
            }
        ]
    )
    patch = json.dumps([{"op": "set", "id": "count", "props": {"text": "clicked"}}])
    wat = f"""
    (module
      (import "mircmd" "set_result" (func $set_result (param i32 i32) (result i32)))
      (import "mircmd" "control_panel_patch" (func $patch (param i32 i32) (result i32)))
      (memory (export "memory") 2)
      (global $heap (mut i32) (i32.const 65536))
      (data (i32.const 1024) "{wat_string(blocks)}")
      (data (i32.const 8192) "{wat_string(patch)}")
      (func (export "mircmd_alloc") (param $size i32) (result i32)
        (local $p i32) (local.set $p (global.get $heap))
        (global.set $heap (i32.add (global.get $heap) (local.get $size))) (local.get $p))
      (func (export "mircmd_free") (param i32 i32))
      (func (export "program_init") (param i32 i32 i32 i32 i32 i32) (result i32) (i32.const 0))
      (func (export "program_render") (param i32 i32 i32 f32) (result i32) (i32.const 0))
      (func (export "program_control_panel") (result i32)
        (drop (call $set_result (i32.const 1024) (i32.const {len(blocks)}))) (i32.const 0))
      (func (export "program_action") (param i32 i32 i32 i32)
        (drop (call $patch (i32.const 8192) (i32.const {len(patch)}))))
    )
    """
    path = tmp_path / "extension.wasm"
    path.write_bytes(wt.wat2wasm(wat))
    return WasmProgramExtension(
        Metadata(id="test:panel", name="Panel", version="1", publisher="test", description=""),
        tmp_path,
        path,
        WasmProgramSection(supported_node_types=[NODE_TYPE], control_panel=ControlPanelSection()),
    )


def pump(app, condition, seconds=10.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return condition()


def test_program_describes_its_panel_and_patches_it(qapp, tmp_path):
    from mir_commander.item import Item

    water = AtomicCoordinates(np.array([8, 1, 1]), np.zeros(3), np.zeros(3), np.zeros(3))
    extension = panel_program(tmp_path)
    program = FrameProgram(item=Item("water", NODE_TYPE, atomic_coordinates_to_bytes(water)), extension=extension)
    panel = WasmControlPanel(extension)
    # what the project window does: the panel's actions go to the program of the active window
    panel.program_action_signal.connect(lambda action, data: program.action_event(action, data, 0))
    panel.program_activated(program)

    def count() -> str:  # the text of the "count" label; the other label is the block's header
        texts = {widget.text() for widget in panel.get_widget().findChildren(QLabel)}
        return next(iter(texts & {"none", "clicked"}), "")

    assert pump(qapp, lambda: count() == "none")  # built once the program runs
    child(panel.get_widget(), QPushButton).click()
    assert pump(qapp, lambda: count() == "clicked")
    program.get_widget().close()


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
                    "factor": 100,
                    "tracking": True,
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


def test_a_slider_in_a_template_follows_while_dragged_without_tracking(qapp, tmp_path):
    item = {
        "type": "vertical_layout",
        "id": "row",
        "items": [
            {
                "item": {
                    "type": "slider",
                    "id": "s",
                    "orientation": "horizontal",
                    "factor": 10,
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
    item = {"type": "combo_box", "id": "style", "items": ["a", "b"], "current": "b", "on_change": "set"}
    builder, widget, events = view(tmp_path, item)
    assert widget.currentText() == "b"
    widget.setCurrentText("a")
    assert events == [("style:set", {"style": "a", "previous": "b"})]
    events.clear()
    builder.patch([{"op": "set", "id": "style", "props": {"items": ["a", "b", "c"], "current": "c"}}])
    assert widget.currentText() == "c" and widget.count() == 3 and not events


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


MENU = [
    {
        "type": "menu",
        "text": "Bonds",
        "items": [{"type": "action", "id": "toggle", "text": "Toggle", "shortcut": "b", "status_tip": "tip"}],
    },
    {"type": "separator"},
    {"type": "action", "id": "save", "text": "Save", "enabled": False},
]


def test_context_menu(qapp):
    events: list = []
    owner = QWidget()
    menu = build_menu(MENU, lambda action, payload: events.append((action, payload)), owner)
    bonds, separator, save = menu.actions()
    assert bonds.text() == "Bonds" and separator.isSeparator() and not save.isEnabled()
    submenu: Any = bonds.menu()
    assert submenu is not None
    toggle = submenu.actions()[0]
    assert toggle.shortcut() == QKeySequence("b") and toggle.statusTip() == "tip"
    assert toggle in owner.actions()  # the shortcut works while the menu is closed
    toggle.trigger()
    assert events == [("toggle:trigger", {})]

    with pytest.raises(ValueError, match="more than once"):
        build_menu([MENU[2], MENU[2]], lambda *_: None, owner)
    with pytest.raises(ValueError):
        build_menu([{"type": "unknown"}], lambda *_: None, owner)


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


def test_program_with_a_menu_dialog_and_image(qapp, tmp_path):
    from mir_commander.item import Item

    menu = json.dumps([{"type": "action", "id": "go", "text": "Go", "shortcut": "g"}])
    description = json.dumps(
        {
            "id": "ask",
            "buttons": ["ok"],
            "item": {"type": "label", "id": "text", "text": "Hello"},
        }
    )
    image_path = str(tmp_path / "image.png")
    wat = f"""
    (module
      (import "mircmd" "set_result" (func $set_result (param i32 i32) (result i32)))
      (import "mircmd" "dialog" (func $dialog (param i32 i32) (result i32)))
      (import "mircmd" "save_image" (func $save (param i32 i32 i32 i32 i32 i32) (result i32)))
      (memory (export "memory") 2)
      (global $heap (mut i32) (i32.const 65536))
      (data (i32.const 1024) "{wat_string(menu)}")
      (data (i32.const 2048) "{wat_string(description)}")
      (data (i32.const 4096) "{wat_string(image_path)}")
      (data (i32.const 8192) "\\ff\\00\\00\\ff")
      (func (export "mircmd_alloc") (param $size i32) (result i32)
        (local $p i32) (local.set $p (global.get $heap))
        (global.set $heap (i32.add (global.get $heap) (local.get $size))) (local.get $p))
      (func (export "mircmd_free") (param i32 i32))
      (func (export "program_init") (param i32 i32 i32 i32 i32 i32) (result i32) (i32.const 0))
      (func (export "program_render") (param i32 i32 i32 f32) (result i32) (i32.const 0))
      (func (export "program_context_menu") (result i32)
        (drop (call $set_result (i32.const 1024) (i32.const {len(menu)}))) (i32.const 0))
      (func (export "program_action") (param i32 i32 i32 i32)
        (drop (call $dialog (i32.const 2048) (i32.const {len(description)})))
        (drop (call $save (i32.const 4096) (i32.const {len(image_path.encode())}) (i32.const 1) (i32.const 1)
                          (i32.const 8192) (i32.const 4))))
    )
    """
    path = tmp_path / "extension.wasm"
    path.write_bytes(wt.wat2wasm(wat))
    extension = WasmProgramExtension(
        Metadata(id="test:ui", name="Ui", version="1", publisher="test", description=""),
        tmp_path,
        path,
        WasmProgramSection(supported_node_types=[NODE_TYPE], capabilities=["image.save"]),
    )
    water = AtomicCoordinates(np.array([8]), np.zeros(1), np.zeros(1), np.zeros(1))
    program = FrameProgram(item=Item("water", NODE_TYPE, atomic_coordinates_to_bytes(water)), extension=extension)
    assert pump(qapp, lambda: program.ui._menu is not None)
    menu_widget = program.ui._menu
    assert menu_widget is not None
    menu_widget.actions()[0].trigger()  # the action opens a dialog and saves an image

    assert pump(qapp, lambda: (tmp_path / "image.png").exists())
    assert pump(qapp, lambda: program.ui._dialog is not None)
    pixel = QImage(image_path).pixelColor(0, 0)
    assert (pixel.red(), pixel.green(), pixel.blue()) == (255, 0, 0)

    # the file exists now: the host asks, and without the answer "Yes" nothing is written
    (tmp_path / "image.png").write_bytes(b"old")
    program.ui.handle("save_image", (image_path, 1, 1, bytes(4)))
    boxes = [box for box in program.get_widget().findChildren(QMessageBox) if box.isVisible()]
    assert len(boxes) == 1
    button: Any = boxes[0].button(QMessageBox.StandardButton.No)
    button.click()
    assert (tmp_path / "image.png").read_bytes() == b"old"
    program.ui.handle("save_image", (image_path, 1, 1, bytes(4)))
    boxes = [box for box in program.get_widget().findChildren(QMessageBox) if box.isVisible()]
    button = boxes[0].button(QMessageBox.StandardButton.Yes)
    button.click()
    assert (tmp_path / "image.png").read_bytes() != b"old"

    # without the capability nothing is saved
    extension.section.capabilities.clear()
    (tmp_path / "image.png").unlink()
    program.ui.handle("save_image", (image_path, 1, 1, bytes(4)))
    assert not (tmp_path / "image.png").exists()
    program.get_widget().close()
