from enum import Enum

from pydantic import BaseModel


class Metadata(BaseModel):
    id: str
    name: str
    version: str
    publisher: str
    description: str


class ExtensionProtocol(str, Enum):
    # Core WASM modules with node data in shared memory, mapped read-only into the module:
    # importers, exporters and programs that draw their window; GPU programs are components (see extensions/wasm).
    V1 = "v1"


class ExtensionType(str, Enum):
    ICONS = "icons"
    FILE_IMPORTER = "file_importer"
    FILE_EXPORTER = "file_exporter"
    PROGRAM = "program"


class ExtensionManifest(BaseModel):
    type: ExtensionType
    protocol: ExtensionProtocol
    metadata: Metadata
