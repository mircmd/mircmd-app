"""manifest.yaml of an extension package (docs/extensions/README.md, "Package and manifest")."""

from enum import Enum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mir_commander.versions import PATTERN

PROJECT_WRITE = "project.write"
CAPABILITIES = {PROJECT_WRITE}
# The keys of `executable` (docs/extensions/README.md), as process.package.platform_key() makes them.
PLATFORMS = frozenset({"macos-arm64", "macos-x86_64", "linux-arm64", "linux-x86_64", "windows-x86_64", "windows-arm64"})
# An icon of the package: a path in it.
IconPath = Annotated[str, Field(pattern=r"\.(svg|png)$")]


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # "<publisher>:<name>" of the directories the package lies in; set by the host, not written in the file.
    id: str = ""
    name: str
    version: str = Field(pattern=PATTERN)
    # Who made the package, in any words, as the list of extensions shows it: "Mir Commander Team".
    publisher: str
    description: str


class NodeTypeSection(BaseModel):
    """A type of nodes the package brings into projects, and what its nodes look like."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    # The name the user sees.
    name: str = Field(min_length=1)
    icon: IconPath | None = None


class ExtensionType(str, Enum):
    FILE_IMPORTER = "file_importer"
    FILE_EXPORTER = "file_exporter"
    PROGRAM = "program"


class ControlPanelSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The panel offers "Apply for all": its actions go to every window of the program, not only the active one.
    apply_for_all: bool = False


class ProgramSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    icon: IconPath | None = None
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
    icon: IconPath | None = None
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
    # The version of the protocol the package speaks (docs/extensions/README.md): the host speaks it to the process.
    protocol: Literal[1]
    # The oldest Mir Commander that has everything the package uses; an older one does not load it.
    min_host_version: str = Field(pattern=PATTERN)
    metadata: Metadata
    # The executable for each platform ("macos-arm64": "bin/macos-arm64/name"), a path in the package.
    executable: dict[str, str] = Field(min_length=1)
    # The node types the package declares; a package of any type may do it, usually the importer that creates them.
    node_types: list[NodeTypeSection] = Field(default_factory=list)
    program: ProgramSection | None = None
    file_importer: FileImporterSection | None = None
    file_exporter: FileExporterSection | None = None

    @model_validator(mode="after")
    def _check_type(self) -> Self:
        """The section of the type and no other; executables for known platforms; every node type declared once."""
        sections = {"program": self.program, "file_importer": self.file_importer, "file_exporter": self.file_exporter}
        present = {name for name, section in sections.items() if section is not None}
        if present != {self.type.value}:
            raise ValueError(
                f"a {self.type.value} package has the section {self.type.value}, not {sorted(present) or 'none'}"
            )
        if unknown := sorted(set(self.executable) - PLATFORMS):
            raise ValueError(
                f"unknown platforms {', '.join(unknown)}; the platforms are {', '.join(sorted(PLATFORMS))}"
            )
        if len({node_type.id for node_type in self.node_types}) != len(self.node_types):
            raise ValueError("node_types must have unique ids")
        return self
