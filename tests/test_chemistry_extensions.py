"""The chemistry extensions, built in their repository next to this one (make package in each extension).

Paths: MIRCMD_CHEMISTRY_EXTENSIONS (the repository mircmd-chemistry-extensions) and MIRCMD_TEST_FILES (the files to
import); by default the layout repos/<repository> with files/ in the parent of repos/.
"""

import os
import shutil
import struct
import sys
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import Qt

from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.file_exporter import FileExporter
from mir_commander.extensions.file_importer import FileImporter
from mir_commander.extensions.process.program import ProcessProgram, ProgramProcess
from mir_commander.extensions.process.tree import walk
from mir_commander.item import Item
from tests.helpers import pump
from tests.layouts import HEADER
from tests.test_keys import key_event

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = Path(os.environ.get("MIRCMD_CHEMISTRY_EXTENSIONS", ROOT / "mircmd-chemistry-extensions"))
FILES = Path(os.environ.get("MIRCMD_TEST_FILES", ROOT.parent / "files"))
PACKAGES = {name: REPOSITORY / name / "target" / "package" for name in ("files-importer", "files-exporter")}
PROGRAMS = {name: REPOSITORY / name / "target" / "package" for name in ("cartesian-editor", "molecular-visualizer")}
COORDINATES = "mircmd:chemistry:atomic_coordinates"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="extension processes are not supported on Windows"),
    pytest.mark.skipif(
        not all(p.is_dir() for p in PACKAGES.values()) or not FILES.is_dir(),
        reason="build the packages: make package in files-importer and files-exporter; files/ is needed",
    ),
]


@pytest.fixture
def extensions(tmp_path) -> ExtensionsManager:
    for name, package in {**PACKAGES, **PROGRAMS}.items():
        if package.is_dir():
            shutil.copytree(package, tmp_path / "mircmd" / name, symlinks=True)
    manager = ExtensionsManager()
    manager.load_extensions(tmp_path)
    return manager


def imported(extensions: ExtensionsManager, path: Path) -> Item:
    job = FileImporter(extensions).import_file(path)
    result: list = []
    job.finished.connect(lambda root, error, messages: result.extend([root, error]))
    job.start()
    assert pump(lambda: bool(result), 60)
    assert result[1] == "", result[1]
    return cast(Item, result[0])


def coordinates(root: Item) -> Item:
    return next(item for item in walk(root) if item.get_type() == COORDINATES)


def test_import_of_xyz(qapp, extensions):
    root = imported(extensions, FILES / "water.xyz")
    assert root.get_type() == "mircmd:chemistry:molecule"
    data = bytes(coordinates(root).get_data())
    magic, version, _, atoms, _ = struct.unpack_from("<4sHHII", data)
    assert (magic, version, atoms) == (b"MCAC", 1, 3)


def test_a_trajectory_shares_arenas(qapp, extensions):
    root = imported(extensions, FILES / "simulation.pos_00.xyz")
    segments = {item.get_node_data().segment for item in walk(root) if item.get_node_data().size}
    assert sum(1 for _ in walk(root)) > 900 and len(segments) <= 2  # packed into the importer's buffers


def test_xyz_export_round_trip(qapp, extensions, tmp_path):
    root = imported(extensions, FILES / "c60.xyz")  # the root owns its children: kept while they are used
    original = coordinates(root)
    target = tmp_path / "c60.xyz"
    job = FileExporter(extensions).export_file(original, "mircmd:files-exporter", "xyz", target, {"title": "C60"})
    errors: list[str] = []
    job.finished.connect(errors.append)
    job.start()
    assert pump(lambda: bool(errors), 60) and errors == [""]
    assert target.read_text().splitlines()[1] == "C60"
    again = imported(extensions, target)
    assert bytes(coordinates(again).get_data()) == bytes(original.get_data())


@pytest.mark.parametrize("program", ["cartesian-editor", "molecular-visualizer"])
def test_a_program_draws_a_frame(qapp, extensions, program):
    if not PROGRAMS[program].is_dir():
        pytest.skip(f"build the package: make package in {program}")
    extension = next(p for p in extensions.get_programs() if p.path.name == program)
    root = imported(extensions, FILES / "water.xyz")
    window = ProcessProgram(item=coordinates(root), package=extension.package)
    view = window.view
    view.resize(200, 150)
    view.show()
    assert pump(lambda: view.state == "running" and view.frame is not None, 60), view.state
    assert view.frame is not None
    w, h, _, offset = view.frame
    pixels = struct.unpack_from(f"<{w * h}I", window.frame.view(offset, w * h * 4))
    assert len(set(pixels)) > 1  # something is drawn
    window.close_event()
    ProgramProcess.stop_all()


def test_an_edit_in_the_cartesian_editor_reaches_the_visualizer(qapp, extensions):
    """Two processes on one node: the editor writes into it while the visualizer leases it for its scene."""
    if not all(package.is_dir() for package in PROGRAMS.values()):
        pytest.skip("build the packages: make package in cartesian-editor and molecular-visualizer")
    programs = {p.path.name: p.package for p in extensions.get_programs()}
    root = imported(extensions, FILES / "water.xyz")  # its children live while it does
    item = coordinates(root)
    editor = ProcessProgram(item=item, package=programs["cartesian-editor"])
    visualizer = ProcessProgram(item=item, package=programs["molecular-visualizer"])
    editor.node_changed_signal.connect(visualizer.node_changed_event)  # what the MDI area does
    for window in (editor, visualizer):
        window.view.resize(300, 200)
        window.view.show()
    assert pump(lambda: all(w.view.state == "running" and w.view.frame is not None for w in (editor, visualizer)), 60)
    version = item.get_version()
    # the first row is selected: typing starts an edit of its symbol, Enter commits it
    for qt_key, text, code in ((Qt.Key.Key_C, "C", "KeyC"), (Qt.Key.Key_Return, "\r", "Enter")):
        editor.view.keyPressEvent(key_event(qt_key, text, code))
        pump(lambda: False, 0.3)  # frames of the editor
    assert pump(lambda: item.get_version() == version + 1, 10)
    assert struct.unpack_from("<3i", item.get_data(), HEADER.size) == (6, 1, 1)
    assert pump(lambda: visualizer.view.inflight is None, 10) and visualizer.view.state == "running"
    for window in (editor, visualizer):
        window.close_event()
    ProgramProcess.stop_all()
