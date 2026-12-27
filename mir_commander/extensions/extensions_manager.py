import hashlib
import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import yaml
from jsonschema.exceptions import SchemaError
from pydantic import ValidationError

from mir_commander import __version__
from mir_commander.extensions.errors import ExtensionsManagerError
from mir_commander.extensions.export_format import FileExportFormat
from mir_commander.extensions.manifest import (
    CAPABILITIES,
    ExtensionManifest,
    ExtensionType,
    IconSection,
    ManifestLoader,
)
from mir_commander.extensions.process.package import check_package, resolve_executable, resolve_file
from mir_commander.sdk.base_program import BaseControlPanel, BaseProgram
from mir_commander.versions import version_key

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NodeType:
    """A type of nodes as the package that brings it in declares it."""

    id: str
    name: str
    package_id: str


@dataclass
class Extension:
    path: Path
    manifest: ExtensionManifest
    enabled: bool
    # What tells a changed package from the same one at a reload: its manifest and the size and time of its files.
    fingerprint: str = ""


@dataclass
class IconsExtension(Extension):
    # The section of the manifest and the id of the object in it, for example ("programs", "mircmd:editor").
    icons: dict[tuple[str, str], Path] = field(default_factory=dict)


@dataclass
class FileImporterExtension(Extension):
    executable: Path = Path()
    # File extensions (".xyz") the importer is tried first for.
    extensions: list[str] = field(default_factory=list)


@dataclass
class FileExporterExtension(Extension):
    executable: Path = Path()
    formats: list[FileExportFormat] = field(default_factory=list)


@dataclass
class ProgramExtension(Extension):
    supported_node_types: list[str] = field(default_factory=list)
    program_cls: Callable[..., BaseProgram] = BaseProgram
    control_panel_cls: Callable[[], BaseControlPanel] | None = None
    # The package of the program (process.program.ProgramPackage).
    package: Any = None


@dataclass
class ExtensionsRegistry:
    icons: dict[str, IconsExtension] = field(default_factory=dict)
    file_importers: dict[str, FileImporterExtension] = field(default_factory=dict)
    file_exporters: dict[str, FileExporterExtension] = field(default_factory=dict)
    programs: dict[str, ProgramExtension] = field(default_factory=dict)
    node_types: dict[str, NodeType] = field(default_factory=dict)
    # Whose icon an object has: the keys are those of IconsExtension.icons.
    icon_owners: dict[tuple[str, str], IconsExtension] = field(default_factory=dict)

    def all(self) -> dict[str, Extension]:
        """Every extension by its id: the id comes from the package's directories, so it is unique."""
        return {**self.icons, **self.file_importers, **self.file_exporters, **self.programs}


