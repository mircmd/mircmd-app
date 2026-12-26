import re
from pathlib import Path

from PySide6.QtGui import QIcon

file_name_sanitize_re = re.compile(r"[^\w _\-]|(\s)(?=\1+)")


def sanitize_filename(value: str) -> str:
    value = value.strip().replace(".", "_").replace(" ", "_").replace("/", "_")
    value = re.sub(file_name_sanitize_re, "", value)
    return value


def load_icon(path: Path | None) -> QIcon:
    """The icon in the file; an empty one, which takes no place, without a file."""
    return QIcon(str(path)) if path is not None else QIcon()
