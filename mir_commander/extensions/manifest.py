"""manifest.yaml of an extension package (docs/extensions/README.md, "Package and manifest")."""

from enum import Enum
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mir_commander.versions import PATTERN

PROJECT_WRITE = "project.write"
CAPABILITIES = {PROJECT_WRITE}
# The keys of `executable` (docs/extensions/README.md), as process.package.platform_key() makes them.
PLATFORMS = frozenset({"macos-arm64", "macos-x86_64", "linux-arm64", "linux-x86_64", "windows-x86_64", "windows-arm64"})
# An icon of the package: a path in it.
IconPath = Annotated[str, Field(pattern=r"\.(svg|png)$")]
# The sections of `icons`: what the icons belong to.
IconSection = Literal["node_types", "programs", "export_formats"]


class ManifestLoader(yaml.SafeLoader):
    """Refuses a key written twice in one mapping: yaml would silently keep the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key, _ in node.value:
            if key.value in seen:
                raise yaml.constructor.ConstructorError(None, None, f"{key.value} is written twice", key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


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
    """A type of nodes the package brings into projects."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    # The name the user sees.
    name: str = Field(min_length=1)


class ExtensionType(str, Enum):
    ICONS = "icons"
    FILE_IMPORTER = "file_importer"
    FILE_EXPORTER = "file_exporter"
    PROGRAM = "program"


class IconsSection(BaseModel):
    """The icons of the package by what they belong to: the id of the object and the icon."""

    model_config = ConfigDict(extra="forbid")

    node_types: dict[Annotated[str, Field(min_length=1)], IconPath] = Field(default_factory=dict)
    # The id of a program is the id of its package, "<publisher>:<extension>".
    programs: dict[Annotated[str, Field(pattern="^[^:]+:[^:]+$")], IconPath] = Field(default_factory=dict)
    # "<publisher>:<extension>:<format>": the id of the exporter's package and the id of the format in its manifest.
    export_formats: dict[Annotated[str, Field(pattern="^[^:]+:[^:]+:.+$")], IconPath] = Field(default_factory=dict)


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
    # The version of the protocol the package speaks (docs/extensions/README.md): the host speaks it to the process.
    protocol: Literal[1]
    # The oldest Mir Commander that has everything the package uses; an older one does not load it.
    min_host_version: str = Field(pattern=PATTERN)
    metadata: Metadata
    # The executable for each platform ("macos-arm64": "bin/macos-arm64/name"), a path in the package.
    executable: dict[str, str] = Field(default_factory=dict)
    # The node types the package declares; a package of any type may do it, usually the importer that creates them.
    node_types: list[NodeTypeSection] = Field(default_factory=list)
    icons: IconsSection | None = None
    program: ProgramSection | None = None
    file_importer: FileImporterSection | None = None
    file_exporter: FileExporterSection | None = None

    @model_validator(mode="after")
    def _check_type(self) -> Self:
        """The section of the type and no other; an executable for every type but icons, for known platforms; every
        node type declared once."""
        present = {kind.value for kind in ExtensionType if getattr(self, kind.value) is not None}
        if present != {self.type.value}:
            raise ValueError(
                f"a package of type {self.type.value} has the section {self.type.value}, not {sorted(present) or 'none'}"
            )
        if (self.type is ExtensionType.ICONS) == bool(self.executable):
            raise ValueError("icons have no executable" if self.executable else "the executable is missing")
        if unknown := sorted(set(self.executable) - PLATFORMS):
            raise ValueError(
                f"unknown platforms {', '.join(unknown)}; the platforms are {', '.join(sorted(PLATFORMS))}"
            )
        if len({node_type.id for node_type in self.node_types}) != len(self.node_types):
            raise ValueError("node_types must have unique ids")
        return self
