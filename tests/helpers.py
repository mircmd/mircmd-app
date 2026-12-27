"""Helpers of the tests of extension processes."""

import sys
import time
from pathlib import Path
from typing import Any

import yaml
from PySide6.QtWidgets import QApplication

from mir_commander.extensions.process.package import platform_key

EXTENSIONS = Path(__file__).parent / "extensions"


def pump(condition, seconds: float = 10.0) -> bool:
    """Runs the event loop until the condition holds or the time is out."""
    app = QApplication.instance()
    assert app is not None
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)
    return condition()


def make_package(root: Path, kind: str, script: str, sections: dict[str, Any] | None = None, name: str = "") -> Path:
    """A package in root/test/<name> (its id: "test:<name>") whose executable runs tests/extensions/<script> with
    this Python; without a script there is no executable."""
    name = name or Path(script).stem
    package = root / "test" / name
    package.mkdir(parents=True)
    executables = {}
    if script:
        executables = {platform_key(): f"bin/{platform_key()}/{name}"}
        executable = package / executables[platform_key()]
        executable.parent.mkdir(parents=True)
        executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{EXTENSIONS / script}" "$@"\n')
        executable.chmod(0o755)
    manifest = {
        "type": kind,
        "protocol": 1,
        "min_host_version": "0.3.0",
        "metadata": {
            "name": name.title(),
            "version": "1.0.0",
            "publisher": "test",
            "description": "",
        },
        "executable": executables,
        **(sections or {}),
    }
    (package / "manifest.yaml").write_text(yaml.safe_dump(manifest))
    return package
