"""Extension packages, and import and export by extension processes (docs/extensions/README.md)."""

import gc
import logging
import os
import stat
import sys
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QLocale

from mir_commander import __version__
from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.file_exporter import FileExporter
from mir_commander.extensions.file_importer import FileImporter
from mir_commander.extensions.process.package import platform_key
from mir_commander.extensions.process.process import ExtensionProcess, locale
from mir_commander.item import Item
from mir_commander.node_data import ARENAS, NodeData
from tests.helpers import ABORTED, make_package, pump

IMPORTER = {"file_importer": {"extensions": [".test"]}}
FORMATS = {
    "file_exporter": {
        "formats": [
            {"id": "text", "name": "Text", "extensions": ["txt"], "supported_node_types": ["test:root"]},
            {"id": "fail", "name": "Fail", "extensions": ["txt"], "supported_node_types": ["test:root"]},
            {"id": "hang", "name": "Hang", "extensions": ["txt"], "supported_node_types": ["test:root"]},
        ]
    }
}


def manager(root: Path) -> ExtensionsManager:
    extensions = ExtensionsManager()
    extensions.load_extensions(root)
    return extensions


def run_import(importer: FileImporter, path: Path) -> tuple[Item | None, str, list[str]]:
    job = importer.import_file(path)
    result: list = []
    job.finished.connect(lambda root, error, messages: result.extend([root, error, messages]))
    job.start()
    assert pump(lambda: bool(result))
    return result[0], result[1], result[2]


def write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


# --- packages ---------------------------------------------------------------------------------------------
def test_a_package_is_loaded_with_its_executable(tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    importers = list(manager(tmp_path).get_file_importers())
    assert [e.manifest.metadata.id for e in importers] == ["test:importer"]
    assert importers[0].executable.stem == "importer" and importers[0].extensions == [".test"]


def spoil_executable(package: Path):
    """What makes a file not executable: its permissions, on Windows its name."""
    if sys.platform == "win32":
        manifest = package / "manifest.yaml"
        manifest.write_text(manifest.read_text().replace("importer.exe", "importer.cmd"))
        executable(package).rename(executable(package).with_suffix(".cmd"))
    else:
        executable(package).chmod(0o644)


def link_outside(package: Path):
    if sys.platform == "win32":  # a symbolic link needs a right which users do not have
        import _winapi

        _winapi.CreateJunction(str(package.parents[1]), str(package / "outside"))
    else:
        (package / "outside").symlink_to("/tmp")


def executable(package: Path) -> Path:
    return next((package / "bin" / platform_key()).glob("importer*"))


@pytest.mark.parametrize(
    "spoil, error",
    [
        (spoil_executable, "not executable"),
        (lambda package: executable(package).unlink(), "is missing"),
        (link_outside, "links outside the package"),
    ],
)
def test_broken_packages_are_not_loaded(tmp_path, caplog, spoil, error):
    spoil(make_package(tmp_path, "file_importer", "importer.py", IMPORTER))
    with caplog.at_level(logging.ERROR):
        assert list(manager(tmp_path).get_file_importers()) == []
    assert error in caplog.text


def test_a_broken_package_does_not_stop_the_others(tmp_path, caplog):
    """Every package is loaded on its own: unreadable files of one are its error, not the end of the loading."""
    make_package(tmp_path, "icons", "", {"icons": {"node_types": {"test:root": "root.svg"}}}, name="a_no_icon")
    not_utf8 = tmp_path / "test" / "b_not_utf8"
    not_utf8.mkdir()
    (not_utf8 / "manifest.yaml").write_bytes(b"type: \xff\n")
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)  # read after the broken ones
    with caplog.at_level(logging.ERROR):
        extensions = manager(tmp_path)
    assert [e.manifest.metadata.id for e in extensions.get_file_importers()] == ["test:importer"]
    assert "the icon root.svg is missing" in caplog.text and str(not_utf8 / "manifest.yaml") in caplog.text