class ExtensionsManager:
    def __init__(self):
        self._extensions_registry = ExtensionsRegistry()
        self._extensions_dir: Path | None = None
        # Called after a reload with the ids of the extensions that changed and of those that are gone.
        self.reload_callbacks: list[Callable[[set[str], set[str]], None]] = []

    def load_extensions(self, extensions_dir: Path):
        if not extensions_dir.exists():
            raise ExtensionsManagerError(f"Extensions directory does not exist: {extensions_dir}")

        if not extensions_dir.is_dir():
            raise ExtensionsManagerError(f"Extensions directory is not a directory: {extensions_dir}")

        self._extensions_dir = extensions_dir
        try:
            publisher_entries = sorted(extensions_dir.iterdir())
        except OSError as e:
            raise ExtensionsManagerError(f"Cannot read extensions directory {extensions_dir}: {e}") from e
        for publisher_entry in publisher_entries:
            self.load_publisher_extensions(publisher_entry)

    def reload(self):
        """Reads the extensions directory again; the processes of changed extensions are restarted by the callbacks."""
        if self._extensions_dir is None:
            return
        before = self._extensions_registry.all()
        self._extensions_registry = ExtensionsRegistry()
        try:
            self.load_extensions(self._extensions_dir)
        except ExtensionsManagerError as error:
            logger.error("Failed to reload extensions: %s", error)
        after = self._extensions_registry.all()
        changed = {key for key in before.keys() & after.keys() if before[key].fingerprint != after[key].fingerprint}
        removed = before.keys() - after.keys()
        logger.info("Extensions reloaded: %d, changed: %d, removed: %d", len(after), len(changed), len(removed))
        for callback in self.reload_callbacks:
            callback(changed, removed)

    def load_publisher_extensions(self, publisher_entry: Path):
        """Loads every package of the publisher: a broken package is logged and does not stop the others."""
        if not publisher_entry.is_dir():
            return

        try:
            extension_entries = sorted(publisher_entry.iterdir())
        except OSError as e:
            logger.error("Failed to read extensions of %s: %s", publisher_entry, e)
            return
        for extension_entry in extension_entries:
            try:
                self.load_extension(extension_entry)
            except ExtensionsManagerError as e:
                logger.error("Failed to load extension: %s", e)

    def load_extension(self, extension_entry: Path):
        """Loads one package; any problem of the package is an ExtensionsManagerError."""
        if not extension_entry.is_dir():
            return

        manifest, manifest_content = _read_manifest(extension_entry)
        if version_key(__version__) < version_key(manifest.min_host_version):
            raise ExtensionsManagerError(
                f"Extension {manifest.metadata.id} needs Mir Commander {manifest.min_host_version} or newer, "
                f"this is {__version__}"
            )
        try:
            errors = check_package(extension_entry)
        except OSError as e:
            raise ExtensionsManagerError(f"Cannot read package {manifest.metadata.id}: {e}") from e
        if errors:
            raise ExtensionsManagerError(f"Invalid package {manifest.metadata.id}: {'; '.join(errors)}")

        loaders = {
            ExtensionType.ICONS: self._load_icons_extension,
            ExtensionType.FILE_IMPORTER: self._load_file_importer_extension,
            ExtensionType.FILE_EXPORTER: self._load_file_exporter_extension,
            ExtensionType.PROGRAM: self._load_program_extension,
        }
        extension = loaders[manifest.type](manifest, extension_entry)
        extension.fingerprint = _fingerprint(manifest_content, extension)
        self._registry_of(manifest.type)[manifest.metadata.id] = extension
        self._register_node_types(manifest)
        if isinstance(extension, IconsExtension):
            self._register_icons(extension)

    def _registry_of(self, kind: ExtensionType) -> dict[str, Any]:
        registries: dict[ExtensionType, dict[str, Any]] = {
            ExtensionType.ICONS: self._extensions_registry.icons,
            ExtensionType.FILE_IMPORTER: self._extensions_registry.file_importers,
            ExtensionType.FILE_EXPORTER: self._extensions_registry.file_exporters,
            ExtensionType.PROGRAM: self._extensions_registry.programs,
        }
        return registries[kind]

    def _register_node_types(self, manifest: ExtensionManifest):
        """Of the packages that declare the same type the first one loaded names it."""
        for section in manifest.node_types:
            node_type = NodeType(section.id, section.name, manifest.metadata.id)
            known = self._extensions_registry.node_types.setdefault(node_type.id, node_type)
            if known is not node_type:
                logger.warning(
                    "Node type %s of %s is ignored: %s declares it",
                    node_type.id,
                    node_type.package_id,
                    known.package_id,
                )

    def _register_icons(self, extension: IconsExtension):
        """Of the packages with an icon for the same object the first one loaded gives it."""
        for key in extension.icons:
            owner = self._extensions_registry.icon_owners.setdefault(key, extension)
            if owner is not extension:
                logger.warning(
                    "The icon of %s in %s of %s is ignored: %s has one",
                    key[1],
                    key[0],
                    extension.manifest.metadata.id,
                    owner.manifest.metadata.id,
                )

    def _load_icons_extension(self, manifest: ExtensionManifest, entry: Path) -> IconsExtension:
        assert manifest.icons is not None
        icons: dict[tuple[str, str], Path] = {}
        errors = []
        for section, paths in manifest.icons.model_dump().items():
            for object_id, path in paths.items():
                try:
                    icons[section, object_id] = resolve_file(entry, path, "icon")
                except ValueError as error:
                    errors.append(f"{section}, {object_id}: {error}")
        if errors:
            raise ExtensionsManagerError(f"Invalid icons {manifest.metadata.id}: {'; '.join(errors)}")
        return IconsExtension(path=entry, manifest=manifest, enabled=True, icons=icons)

    def _executable(self, manifest: ExtensionManifest, entry: Path) -> Path:
        try:
            return resolve_executable(entry, manifest.executable)
        except ValueError as error:
            raise ExtensionsManagerError(f"Extension {manifest.metadata.id}: {error}") from error

    def _load_file_importer_extension(self, manifest: ExtensionManifest, entry: Path) -> FileImporterExtension:
        executable = self._executable(manifest, entry)
        assert manifest.file_importer is not None
        extensions = [suffix.lower() for suffix in manifest.file_importer.extensions]
        return FileImporterExtension(
            path=entry, manifest=manifest, enabled=True, executable=executable, extensions=extensions
        )

    def _load_file_exporter_extension(self, manifest: ExtensionManifest, entry: Path) -> FileExporterExtension:
        executable = self._executable(manifest, entry)
        assert manifest.file_exporter is not None
        try:
            formats = [
                FileExportFormat(
                    id=fmt.id,
                    name=fmt.name,
                    extensions=fmt.extensions,
                    supported_node_types=fmt.supported_node_types,
                    settings_schema=_read_schema(entry, fmt.settings_schema),
                )
                for fmt in manifest.file_exporter.formats
            ]
            if len({fmt.id for fmt in formats}) != len(formats):
                raise ValueError("Exporter must provide formats with unique IDs")
        except (OSError, ValueError, SchemaError, ValidationError) as error:
            raise ExtensionsManagerError(f"Invalid file exporter {manifest.metadata.id}: {error}") from error
        return FileExporterExtension(
            path=entry, manifest=manifest, enabled=True, executable=executable, formats=formats
        )

    def _load_program_extension(self, manifest: ExtensionManifest, entry: Path) -> ProgramExtension:
        from mir_commander.extensions.process.control_panel import ProcessControlPanel
        from mir_commander.extensions.process.program import ProcessProgram, ProgramPackage

        executable = self._executable(manifest, entry)
        section = manifest.program
        assert section is not None
        if unknown := set(section.capabilities) - CAPABILITIES:
            raise ExtensionsManagerError(f"Program {manifest.metadata.id}: unknown capabilities {sorted(unknown)}")
        package = ProgramPackage(
            metadata=manifest.metadata, root=entry, executable=executable, section=section, protocol=manifest.protocol
        )
        control_panel_cls = partial(ProcessControlPanel, package) if section.control_panel is not None else None
        return ProgramExtension(
            path=entry,
            manifest=manifest,
            enabled=True,
            supported_node_types=section.supported_node_types,
            program_cls=partial(ProcessProgram, package=package),
            control_panel_cls=control_panel_cls,
            package=package,
        )

    def get_node_type(self, node_type: str) -> NodeType | None:
        """What the packages say about the type; None if no package declares it."""
        return self._extensions_registry.node_types.get(node_type)

    def find_icon(self, section: IconSection, object_id: str) -> Path | None:
        """The icon of the object, by its id in the section of the manifests; None if no package has one."""
        owner = self._extensions_registry.icon_owners.get((section, object_id))
        return owner.icons[section, object_id] if owner is not None else None

    def get_icons(self) -> Iterable[IconsExtension]:
        return self._extensions_registry.icons.values()

    def get_file_importers(self) -> Iterable[FileImporterExtension]:
        return self._extensions_registry.file_importers.values()

    def get_file_exporters(self) -> Iterable[FileExporterExtension]:
        return self._extensions_registry.file_exporters.values()

    def get_programs(self) -> Iterable[ProgramExtension]:
        return self._extensions_registry.programs.values()


