import sys
from pathlib import Path

from PySide6.QtCore import QFile, QResource
from PySide6.QtWidgets import QApplication

from mir_commander.consts import DIR
from mir_commander.sdk.ui_dsl.builder import Builder
from mir_commander.sdk.ui_dsl.schema import Root

LOGIN_FORM = {
    "item": {
        "type": "grid_layout",
        "id": "login_form",
        "items": [
            {
                "item": {"type": "label", "id": "title", "text": "Sign in", "align": "center"},
                "row": 0,
                "column": 0,
                "column_span": 2,
                "align": "center",
            },
            {"item": {"type": "label", "id": "username_label", "text": "Username:"}, "row": 1, "column": 0},
            {
                "item": {"type": "text_input", "id": "username", "text": "", "placeholder": "Enter username"},
                "row": 1,
                "column": 1,
            },
            {"item": {"type": "label", "id": "password_label", "text": "Password:"}, "row": 2, "column": 0},
            {
                "item": {
                    "type": "text_input",
                    "id": "password",
                    "text": "",
                    "placeholder": "Enter password",
                    # Enter in the password field signs in like the button.
                    "on_submit": "login.submit",
                    "collect": ["username", "password", "remember", "color"],
                },
                "row": 2,
                "column": 1,
            },
            {"item": {"type": "label", "id": "color_label", "text": "Color:"}, "row": 3, "column": 0},
            {
                "item": {
                    "type": "color_picker",
                    "id": "color",
                    "r": 0,
                    "g": 120,
                    "b": 215,
                    "alpha": True,
                    "on_change": "login.color",
                },
                "row": 3,
                "column": 1,
            },
            {
                "item": {"type": "checkbox", "id": "remember", "state": "unchecked", "on_change": "login.remember"},
                "row": 4,
                "column": 0,
                "align": "right",
            },
            {"item": {"type": "label", "id": "remember_label", "text": "Remember me"}, "row": 4, "column": 1},
            {
                "item": {"type": "button", "id": "cancel", "text": "Cancel", "on_click": "login.cancel"},
                "row": 5,
                "column": 0,
            },
            {
                "item": {
                    "type": "button",
                    "id": "sign_in",
                    "text": "Sign in",
                    "on_click": "login.submit",
                    "collect": ["username", "password", "remember", "color"],
                },
                "row": 5,
                "column": 1,
                "align": "right",
            },
        ],
    }
}

