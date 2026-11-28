import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml
from jsonschema.exceptions import SchemaError
from pydantic import ValidationError

from mir_commander.builtin_extensions.molecular_visualizer.control_panel import MolecularVisualizerControlPanel
from mir_commander.builtin_extensions.molecular_visualizer.program import MolecularVisualizerProgram
from mir_commander.extensions.errors import ExtensionsManagerError
from mir_commander.extensions.export_format import FileExportFormat
from mir_commander.extensions.manifest import ExtensionManifest, ExtensionProtocol, ExtensionType, Metadata
from mir_commander.extensions.wasm import files as wasm_files
from mir_commander.extensions.wasm import runtime as wasm_runtime
from mir_commander.extensions.wasm.package import check_files
from mir_commander.extensions.wasm.program import CAPABILITIES, FrameProgram, WasmProgramExtension, WasmProgramSection
from mir_commander.sdk.base_program import BaseControlPanel, BaseProgram

logger = logging.getLogger(__name__)


@dataclass
class Extension:
    path: Path
    manifest: ExtensionManifest
    enabled: bool


@dataclass
class IconsExtension(Extension):
    icons: dict[str, str]


@dataclass
class FileImporterExtension(Extension):
    wasm_path: Path


@dataclass
class FileExporterExtension(Extension):
    wasm_path: Path
    formats: list[FileExportFormat]


@dataclass
class ProgramExtension(Extension):
    supported_node_types: list[str]
    program_cls: Callable[..., BaseProgram]
    control_panel_cls: Callable[[], BaseControlPanel] | None


@dataclass
class ExtensionsRegistry:
    icons: dict[str, IconsExtension] = field(default_factory=dict)
    file_importers: dict[str, FileImporterExtension] = field(default_factory=dict)
    file_exporters: dict[str, FileExporterExtension] = field(default_factory=dict)
    programs: dict[str, ProgramExtension] = field(default_factory=dict)