def test_an_executable_for_another_platform_only(tmp_path, caplog):
    package = make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    other = "linux-arm64" if platform_key() != "linux-arm64" else "macos-arm64"
    manifest = (package / "manifest.yaml").read_text().replace(platform_key(), other)
    (package / "manifest.yaml").write_text(manifest)
    assert list(manager(tmp_path).get_file_importers()) == []
    assert f"no executable for {platform_key()}" in caplog.text


def test_the_id_comes_from_the_directories(tmp_path, caplog):
    """<publisher>/<name>/ gives the id "<publisher>:<name>": it is not written in the manifest."""
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="good")
    with_id = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="with_id")
    manifest = with_id / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("metadata:\n", "metadata:\n  id: test:other\n"))
    if sys.platform != "win32":  # where a name cannot have a colon
        colon = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="col")
        colon.rename(colon.parent / "a:b")
    with caplog.at_level(logging.ERROR):
        importers = list(manager(tmp_path).get_file_importers())
    assert [e.manifest.metadata.id for e in importers] == ["test:good"]
    assert "metadata.id is not written" in caplog.text
    assert sys.platform == "win32" or "':' separates the parts of the id" in caplog.text


def test_a_package_for_a_newer_host_is_not_loaded(tmp_path, caplog):
    newer = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="newer")
    manifest = newer / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("min_host_version: 0.3.0", "min_host_version: 99.0.0"))
    missing = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="missing")
    manifest = missing / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("min_host_version: 0.3.0\n", ""))
    with caplog.at_level(logging.ERROR):
        assert list(manager(tmp_path).get_file_importers()) == []
    assert f"needs Mir Commander 99.0.0 or newer, this is {__version__}" in caplog.text
    assert "min_host_version" in caplog.text


def test_the_version_of_a_package_is_major_minor_patch(tmp_path, caplog):
    package = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="loose")
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("version: 1.0.0", "version: '1.0'"))
    with caplog.at_level(logging.ERROR):
        assert list(manager(tmp_path).get_file_importers()) == []
    assert "metadata.version" in caplog.text


def test_an_executable_is_for_a_known_platform(tmp_path, caplog):
    package = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="mac")
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("executable:\n", "executable:\n  macos-universal: bin/x\n"))
    with caplog.at_level(logging.ERROR):
        assert list(manager(tmp_path).get_file_importers()) == []
    assert "macos-universal" in caplog.text


def test_unknown_fields_and_capabilities(tmp_path, caplog):
    make_package(tmp_path, "program", "program.py", {"program": {"supported_node_types": ["t"], "surface": "gpu"}})
    make_package(
        tmp_path,
        "program",
        "program.py",
        {"program": {"supported_node_types": ["t"], "capabilities": ["image.save"]}},
        name="other",
    )
    extensions = manager(tmp_path)
    assert not [p for p in extensions.get_programs() if p.manifest.metadata.publisher == "test"]
    assert "surface" in caplog.text and "unknown capabilities" in caplog.text


def test_the_manifest_matches_its_type(tmp_path, caplog):
    package = make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="extra")
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("publisher: test", "publisher: test\n  homepage: x"))
    make_package(tmp_path, "file_importer", "importer.py", {**IMPORTER, **FORMATS}, name="two")
    make_package(tmp_path, "file_exporter", "exporter.py", {}, name="none")
    with caplog.at_level(logging.ERROR):
        extensions = manager(tmp_path)
    assert list(extensions.get_file_importers()) == [] and list(extensions.get_file_exporters()) == []
    assert "homepage" in caplog.text and "not ['file_exporter', 'file_importer']" in caplog.text
    assert "has the section file_exporter, not none" in caplog.text


def test_reload_tells_changed_and_removed(tmp_path):
    importer = make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    make_package(tmp_path, "file_exporter", "exporter.py", FORMATS)
    extensions = manager(tmp_path)
    calls: list = []
    extensions.reload_callbacks.append(lambda changed, removed: calls.append((changed, removed)))
    extensions.reload()
    assert calls == [(set(), set())]
    (importer / "manifest.yaml").write_text(
        (importer / "manifest.yaml").read_text().replace("version: 1.0.0", "version: 2.0.0")
    )
    for path in (tmp_path / "test" / "exporter").rglob("*"):
        if path.is_file():
            path.unlink()
    extensions.reload()
    assert calls[-1] == ({"test:importer"}, {"test:exporter"})
    (importer / "data.txt").write_text("a resource")  # any file of the package counts, not only the executable
    extensions.reload()
    assert calls[-1] == ({"test:importer"}, set())


