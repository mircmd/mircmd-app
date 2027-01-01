"""Helpers of the tests of extension processes."""

import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import yaml
from PySide6.QtWidgets import QApplication

from mir_commander.extensions.process.package import platform_key

EXTENSIONS = Path(__file__).parent / "extensions"
# The reason of the end of a process that called abort()
ABORTED = "aborted (0xC0000409)" if sys.platform == "win32" else "killed by signal SIGABRT"


def pump(condition, seconds: float = 10.0) -> bool:
    """Runs the event loop until the condition holds or the time is out."""
    app = QApplication.instance()
    assert app is not None
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)
    return condition()


def python_executable(script: Path, executable: Path):
    """Makes an executable that runs the script with this Python, in the very process that starts it."""
    executable.parent.mkdir(parents=True)
    if sys.platform != "win32":
        executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        executable.chmod(0o755)
        return
    # Windows has no exec and starts no scripts, and the python.exe of a virtual environment runs another process.
    # So it is the base python.exe under another name, whose ._pth file and sitecustomize lead it to the script.
    base = Path(sys._base_executable)  # type: ignore[attr-defined]
    _link(base, executable)
    for library in (*base.parent.glob("python3*.dll"), *base.parent.glob("vcruntime*.dll")):
        _link(library, executable.parent / library.name)
    paths = [str(base.parent / "Lib"), str(base.parent / "DLLs"), ".", "import site"]
    version = f"python{sys.version_info.major}{sys.version_info.minor}"
    (executable.parent / f"{version}._pth").write_text("\n".join(paths), encoding="utf-8")
    (executable.parent / "sitecustomize.py").write_text(_RUN_SCRIPT.format(str(script)), encoding="utf-8")


_RUN_SCRIPT = """
import os, runpy, sys, traceback
code = 0
try:
    runpy.run_path({!r}, run_name="__main__")
except SystemExit as error:
    code = error.code or 0
except BaseException:
    traceback.print_exc()
    code = 1
sys.stdout.flush()
sys.stderr.flush()
os._exit(code)
"""


def _link(source: Path, target: Path):
    try:
        os.link(source, target)
    except OSError:  # another volume
        shutil.copy(source, target)


def make_package(root: Path, kind: str, script: str, sections: dict[str, Any] | None = None, name: str = "") -> Path:
    """A package in root/test/<name> (its id: "test:<name>") whose executable runs tests/extensions/<script> with
    this Python; without a script there is no executable."""
    name = name or Path(script).stem
    package = root / "test" / name
    package.mkdir(parents=True)
    executables = {}
    if script:
        suffix = ".exe" if sys.platform == "win32" else ""
        executables = {platform_key(): f"bin/{platform_key()}/{name}{suffix}"}
        python_executable(EXTENSIONS / script, package / executables[platform_key()])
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