class ExtensionsManager:
    def __init__(self):
        self._extensions_registry = ExtensionsRegistry()

        self._extensions_registry.programs["mircmd:chemistry:molecular_visualizer"] = ProgramExtension(
            path=Path(),
            manifest=ExtensionManifest(
                type=ExtensionType.PROGRAM,
                protocol=ExtensionProtocol.V1,
                metadata=Metadata(
                    id="mircmd:chemistry:molecular_visualizer",
                    name="Molecular Visualizer",
                    version="1.0.0",
                    publisher="mircmd",
                    description="Advanced 3D visualization tool for molecular structures with interactive controls and multiple rendering modes.",
                ),
            ),
            enabled=True,
            supported_node_types=MolecularVisualizerProgram.get_supported_node_types(),
            program_cls=MolecularVisualizerProgram,
            control_panel_cls=MolecularVisualizerControlPanel,
        )

    def load_extensions(self, extensions_dir: Path):
        if not extensions_dir.exists():
            raise ExtensionsManagerError(f"Extensions directory does not exist: {extensions_dir}")

        if not extensions_dir.is_dir():
            raise ExtensionsManagerError(f"Extensions directory is not a directory: {extensions_dir}")

        for publisher_entry in extensions_dir.iterdir():
            self.load_publisher_extensions(publisher_entry)

    def load_publisher_extensions(self, publisher_entry: Path):
        if not publisher_entry.is_dir():
            return

        for extension_entry in publisher_entry.iterdir():
            try:
                self.load_extension(extension_entry)
            except ExtensionsManagerError as e:
                logger.error("Failed to load extension: %s", e)

    def load_extension(self, extension_entry: Path):
        if not extension_entry.is_dir():
            return

        manifest_path = extension_entry / "manifest.yaml"
        if not manifest_path.exists():
            raise ExtensionsManagerError(f"Manifest file not found: {manifest_path}")

        manifest_content = manifest_path.read_text()
        manifest = yaml.safe_load(manifest_content)
        try:
            extension_manifest = ExtensionManifest(**manifest)
        except ValidationError as e:
            raise ExtensionsManagerError(f"Invalid manifest: {e}")

        if extension_manifest.type == ExtensionType.ICONS:
            self._load_icons_extension(extension_manifest, extension_entry)
        elif extension_manifest.type == ExtensionType.FILE_IMPORTER:
            self._load_file_importer_extension(extension_manifest, extension_entry)
        elif extension_manifest.type == ExtensionType.FILE_EXPORTER:
            self._load_file_exporter_extension(extension_manifest, extension_entry)
        elif extension_manifest.type == ExtensionType.PROGRAM:
            self._load_program_extension(extension_manifest, manifest, extension_entry)

    def _load_icons_extension(self, manifest: ExtensionManifest, entry: Path):
        json_path = entry / "extension.json"
        if not json_path.exists():
            raise ExtensionsManagerError(f"JSON file not found: {json_path}")

        self._extensions_registry.icons[manifest.metadata.id] = IconsExtension(
            path=entry, manifest=manifest, enabled=True, icons=json.loads(json_path.read_text())
        )

    def _load_file_importer_extension(self, manifest: ExtensionManifest, entry: Path):
        wasm_path = entry / "extension.wasm"
        if not wasm_path.exists():
            raise ExtensionsManagerError(f"WASM file not found: {wasm_path}")

        self._extensions_registry.file_importers[manifest.metadata.id] = FileImporterExtension(
            path=entry,
            manifest=manifest,
            enabled=True,
            wasm_path=wasm_path,
        )

    def _load_file_exporter_extension(self, manifest: ExtensionManifest, entry: Path):
        wasm_path = entry / "extension.wasm"
        if not wasm_path.is_file():
            raise ExtensionsManagerError(f"WASM file not found: {wasm_path}")
        try:
            described = [SimpleNamespace(**fmt) for fmt in wasm_files.formats(wasm_path)]
            formats = [
                FileExportFormat(
                    id=fmt.id,
                    name=fmt.name,
                    extensions=fmt.extensions,
                    supported_node_types=fmt.supported_node_types,
                    settings_schema=json.loads(fmt.settings_schema) if fmt.settings_schema is not None else None,
                )
                for fmt in described
            ]
            if not formats or len({fmt.id for fmt in formats}) != len(formats):
                raise ValueError("Exporter must provide formats with unique IDs")
        except (
            AttributeError,
            ValueError,
            TypeError,
            SchemaError,
            wasm_runtime.ExtensionError,
        ) as error:
            raise ExtensionsManagerError(f"Invalid file exporter {manifest.metadata.id}: {error}") from error
        self._extensions_registry.file_exporters[manifest.metadata.id] = FileExporterExtension(
            path=entry, manifest=manifest, enabled=True, wasm_path=wasm_path, formats=formats
        )

    def _load_program_extension(self, manifest: ExtensionManifest, raw: dict[str, Any], entry: Path):
        program_id = manifest.metadata.id
        try:
            section = WasmProgramSection(**raw.get("program", {}))
        except ValidationError as e:
            raise ExtensionsManagerError(f"Invalid program manifest {program_id}: {e}")
        wasm_path = entry / "extension.wasm"
        if not wasm_path.is_file():
            raise ExtensionsManagerError(f"WASM file not found: {wasm_path}")
        errors = check_files(entry.resolve())
        if unknown := set(section.capabilities) - CAPABILITIES:
            errors.append(f"Unknown capabilities: {', '.join(sorted(unknown))}")
        if errors:
            raise ExtensionsManagerError(f"Invalid program package {program_id}: {'; '.join(errors)}")

        extension = WasmProgramExtension(metadata=manifest.metadata, root=entry, wasm_path=wasm_path, section=section)
        if section.surface == "gpu":
            from mir_commander.extensions.wasm.gpu import GpuProgram

            program_cls: Callable[..., BaseProgram] = partial(GpuProgram, extension=extension)
        else:
            program_cls = partial(FrameProgram, extension=extension)
        control_panel_cls: Callable[[], BaseControlPanel] | None = None
        if section.control_panel is not None:
            from mir_commander.extensions.wasm.control_panel import WasmControlPanel

            control_panel_cls = partial(WasmControlPanel, extension)
        self._extensions_registry.programs[program_id] = ProgramExtension(
            path=entry,
            manifest=manifest,
            enabled=True,
            supported_node_types=section.supported_node_types,
            program_cls=program_cls,
            control_panel_cls=control_panel_cls,
        )

    def get_icons(self) -> Iterable[IconsExtension]:
        return self._extensions_registry.icons.values()

    def get_file_importers(self) -> Iterable[FileImporterExtension]:
        return self._extensions_registry.file_importers.values()

    def get_file_exporters(self) -> Iterable[FileExporterExtension]:
        return self._extensions_registry.file_exporters.values()

    def get_programs(self) -> Iterable[ProgramExtension]:
        return self._extensions_registry.programs.values()