def test_import_builds_nodes_from_the_buffers_without_a_copy(qapp, tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    root, error, messages = run_import(FileImporter(manager(tmp_path)), write(tmp_path / "a.test", "NODES 300\n"))
    assert error == "" and root is not None and messages == ["Format: test"]
    assert (root.text(), root.get_type(), bytes(root.get_data())) == ("root", "test:root", b"root")
    leaves = [cast(Item, root.child(i)) for i in range(root.rowCount())]
    assert len(leaves) == 301 and bytes(leaves[7].get_data()) == b"leaf7" and leaves[-1].get_node_data().size == 0
    # all of them in the one buffer the importer wrote, which is an arena now
    segments = {leaf.get_node_data().segment for leaf in leaves[:-1]} | {root.get_node_data().segment}
    assert len(segments) == 1 and None not in segments


def test_an_imported_arena_is_freed_with_its_nodes(qapp, tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    root, _, _ = run_import(FileImporter(manager(tmp_path)), write(tmp_path / "a.test", "BIG\n"))
    assert root is not None and bytes(root.get_data())[-4:] == b"tail"
    before = len(ARENAS.stats())
    del root
    gc.collect()
    assert len(ARENAS.stats()) == before - 1  # its own arena, returned to the system


def test_importers_are_tried_by_extension_first_then_the_others(qapp, tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", {"file_importer": {"extensions": [".xyz"]}}, name="other")
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="mine")
    importer = FileImporter(manager(tmp_path))
    assert [e.manifest.metadata.id for e in importer.candidates(Path("x.TEST"))] == ["test:mine", "test:other"]
    root, error, _ = run_import(importer, write(tmp_path / "x.test", "NOTMINE\n"))
    assert root is None and error == "The file format is not recognized"


def test_failures_of_importers(qapp, tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    importer = FileImporter(manager(tmp_path))
    _, error, _ = run_import(importer, write(tmp_path / "e.test", "ERROR\n"))
    assert error == "test:importer: broken file"
    _, error, _ = run_import(importer, write(tmp_path / "c.test", "CRASH\n"))
    assert f"test:importer: {ABORTED}" in error
    _, error, _ = run_import(importer, write(tmp_path / "b.test", "BADNODE\n"))
    assert "invalid" in error and "not aligned" in error
    _, error, _ = run_import(FileImporter(ExtensionsManager()), tmp_path / "b.test")
    assert error == "No file importers found"


def test_an_importer_cannot_release_the_buffers_of_its_nodes(qapp, tmp_path, caplog):
    """The buffers become the arenas of the nodes once the importer has exited."""
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    root, error, _ = run_import(FileImporter(manager(tmp_path)), write(tmp_path / "r.test", "RELEASE\n"))
    assert error == "" and root is not None and bytes(root.get_data()) == b"kept"
    assert "file_importer extensions cannot release buffers" in caplog.text


def test_a_file_name_that_cannot_be_sent_is_an_error(qapp, tmp_path):
    """A name that is not UTF-8 (possible on Linux) cannot go into JSON: the import fails instead of waiting."""
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    root, error, _ = run_import(FileImporter(manager(tmp_path)), tmp_path / "\udcff.test")
    assert root is None and "the import request cannot be encoded" in error


def test_the_process_gets_the_users_environment_without_the_hosts_packaging(qapp, tmp_path, monkeypatch):
    for name in ("LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "PYTHONPATH", "MIRCMD_TEST_KEPT"):
        monkeypatch.setenv(name, "/somewhere")
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    _, _, messages = run_import(FileImporter(manager(tmp_path)), write(tmp_path / "env.test", "ENV\n"))
    channel = "MIRCMD_IPC_IN MIRCMD_IPC_OUT" if sys.platform == "win32" else "MIRCMD_IPC_FD"
    assert messages == [f"{channel} MIRCMD_TEST_KEPT"]


def test_unknown_and_denied_messages(qapp, tmp_path):
    """A message the protocol does not have is "unknown"; one of another kind of extension is "denied"."""
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    _, _, messages = run_import(FileImporter(manager(tmp_path)), write(tmp_path / "u.test", "UNKNOWN\n"))
    assert messages == ["unknown denied"]


def test_hello_names_the_host_and_takes_the_features_of_the_extension(qapp, monkeypatch):
    process = ExtensionProcess("test:x", Path("/bin/true"), "file_importer", Path("/"), 1)
    monkeypatch.setattr(process, "send", lambda message: True)  # no channel: nothing is started
    QLocale.setDefault(QLocale("ru_RU"))
    try:
        assert locale() == "ru-RU"
    finally:
        QLocale.setDefault(QLocale.c())
    assert locale() == "en-US"  # the C locale of Qt
    process._on_message({"type": "hello", "protocol": 1, "sdk": "test", "features": ["theme", 7]})
    assert process.features == {"theme"} and not process._failure


def test_an_import_is_cancelled(qapp, tmp_path):
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER)
    job = FileImporter(manager(tmp_path)).import_file(write(tmp_path / "h.test", "HANG\n"))
    result: list = []
    job.finished.connect(lambda root, error, messages: result.extend([root, error]))
    job.start()
    pump(lambda: False, 0.3)
    assert not result  # no time limit: it waits
    job.cancel()
    assert pump(lambda: bool(result)) and result == [None, "Import cancelled"]


# --- export -------------------------------------------------------------------------------------------------
def export(tmp_path: Path, format_id: str, target: Path, cancel: bool = False) -> str:
    make_package(tmp_path, "file_exporter", "exporter.py", FORMATS)
    exporter = FileExporter(manager(tmp_path))
    item = Item("root", "test:root", b"root data")
    item.appendRow(Item("child", "test:leaf", NodeData.from_bytes(b"child data")))
    job = exporter.export_file(item, "test:exporter", format_id, target, {})
    result: list = []
    job.finished.connect(result.append)
    job.start()
    if cancel:
        pump(lambda: False, 0.3)
        job.cancel()
    assert pump(lambda: bool(result))
    return result[0]


def test_export_writes_the_subtree(qapp, tmp_path):
    target = tmp_path / "out.txt"
    assert export(tmp_path, "text", target) == ""
    lines = target.read_text().splitlines()
    assert lines == ["settings {}", "root test:root root data", "child test:leaf child data", "outside denied"]
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []  # no temporary file is left


@pytest.mark.skipif(sys.platform == "win32", reason="no such permissions on Windows")
def test_an_exported_file_gets_the_usual_permissions(qapp, tmp_path):
    umask = os.umask(0o022)
    try:
        target = tmp_path / "new.txt"
        assert export(tmp_path, "text", target) == "" and stat.S_IMODE(target.stat().st_mode) == 0o644
        target.chmod(0o640)  # replacing a file keeps its permissions
        assert export(tmp_path / "again", "text", target) == "" and stat.S_IMODE(target.stat().st_mode) == 0o640
    finally:
        os.umask(umask)


def test_a_failed_export_keeps_the_old_file(qapp, tmp_path):
    target = write(tmp_path / "out.txt", "old")
    assert export(tmp_path, "fail", target) == "cannot export"
    assert target.read_text() == "old" and [p for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_an_export_is_cancelled(qapp, tmp_path):
    target = write(tmp_path / "out.txt", "old")
    assert export(tmp_path, "hang", target, cancel=True) == "Export cancelled"
    assert target.read_text() == "old"


def test_the_process_does_not_outlive_the_channel(qapp, tmp_path):
    """An extension exits when the host closes its channel: nothing keeps running after an import."""
    make_package(tmp_path, "file_importer", "importer.py", IMPORTER, name="outlive")
    run_import(FileImporter(manager(tmp_path)), write(tmp_path / "a.test", "NODES 1\n"))
    if sys.platform == "win32":
        command, trace = "tasklist /NH /FO CSV", "outlive.exe"
    else:
        command, trace = "ps -axo command", "extensions/importer.py"
    assert not [line for line in os.popen(command).read().splitlines() if trace in line]