TEST_STAND = {
    "item": {
        "type": "horizontal_layout",
        "id": "stand",
        "items": [
            # Small widgets on the left
            {
                "item": {
                    "type": "vertical_layout",
                    "id": "small_widgets",
                    "items": [
                        {
                            "item": {"type": "label", "id": "title", "text": "UI DSL builder test stand"},
                            "align": "center",
                        },
                        # Label: align, wrap and link
                        {"item": {"type": "label", "id": "labels_header", "text": "<b>Labels</b>", "format": "rich"}},
                        {
                            "item": {
                                "type": "grid_layout",
                                "id": "labels",
                                "items": [
                                    {
                                        "item": {"type": "label", "id": "label_left", "text": "Left", "align": "left"},
                                        "row": 0,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "label_center",
                                            "text": "Center",
                                            "align": "center",
                                        },
                                        "row": 0,
                                        "column": 1,
                                        "align": "center",
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "label_right",
                                            "text": "Right",
                                            "align": "right",
                                        },
                                        "row": 0,
                                        "column": 2,
                                        "align": "right",
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "label_wrap",
                                            "text": "Wrapped label: this long text must be split into several lines "
                                            "instead of stretching the window horizontally.",
                                            "wrap": True,
                                        },
                                        "row": 1,
                                        "column": 0,
                                        "column_span": 3,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "label_link",
                                            "text": 'Label with a <a href="details">link</a>',
                                            "format": "rich",
                                            "on_link": "stand.link",
                                        },
                                        "row": 2,
                                        "column": 0,
                                        "column_span": 3,
                                    },
                                ],
                            }
                        },
                        # TextButton and ColorButton
                        {"item": {"type": "label", "id": "buttons_header", "text": "<b>Buttons</b>"}},
                        {
                            "item": {
                                "type": "horizontal_layout",
                                "id": "buttons",
                                "items": [
                                    {
                                        "item": {
                                            "type": "button",
                                            "id": "button",
                                            "text": "Text button",
                                            "on_click": "stand.click",
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "color_picker",
                                            "id": "color_default",
                                            "on_change": "stand.color",
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "color_picker",
                                            "id": "color_opaque",
                                            "r": 220,
                                            "g": 50,
                                            "b": 50,
                                            "on_change": "stand.color",
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "color_picker",
                                            "id": "color_alpha",
                                            "r": 0,
                                            "g": 120,
                                            "b": 215,
                                            "a": 100,
                                            "alpha": True,
                                            "on_change": "stand.color",
                                        }
                                    },
                                ],
                            }
                        },
                        # TextInput: text and placeholder; on_edit on every change, on_submit on Enter
                        {"item": {"type": "label", "id": "inputs_header", "text": "<b>Text inputs</b>"}},
                        {
                            "item": {
                                "type": "grid_layout",
                                "id": "inputs",
                                "items": [
                                    {
                                        "item": {"type": "label", "id": "input_text_label", "text": "With text:"},
                                        "row": 0,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "text_input",
                                            "id": "input_text",
                                            "text": "Initial text",
                                            "on_edit": "stand.text_edit",
                                            "on_submit": "stand.text_submit",
                                        },
                                        "row": 0,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "input_placeholder_label",
                                            "text": "Placeholder:",
                                        },
                                        "row": 1,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "text_input",
                                            "id": "input_placeholder",
                                            "text": "",
                                            "placeholder": "Type something",
                                            "on_submit": "stand.text_submit",
                                        },
                                        "row": 1,
                                        "column": 1,
                                    },
                                ],
                            }
                        },
                        # Checkbox: all states
                        {"item": {"type": "label", "id": "checkboxes_header", "text": "<b>Checkboxes</b>"}},
                        {
                            "item": {
                                "type": "grid_layout",
                                "id": "checkboxes",
                                "items": [
                                    {
                                        "item": {
                                            "type": "checkbox",
                                            "id": "cb_unchecked",
                                            "state": "unchecked",
                                            "on_change": "stand.check",
                                        },
                                        "row": 0,
                                        "column": 0,
                                    },
                                    {
                                        "item": {"type": "label", "id": "cb_unchecked_label", "text": "Unchecked"},
                                        "row": 0,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "checkbox",
                                            "id": "cb_partial",
                                            "state": "partially_checked",
                                            "on_change": "stand.check",
                                        },
                                        "row": 0,
                                        "column": 2,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "cb_partial_label",
                                            "text": "Partially checked",
                                        },
                                        "row": 0,
                                        "column": 3,
                                    },
                                    {
                                        "item": {
                                            "type": "checkbox",
                                            "id": "cb_checked",
                                            "state": "checked",
                                            "on_change": "stand.check",
                                        },
                                        "row": 0,
                                        "column": 4,
                                    },
                                    {
                                        "item": {"type": "label", "id": "cb_checked_label", "text": "Checked"},
                                        "row": 0,
                                        "column": 5,
                                    },
                                ],
                            }
                        },
                        # Slider: orientations, range, step, tracking; grid row_span
                        {"item": {"type": "label", "id": "bind_header", "text": "<b>Bindings</b>"}},
                        {
                            "item": {
                                "type": "horizontal_layout",
                                "id": "bind_pair",
                                "items": [
                                    {
                                        "item": {
                                            "type": "slider",
                                            "id": "bind_slider",
                                            "orientation": "horizontal",
                                            "min_value": 0.0,
                                            "max_value": 10.0,
                                            "value": 2.5,
                                            "decimals": 1,
                                            "while_dragging": True,
                                            "on_change": "stand.bind_slider",
                                            "bind": {"value": {"from": "bind_input"}},
                                        },
                                        "align": "fill",
                                    },
                                    {
                                        "item": {
                                            "type": "number_input_float",
                                            "id": "bind_input",
                                            "min_value": 0.0,
                                            "max_value": 10.0,
                                            "value": 2.5,
                                            "decimals": 1,
                                            "bind": {"value": {"from": "bind_slider"}},
                                        }
                                    },
                                ],
                            },
                            "align": "fill",
                        },
                        {
                            "item": {
                                "type": "checkbox",
                                "id": "bind_enable",
                                "text": "Enable the button",
                                "state": "checked",
                            }
                        },
                        {"item": {"type": "label", "id": "bind_text", "bind": {"text": "Size: {bind_slider} Å"}}},
                        {
                            "item": {
                                "type": "button",
                                "id": "bind_button",
                                "text": "Enabled by the checkbox",
                                "bind": {"enabled": {"when": "bind_enable", "equals": "checked"}},
                            }
                        },
                        {"item": {"type": "label", "id": "sliders_header", "text": "<b>Sliders</b>"}},
                        {
                            "item": {
                                "type": "grid_layout",
                                "id": "sliders",
                                "items": [
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "slider_h_label",
                                            "text": "Horizontal 0..100, step 5:",
                                        },
                                        "row": 0,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "slider",
                                            "id": "slider_h",
                                            "orientation": "horizontal",
                                            "min_value": 0,
                                            "max_value": 100,
                                            "value": 30,
                                            "step": 5,
                                            "on_change": "stand.slider",
                                        },
                                        "row": 0,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "slider_neg_label",
                                            "text": "Horizontal -50..50, tracking:",
                                        },
                                        "row": 1,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "slider",
                                            "id": "slider_neg",
                                            "orientation": "horizontal",
                                            "min_value": -50,
                                            "max_value": 50,
                                            "value": 0,
                                            "while_dragging": True,
                                            "on_change": "stand.slider",
                                        },
                                        "row": 1,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "slider",
                                            "id": "slider_v",
                                            "orientation": "vertical",
                                            "min_value": 0,
                                            "max_value": 10,
                                            "value": 7,
                                            "on_change": "stand.slider",
                                        },
                                        "row": 0,
                                        "column": 2,
                                        "row_span": 2,
                                        "align": "center",
                                    },
                                ],
                            }
                        },
                        # NumberInputInt and NumberInputFloat: range, step, prefix and suffix
                        {"item": {"type": "label", "id": "numbers_header", "text": "<b>Number inputs</b>"}},
                        {
                            "item": {
                                "type": "grid_layout",
                                "id": "numbers",
                                "items": [
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "number_int_label",
                                            "text": "Integer 0..10, step 2:",
                                        },
                                        "row": 0,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "number_input_int",
                                            "id": "number_int",
                                            "min_value": 0,
                                            "max_value": 10,
                                            "value": 4,
                                            "step": 2,
                                            "on_change": "stand.number",
                                        },
                                        "row": 0,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "number_float_label",
                                            "text": "Float -1..1, 3 decimals:",
                                        },
                                        "row": 1,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "number_input_float",
                                            "id": "number_float",
                                            "min_value": -1,
                                            "max_value": 1,
                                            "value": 0.125,
                                            "step": 0.005,
                                            "decimals": 3,
                                            "on_change": "stand.number",
                                        },
                                        "row": 1,
                                        "column": 1,
                                    },
                                    {
                                        "item": {
                                            "type": "label",
                                            "id": "number_affix_label",
                                            "text": "Prefix and suffix:",
                                        },
                                        "row": 2,
                                        "column": 0,
                                    },
                                    {
                                        "item": {
                                            "type": "number_input_float",
                                            "id": "number_affix",
                                            "min_value": 0,
                                            "max_value": 1000,
                                            "value": 1.5,
                                            "step": 0.1,
                                            "decimals": 1,
                                            "prefix": "~",
                                            "suffix": " Å",
                                            "on_change": "stand.number",
                                        },
                                        "row": 2,
                                        "column": 1,
                                    },
                                ],
                            }
                        },
                        {"item": {"type": "space", "id": "after_small_widgets", "size": 1}},
                        # Widget.enabled
                        {"item": {"type": "label", "id": "disabled_header", "text": "<b>Disabled widgets</b>"}},
                        {
                            "item": {
                                "type": "horizontal_layout",
                                "id": "disabled",
                                "items": [
                                    {
                                        "item": {
                                            "type": "button",
                                            "id": "disabled_button",
                                            "text": "Button",
                                            "enabled": False,
                                            # Never sent: a disabled button cannot be clicked.
                                            "on_click": "stand.click",
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "color_picker",
                                            "id": "disabled_color",
                                            "r": 220,
                                            "g": 50,
                                            "b": 50,
                                            "enabled": False,
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "text_input",
                                            "id": "disabled_input",
                                            "text": "Read only",
                                            "enabled": False,
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "checkbox",
                                            "id": "disabled_checkbox",
                                            "state": "checked",
                                            "enabled": False,
                                        }
                                    },
                                    {
                                        "item": {
                                            "type": "number_input_int",
                                            "id": "disabled_number",
                                            "min_value": 0,
                                            "max_value": 10,
                                            "value": 5,
                                            "enabled": False,
                                        }
                                    },
                                ],
                            }
                        },
                        # Widget.collect: the current values of other widgets in the payload
                        {"item": {"type": "label", "id": "collect_header", "text": "<b>Collect</b>"}},
                        {
                            "item": {
                                "type": "button",
                                "id": "collect",
                                "text": "Collect values",
                                "on_click": "stand.collect",
                                "collect": [
                                    "input_text",
                                    "cb_partial",
                                    "slider_h",
                                    "number_int",
                                    "number_float",
                                    "color_alpha",
                                    "disabled_input",
                                ],
                            }
                        },
                        # Layout item alignment; one action for all three, the payload id tells them apart
                        {"item": {"type": "label", "id": "align_header", "text": "<b>Layout alignment</b>"}},
                        {
                            "item": {"type": "button", "id": "align_left", "text": "Left", "on_click": "stand.align"},
                            "align": "left",
                        },
                        {
                            "item": {
                                "type": "button",
                                "id": "align_center",
                                "text": "Center",
                                "on_click": "stand.align",
                            },
                            "align": "center",
                        },
                        {
                            "item": {
                                "type": "button",
                                "id": "align_right",
                                "text": "",
                                "icon": "next-style.png",
                                "on_click": "stand.align",
                            },
                            "align": "right",
                        },
                    ],
                }
            },
            # Table on the right
            {
                "item": {
                    "type": "vertical_layout",
                    "id": "table_column",
                    "items": [
                        # Table: headers; the rows are added by TEST_STAND_CONTENT
                        {"item": {"type": "label", "id": "table_header", "text": "<b>Table</b>"}},
                        {
                            "item": {
                                "type": "table",
                                "id": "best_table",
                                "headers": ["Element", "X", "Y", "Z"],
                                "editable": True,
                                "on_cell_change": "tabel_item_changed",
                                "on_rows_delete": "table_rows_deleted",
                            }
                        },
                        # Tree: headers; the nodes are added by TEST_STAND_CONTENT
                        {"item": {"type": "label", "id": "tree_header", "text": "<b>Tree</b>"}},
                        {
                            "item": {
                                "type": "tree",
                                "id": "tree",
                                "headers": ["Name", "Type"],
                            }
                        },
                        {"item": {"type": "space", "id": "right_space", "size": 1}},
                    ],
                }
            },
        ],
    }
}

