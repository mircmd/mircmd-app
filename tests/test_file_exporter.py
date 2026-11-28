from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from mir_commander.builtin_extensions.utils.data_structures.atomic_coordinates import (
    AtomicCoordinates,
    atomic_coordinates_to_bytes,
)
from mir_commander.docks.project_dock.config import TreeConfig
from mir_commander.docks.project_dock.tree_view import TreeView
from mir_commander.export_item_dialog import ExportFileDialog
from mir_commander.extensions.errors import ExtensionsManagerError, FileExporterError
from mir_commander.extensions.export_format import FileExportFormat
from mir_commander.extensions.extensions_manager import ExtensionsManager, FileExporterExtension
from mir_commander.extensions.file_exporter import FileExporter
from mir_commander.extensions.manifest import ExtensionManifest
from mir_commander.extensions.process.files import ExportJob
from mir_commander.item import Item
from mir_commander.schema_settings_widget import SchemaSettingsWidget
from tests.helpers import make_package

NODE_TYPE = "mircmd:chemistry:atomic_coordinates"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "default": ""},
        "precision": {"type": "integer", "minimum": 0, "maximum": 16, "default": 14},
    },
}


def export_format(format_id="xyz", node_type=NODE_TYPE, schema=SCHEMA):
    return FileExportFormat(
        id=format_id,
        name=format_id.upper(),
        extensions=[format_id],
        supported_node_types=[node_type],
        settings_schema=schema,
    )


def extension(extension_id="test", formats=None):
    manifest = ExtensionManifest(
        type="file_exporter",
        protocol="v1",
        metadata={
            "id": extension_id,
            "name": extension_id,
            "version": "1.0.0",
            "publisher": "mircmd",
            "description": "Test",
        },
    )
    return FileExporterExtension(
        path=Path(), manifest=manifest, enabled=True, executable=Path("exporter"), formats=formats or [export_format()]
    )


def exporter_for(*extensions):
    manager = SimpleNamespace(get_file_exporters=lambda: extensions)
    return FileExporter(manager)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def item(qapp, monkeypatch):
    monkeypatch.setattr(qapp, "icons", SimpleNamespace(get_icon_path=lambda _: None), raising=False)
    monkeypatch.setattr(qapp, "program", SimpleNamespace(get_supported_programs=lambda _: []), raising=False)
    oxygen = AtomicCoordinates(np.array([8]), np.array([1.25]), np.array([-2.5]), np.array([0.0]))
    return Item("Coordinates", NODE_TYPE, atomic_coordinates_to_bytes(oxygen))


def test_filters_by_each_format_and_enabled_state():
    first = extension(formats=[export_format(), export_format("mol", "mircmd:chemistry:molecule")])
    second = extension("disabled")
    second.enabled = False
    exporter = exporter_for(first, second)
    assert exporter.get_exporters(NODE_TYPE) == [first]
    assert [fmt.id for fmt in exporter.get_formats(first, NODE_TYPE)] == ["xyz"]
    with pytest.raises(FileExporterError):
        exporter.get_format(NODE_TYPE, "test", "mol")
    with pytest.raises(FileExporterError):
        exporter.get_format(NODE_TYPE, "disabled", "xyz")


def test_validates_settings_before_starting_the_exporter(item, tmp_path):
    exporter = exporter_for(extension())
    with pytest.raises(FileExporterError, match="precision"):
        exporter.export_file(item, "test", "xyz", tmp_path / "out.xyz", {"precision": 17})
    job = exporter.export_file(item, "test", "xyz", tmp_path / "out.xyz", {"title": "Вода"})
    assert isinstance(job, ExportJob) and job.path == tmp_path / "out.xyz"  # not started: no process yet


def test_schema_widgets_preserve_types_and_optional_fields(qapp):
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "default": "Water"},
            "number": {"type": "number", "default": 1.25},
            "enabled": {"type": "boolean", "default": False},
            "mode": {"type": "integer", "enum": [1, 2], "default": 2},
            "optional": {"type": "string"},
            "array": {"type": "array", "default": [1, 2]},
        },
    }
    widget = SchemaSettingsWidget(schema)
    assert widget.get_settings() == {"name": "Water", "number": 1.25, "enabled": False, "mode": 2, "array": [1, 2]}
    widget._fields["optional"].include.setChecked(True)
    widget._fields["optional"].widget.setText("value")
    assert widget.get_settings()["optional"] == "value"
    widget._fields["number"].widget.setText("oops")
    with pytest.raises(FileExporterError):
        widget.get_settings()


