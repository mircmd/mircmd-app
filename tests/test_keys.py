"""Keys as extensions see them: key is what the layout gives, code is the physical key."""

import sys

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from mir_commander.sdk.key_codes import native_code
from mir_commander.sdk.keys import key_names


def key_event(qt_key: int, text: str, code: str, modifiers=Qt.KeyboardModifier.NoModifier) -> QKeyEvent:
    """A key event as Qt makes it from the system's one on this platform."""
    native = native_code(code)
    scan, virtual = (0, native) if sys.platform == "darwin" else (native, 0)
    return QKeyEvent(QEvent.Type.KeyPress, qt_key, modifiers, scan, virtual, 0, text)


def test_the_code_is_the_place_on_the_keyboard_whatever_the_layout(qapp):
    assert key_names(key_event(Qt.Key.Key_A, "a", "KeyA")) == ("a", "KeyA")
    assert key_names(key_event(0x421, "с", "KeyC")) == ("с", "KeyC")  # Russian: Cyrillic ES on the place of C
    assert key_names(key_event(Qt.Key.Key_A, "a", "KeyQ")) == ("a", "KeyQ")  # French: A on the place of Q
    assert key_names(key_event(Qt.Key.Key_Shift, "", "ShiftRight")) == ("Shift", "ShiftRight")
    assert key_names(key_event(Qt.Key.Key_Left, "", "ArrowLeft")) == ("ArrowLeft", "ArrowLeft")


def test_a_key_without_a_known_code(qapp):
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F13, Qt.KeyboardModifier.NoModifier, 0x7FFF, 0x7FFF, 0, "")
    assert key_names(event) == ("Unidentified", "Unidentified")