# The content of the table and the tree is kept only by the Qt widgets, so it is added by a patch after the build.
TEST_STAND_CONTENT = [
    # Table: rows, a short row
    {
        "op": "insert_rows",
        "id": "best_table",
        "rows": [
            ["O", "0.000", "0.000", "0.117"],
            ["H", "0.000", "0.757", "-0.467"],
            ["H", "0.000", "-0.757", "-0.467"],
            ["Short row"],
        ],
    },
    # Tree: nested nodes, expanded and collapsed, disabled, a short row
    {
        "op": "insert_nodes",
        "id": "tree",
        "nodes": [
            {
                "cells": ["water.xyz", "File"],
                "expanded": True,
                "children": [
                    {
                        "cells": ["H2O", "Molecule"],
                        "expanded": True,
                        "children": [
                            {"cells": ["Coordinates", "Atomic coordinates"]},
                            {"cells": ["Short row"]},
                        ],
                        "enabled": False,
                    },
                ],
            },
            {
                "cells": ["benzene.log", "File"],
                "children": [{"cells": ["C6H6", "Molecule"]}],
            },
        ],
    },
]

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    for file in DIR.RESOURCES.glob("*.rcc"):
        QResource.registerResource(str(file))

    styles = QFile(":/core/styles/stylesheets.qss")
    if styles.open(QFile.OpenModeFlag.ReadOnly | QFile.OpenModeFlag.Text):
        stylesheet = styles.readAll().data().decode("utf-8")  # type: ignore[union-attr]
        app.setStyleSheet(stylesheet)
        styles.close()

    root = Root.model_validate(TEST_STAND)
    builder = Builder(Path().cwd() / "tmp", emit=print)
    widget = builder.build(root)
    builder.patch(TEST_STAND_CONTENT)
    widget.setWindowTitle("UI DSL test stand")
    widget.show()

    sys.exit(app.exec())