def test_complex_schema_uses_json_editor(qapp):
    widget = SchemaSettingsWidget({"type": "object", "allOf": [{"required": ["nested"]}]})
    widget._json_editor.setPlainText('{"nested":{"value":1}}')
    assert widget.get_settings() == {"nested": {"value": 1}}
    widget._json_editor.setPlainText("[]")
    with pytest.raises(FileExporterError):
        widget.get_settings()


def test_dialog_filters_formats_and_preserves_settings(item):
    exporter = exporter_for(
        extension(formats=[export_format(), export_format("abc"), export_format("mol", "mircmd:chemistry:molecule")]),
        extension("second"),
    )
    dialog = ExportFileDialog(item, exporter)
    assert dialog._extension_combo_box.count() == 2
    dialog._extension_combo_box.setCurrentIndex(dialog._extension_combo_box.findText("test"))
    assert dialog._format_combo_box.count() == 2
    dialog._format_combo_box.setCurrentIndex(dialog._format_combo_box.findText("XYZ"))
    dialog._current_settings._fields["title"].widget.setText("Changed")
    dialog._extension_combo_box.setCurrentIndex(dialog._extension_combo_box.findText("second"))
    assert dialog.get_params()[3]["title"] == ""
    dialog._extension_combo_box.setCurrentIndex(dialog._extension_combo_box.findText("test"))
    dialog._format_combo_box.setCurrentIndex(dialog._format_combo_box.findText("XYZ"))
    assert dialog.get_params()[3]["title"] == "Changed"
    assert dialog.get_params()[0].suffix == ".xyz"


def test_dialog_handles_no_exporters(item):
    dialog = ExportFileDialog(item, exporter_for())
    assert not dialog._export_button.isEnabled()
    assert dialog._error_label.text()


def test_dialog_keeps_open_on_failure_and_checks_overwrite(item, tmp_path, monkeypatch):
    calls = []
    exporter = exporter_for(extension())
    monkeypatch.setattr(exporter, "export_file", lambda *args: calls.append(args))
    dialog = ExportFileDialog(item, exporter)
    target = tmp_path / "existing.xyz"
    target.write_text("original")
    dialog._file_name_editbox.setText(str(target))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog.accept()
    assert not calls
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def fail(*args):
        raise FileExporterError("Failed to export")

    monkeypatch.setattr(exporter, "export_file", fail)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert dialog._error_label.text() == "Failed to export"
    assert target.read_text() == "original"


def test_context_menu_only_shows_export_for_supported_objects(item, qapp, monkeypatch):
    monkeypatch.setattr(qapp, "file_exporter", exporter_for(extension()), raising=False)
    monkeypatch.setattr(qapp, "project_window", SimpleNamespace(export_file=lambda _: None), raising=False)
    tree = TreeView(QStandardItemModel(), TreeConfig())
    menu = tree._build_context_menu(item)
    assert "Export..." in [action.text() for action in menu.actions()]
    unsupported = Item("Molecule", "mircmd:chemistry:molecule", b"")
    menu = tree._build_context_menu(unsupported)
    assert "Export..." not in [action.text() for action in menu.actions()]


def test_loader_rejects_duplicate_formats_and_missing_schemas(tmp_path, caplog):
    fmt = {"id": "xyz", "name": "XYZ", "extensions": ["xyz"], "supported_node_types": [NODE_TYPE]}
    make_package(tmp_path, "file_exporter", "exporter.py", {"file_exporter": {"formats": [fmt, fmt]}}, name="twice")
    schema = {**fmt, "settings_schema": "schemas/missing.json"}
    make_package(tmp_path, "file_exporter", "exporter.py", {"file_exporter": {"formats": [schema]}}, name="schema")
    manager = ExtensionsManager()
    manager.load_extensions(tmp_path)
    assert list(manager.get_file_exporters()) == []
    assert "unique IDs" in caplog.text and "missing.json" in caplog.text
    with pytest.raises(ExtensionsManagerError, match="has no file_exporter section"):
        manager._load_file_exporter_extension(extension().manifest, tmp_path)


def test_switching_formats_with_empty_path(item):
    dialog = ExportFileDialog(item, exporter_for(extension(formats=[export_format(), export_format("abc")])))
    dialog._file_name_editbox.clear()
    dialog._format_combo_box.setCurrentIndex(1)
    assert dialog._file_name_editbox.text() == ""
    dialog.accept()
    assert dialog._error_label.text() == "Choose an output file"


def test_unresolvable_schema_is_reported():
    fmt = export_format(schema={"type": "object", "$ref": "#/$defs/missing"})
    with pytest.raises(FileExporterError, match="Cannot resolve settings schema"):
        exporter_for(extension()).validate_settings(fmt, {})
