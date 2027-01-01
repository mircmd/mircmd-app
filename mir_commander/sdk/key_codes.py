"""The physical key of a key event as KeyboardEvent.code of the W3C ("KeyA", "ArrowLeft"), whatever the layout.

The key on the place of A on a US keyboard is "KeyA" on a Russian or a French layout too, so a program can bind its
shortcuts to places on the keyboard. Qt gives what the system knows about the key:

- macOS: nativeVirtualKey() is the virtual key code of the event (kVK_* of Carbon, the same on every layout);
  nativeScanCode() is 0 there.
- Linux (X11, Wayland): nativeScanCode() is the XKB key code, the evdev code (linux/input-event-codes.h) plus 8.
- Windows: nativeScanCode() is the scan code of set 1, plus 0xE000 for the keys with the E0 prefix (the arrows,
  the right Ctrl and Alt).

Only the keys of _KEYS have a code; any other is "Unidentified". Checked on Linux (X11) and Windows, Qt 6.12.
"""

import sys

from PySide6.QtGui import QKeyEvent

# code, macOS virtual key, evdev code, Windows scan code
_KEYS = [
    ("KeyA", 0x00, 30, 0x1E), ("KeyB", 0x0B, 48, 0x30), ("KeyC", 0x08, 46, 0x2E), ("KeyD", 0x02, 32, 0x20),
    ("KeyE", 0x0E, 18, 0x12), ("KeyF", 0x03, 33, 0x21), ("KeyG", 0x05, 34, 0x22), ("KeyH", 0x04, 35, 0x23),
    ("KeyI", 0x22, 23, 0x17), ("KeyJ", 0x26, 36, 0x24), ("KeyK", 0x28, 37, 0x25), ("KeyL", 0x25, 38, 0x26),
    ("KeyM", 0x2E, 50, 0x32), ("KeyN", 0x2D, 49, 0x31), ("KeyO", 0x1F, 24, 0x18), ("KeyP", 0x23, 25, 0x19),
    ("KeyQ", 0x0C, 16, 0x10), ("KeyR", 0x0F, 19, 0x13), ("KeyS", 0x01, 31, 0x1F), ("KeyT", 0x11, 20, 0x14),
    ("KeyU", 0x20, 22, 0x16), ("KeyV", 0x09, 47, 0x2F), ("KeyW", 0x0D, 17, 0x11), ("KeyX", 0x07, 45, 0x2D),
    ("KeyY", 0x10, 21, 0x15), ("KeyZ", 0x06, 44, 0x2C),
    ("Digit1", 0x12, 2, 0x02), ("Digit2", 0x13, 3, 0x03), ("Digit3", 0x14, 4, 0x04), ("Digit4", 0x15, 5, 0x05),
    ("Digit5", 0x17, 6, 0x06), ("Digit6", 0x16, 7, 0x07), ("Digit7", 0x1A, 8, 0x08), ("Digit8", 0x1C, 9, 0x09),
    ("Digit9", 0x19, 10, 0x0A), ("Digit0", 0x1D, 11, 0x0B),
    ("Minus", 0x1B, 12, 0x0C), ("Equal", 0x18, 13, 0x0D), ("BracketLeft", 0x21, 26, 0x1A),
    ("BracketRight", 0x1E, 27, 0x1B), ("Backslash", 0x2A, 43, 0x2B), ("Semicolon", 0x29, 39, 0x27),
    ("Quote", 0x27, 40, 0x28), ("Backquote", 0x32, 41, 0x29), ("Comma", 0x2B, 51, 0x33), ("Period", 0x2F, 52, 0x34),
    ("Slash", 0x2C, 53, 0x35), ("IntlBackslash", 0x0A, 86, 0x56),
    ("Enter", 0x24, 28, 0x1C), ("Escape", 0x35, 1, 0x01), ("Backspace", 0x33, 14, 0x0E), ("Tab", 0x30, 15, 0x0F),
    ("Space", 0x31, 57, 0x39), ("CapsLock", 0x39, 58, 0x3A),
    ("ShiftLeft", 0x38, 42, 0x2A), ("ShiftRight", 0x3C, 54, 0x36), ("ControlLeft", 0x3B, 29, 0x1D),
    ("ControlRight", 0x3E, 97, 0xE01D), ("AltLeft", 0x3A, 56, 0x38), ("AltRight", 0x3D, 100, 0xE038),
    ("MetaLeft", 0x37, 125, 0xE05B), ("MetaRight", 0x36, 126, 0xE05C), ("ContextMenu", 0x6E, 127, 0xE05D),
    ("Insert", 0x72, 110, 0xE052), ("Delete", 0x75, 111, 0xE053), ("Home", 0x73, 102, 0xE047), ("End", 0x77, 107, 0xE04F),
    ("PageUp", 0x74, 104, 0xE049), ("PageDown", 0x79, 109, 0xE051), ("ArrowLeft", 0x7B, 105, 0xE04B),
    ("ArrowRight", 0x7C, 106, 0xE04D), ("ArrowUp", 0x7E, 103, 0xE048), ("ArrowDown", 0x7D, 108, 0xE050),
    ("F1", 0x7A, 59, 0x3B), ("F2", 0x78, 60, 0x3C), ("F3", 0x63, 61, 0x3D), ("F4", 0x76, 62, 0x3E),
    ("F5", 0x60, 63, 0x3F), ("F6", 0x61, 64, 0x40), ("F7", 0x62, 65, 0x41), ("F8", 0x64, 66, 0x42),
    ("F9", 0x65, 67, 0x43), ("F10", 0x6D, 68, 0x44), ("F11", 0x67, 87, 0x57), ("F12", 0x6F, 88, 0x58),
    ("Numpad0", 0x52, 82, 0x52), ("Numpad1", 0x53, 79, 0x4F), ("Numpad2", 0x54, 80, 0x50), ("Numpad3", 0x55, 81, 0x51),
    ("Numpad4", 0x56, 75, 0x4B), ("Numpad5", 0x57, 76, 0x4C), ("Numpad6", 0x58, 77, 0x4D), ("Numpad7", 0x59, 71, 0x47),
    ("Numpad8", 0x5B, 72, 0x48), ("Numpad9", 0x5C, 73, 0x49), ("NumpadDecimal", 0x41, 83, 0x53),
    ("NumpadEnter", 0x4C, 96, 0xE01C), ("NumpadAdd", 0x45, 78, 0x4E), ("NumpadSubtract", 0x4E, 74, 0x4A),
    ("NumpadMultiply", 0x43, 55, 0x37), ("NumpadDivide", 0x4B, 98, 0xE035), ("NumpadEqual", 0x51, 117, 0x59),
]  # fmt: skip

_MACOS = {mac: code for code, mac, _, _ in _KEYS}
_XKB = {evdev + 8: code for code, _, evdev, _ in _KEYS}
_WINDOWS = {scan: code for code, _, _, scan in _KEYS}


def native_code(code: str, platform: str = sys.platform) -> int:
    """What Qt gives for the key of `code` on `platform`: the inverse of physical_code, for tests."""
    mac, evdev, scan = next(values for name, *values in _KEYS if name == code)
    return {"darwin": mac, "win32": scan}.get(platform, evdev + 8)


def physical_code(event: QKeyEvent) -> str:
    """The code of the key that was pressed, as KeyboardEvent.code; "Unidentified" for a key without one."""
    if sys.platform == "darwin":
        return _MACOS.get(event.nativeVirtualKey(), "Unidentified")
    table = _WINDOWS if sys.platform == "win32" else _XKB
    return table.get(event.nativeScanCode(), "Unidentified")
