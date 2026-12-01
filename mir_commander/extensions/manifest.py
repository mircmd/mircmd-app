"""manifest.yaml of an extension package (docs/extensions/README.md, "Пакет и манифест")."""

from enum import Enum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

PROJECT_WRITE = "project.write"
CAPABILITIES = {PROJECT_WRITE}


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    version: str
    publisher: str
    description: str


class ExtensionProtocol(str, Enum):
    # Extensions are processes started from the package's executables; node data in shared memory is mapped
    # read-only into them, the interface outside a program's window is described with UI DSL.
    V1 = "v1"


class ExtensionType(str, Enum):
    ICONS = "icons"
    FILE_IMPORTER = "file_importer"
    FILE_EXPORTER = "file_exporter"
    PROGRAM = "program"


class ControlPanelSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The panel offers "Apply for all": its actions go to every window of the program, not only the active one.
    apply_for_all: bool = False


class ProgramSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supported_node_types: list[str] = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    # The program has a control panel; its blocks come from the program itself.
    control_panel: ControlPanelSection | None = None


class FileImporterSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Files with these extensions (".xyz") are offered to the importer first, the others after all such importers.
    extensions: list[str] = Field(default_factory=list)


class ExportFormatSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    extensions: list[str]
    supported_node_types: list[str]
    # A JSON Schema of the format's settings: a path in the package.
    settings_schema: str | None = None


class FileExporterSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formats: list[ExportFormatSection] = Field(min_length=1)


class ExtensionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ExtensionType
    protocol: ExtensionProtocol
    metadata: Metadata
    # The executable for each platform ("macos-arm64": "bin/macos-arm64/name"), a path in the package.
    executable: dict[str, str] = Field(default_factory=dict)
    program: ProgramSection | None = None
    file_importer: FileImporterSection | None = None
    file_exporter: FileExporterSection | None = None

    @model_validator(mode="after")
    def _check_type(self) -> Self:
        """The section of the type and no other; an executable for every type but icons."""
        sections = {"program": self.program, "file_importer": self.file_importer, "file_exporter": self.file_exporter}
        present = {name for name, section in sections.items() if section is not None}
        expected = set() if self.type is ExtensionType.ICONS else {self.type.value}
        if present != expected:
            wanted = f"the section {self.type.value}" if expected else "no sections"
            raise ValueError(f"a {self.type.value} package has {wanted}, not {sorted(present) or 'none'}")
        if (self.type is ExtensionType.ICONS) == bool(self.executable):
            raise ValueError("icons have no executable" if self.executable else "the executable is missing")
        return self
