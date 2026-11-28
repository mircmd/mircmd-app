"""Keys and modifiers as extensions see them, without Qt (docs/extensions/README.md, "Ввод").

Keys are named like KeyboardEvent.key of the W3C ("a", "ArrowLeft", "Enter"), modifiers are the physical keys:
on macOS Qt calls Cmd "Control" and Control "Meta", here Cmd is "meta" and Control is "ctrl" on every system.
"""

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QKeySequence

MACOS = sys.platform == "darwin"

_NAMED: dict[Qt.Key, str] = {
    Qt.Key.Key_Escape: "Escape",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backtab: "Tab",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Insert: "Insert",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_Left: "ArrowLeft",
    Qt.Key.Key_Up: "ArrowUp",
    Qt.Key.Key_Right: "ArrowRight",
    Qt.Key.Key_Down: "ArrowDown",
    Qt.Key.Key_Shift: "Shift",
    Qt.Key.Key_Control: "Meta" if MACOS else "Control",
    Qt.Key.Key_Meta: "Control" if MACOS else "Meta",
    Qt.Key.Key_Alt: "Alt",
    Qt.Key.Key_CapsLock: "CapsLock",
    **{getattr(Qt.Key, f"Key_F{n}"): f"F{n}" for n in range(1, 13)},
}

_PUNCTUATION_CODES = {
    "=": "Equal", "+": "Equal", "-": "Minus", "_": "Minus", ",": "Comma", "<": "Comma", ".": "Period",
    ">": "Period", "/": "Slash", "?": "Slash", ";": "Semicolon", ":": "Semicolon", "'": "Quote", '"': "Quote",
    "[": "BracketLeft", "{": "BracketLeft", "]": "BracketRight", "}": "BracketRight", "\\": "Backslash",
    "|": "Backslash", "`": "Backquote", "~": "Backquote", " ": "Space",
}  # fmt: skip

# The names of the shortcut format that differ from the names QKeySequence understands.
_SEQUENCE_NAMES = {
    "ArrowLeft": "Left",
    "ArrowRight": "Right",
    "ArrowUp": "Up",
    "ArrowDown": "Down",
    "Escape": "Esc",
    "Enter": "Return",
    "Delete": "Del",
    "Insert": "Ins",
    "PageUp": "PgUp",
    "PageDown": "PgDown",
    " ": "Space",
}


def modifiers(value: Qt.KeyboardModifier) -> list[str]:
    result = []
    if value & Qt.KeyboardModifier.ShiftModifier:
        result.append("shift")
    if value & Qt.KeyboardModifier.ControlModifier:
        result.append("meta" if MACOS else "ctrl")
    if value & Qt.KeyboardModifier.AltModifier:
        result.append("alt")
    if value & Qt.KeyboardModifier.MetaModifier:
        result.append("ctrl" if MACOS else "meta")
    return sorted(result)


def key_names(event: QKeyEvent) -> tuple[str, str]:
    """key and code of a key event."""
    qt_key = Qt.Key(event.key())
    if qt_key in _NAMED:
        name = _NAMED[qt_key]
        return name, name
    shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
    text = event.text()
    if Qt.Key.Key_A <= qt_key <= Qt.Key.Key_Z:
        letter = chr(qt_key)
        key = text if text.isprintable() and len(text) == 1 and text.isalpha() else letter if shift else letter.lower()
        return key, f"Key{letter}"
    if Qt.Key.Key_0 <= qt_key <= Qt.Key.Key_9:
        return (text if text.isprintable() and text else chr(qt_key)), f"Digit{chr(qt_key)}"
    if qt_key == Qt.Key.Key_Space:
        return " ", "Space"
    char = text if text.isprintable() and len(text) == 1 else chr(qt_key) if 32 <= qt_key < 0x110000 else ""
    if not char:
        return "Unidentified", "Unidentified"
    return char, _PUNCTUATION_CODES.get(chr(qt_key) if 32 <= qt_key < 128 else char, "Unidentified")


def shortcut_sequence(shortcut: str) -> QKeySequence:
    """A shortcut of the extension format ("Mod+ArrowRight") as a key sequence of Qt."""
    if not shortcut:
        return QKeySequence()
    parts = shortcut.split("+")
    if parts[-1] == "" and len(parts) > 1:  # "Mod++": the key is "+"
        parts = [*parts[:-2], "+"]
    *mods, key = parts
    qt_mods = []
    for mod in mods:
        if mod == "Mod":
            qt_mods.append("Ctrl")  # Qt's Ctrl is Cmd on macOS
        elif mod == "Ctrl":
            qt_mods.append("Meta" if MACOS else "Ctrl")
        elif mod == "Meta":
            qt_mods.append("Ctrl" if MACOS else "Meta")
        elif mod in ("Alt", "Shift"):
            qt_mods.append(mod)
        else:
            raise ValueError(f"unknown modifier {mod!r} in shortcut {shortcut!r}")
    name = _SEQUENCE_NAMES.get(key, key.upper() if len(key) == 1 else key)
    sequence = QKeySequence("+".join([*qt_mods, name]))
    if sequence.isEmpty() or not sequence.toString():  # an unknown key gives an empty text
        raise ValueError(f"unknown key {key!r} in shortcut {shortcut!r}")
    return sequence


_BUTTONS = {
    Qt.MouseButton.LeftButton: "left",
    Qt.MouseButton.RightButton: "right",
    Qt.MouseButton.MiddleButton: "middle",
}


def button(value: Qt.MouseButton) -> str | None:
    return _BUTTONS.get(value)


def buttons(value: Qt.MouseButton) -> list[str]:
    return [name for flag, name in _BUTTONS.items() if value & flag]