def _read_schema(entry: Path, path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    return json.loads(resolve_file(entry, path, "settings schema").read_text(encoding="utf-8"))


def package_id(entry: Path) -> str:
    """The id of the package in <publisher>/<name>/: "<publisher>:<name>"; neither part may contain ":"."""
    if ":" in entry.parent.name or ":" in entry.name:
        raise ExtensionsManagerError(f"Invalid package directory {entry}: ':' separates the parts of the id")
    return f"{entry.parent.name}:{entry.name}"


def _read_manifest(entry: Path) -> tuple[ExtensionManifest, str]:
    """The manifest of the package, with the id of its directories, and its text."""
    path = entry / "manifest.yaml"
    if not path.exists():
        raise ExtensionsManagerError(f"Manifest file not found: {path}")
    try:
        content = path.read_text(encoding="utf-8")
        data = yaml.load(content, ManifestLoader)
        if isinstance(data, dict) and isinstance(data.get("metadata"), dict) and "id" in data["metadata"]:
            raise ValueError("metadata.id is not written: the id is <publisher>:<name> of the package's directories")
        manifest = ExtensionManifest(**data)
    except (OSError, ValueError, yaml.YAMLError, TypeError) as e:  # ValueError: not UTF-8, pydantic, no id
        raise ExtensionsManagerError(f"Invalid manifest {path}: {e}") from e
    manifest.metadata.id = package_id(entry)
    return manifest, content


def _fingerprint(manifest: str, extension: Extension) -> str:
    """The manifest and the size and time of every file of the package: schemas and resources count too."""
    digest = hashlib.sha256(manifest.encode())
    for path in sorted(extension.path.rglob("*")):
        if path.is_file():
            stat = path.stat()
            digest.update(f"{path.relative_to(extension.path)}:{stat.st_size}:{stat.st_mtime_ns}\n".encode())
    return digest.hexdigest()
