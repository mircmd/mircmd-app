"""File importers and exporters on WASM protocol v1.

Neither kind gets access to files. The host maps the file being imported (or the node being
exported) read-only into the module's memory; an importer creates nodes with node_add, an exporter
writes its output with output_write and the host stores it in the chosen file.
"""

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from mir_commander.extensions.wasm import runtime as rt
from mir_commander.node_data import NodeData

IMPORT_TIMEOUT_MS = 120_000
EXPORT_TIMEOUT_MS = 60_000
CALL_TIMEOUT_MS = 5_000


@dataclass
class ImportedNode:
    name: str
    type_id: str
    data: NodeData
    children: list[int] = field(default_factory=list)


class NotMine(Exception):
    """The importer does not recognize the file's format."""


def import_file(wasm_path: Path, file_path: Path) -> tuple[int, list[ImportedNode]]:
    """Runs the importer on the file. Returns the root index and the nodes (children by index)."""
    nodes: list[ImportedNode] = []
    roots: list[int] = []

    def node_add(parent: int, name: str, type_id: str, data) -> int:
        if parent >= len(nodes) or (parent < 0 and roots) or not type_id:
            return rt.INVALID
        nodes.append(ImportedNode(name, type_id, NodeData.from_bytes(data)))  # the one copy: into shared memory
        index = len(nodes) - 1
        if parent < 0:
            roots.append(index)
        else:
            nodes[parent].children.append(index)
        return index

    module = rt.compile_module(wasm_path)
    source = rt.MappedFile(file_path)
    try:
        instance = rt.Instance(
            module, wasm_path.parent.name, {"node_add": node_add}, {"input": source.size}, timeout_ms=IMPORT_TIMEOUT_MS
        )
        offset, size = instance.map("input", source)
        name_ptr, name_len = instance.put(file_path.name.encode())
        rc = instance.call("mircmd_import", name_ptr, name_len, offset, size)
    finally:
        source.close()
    if rc == 1:
        raise NotMine((instance.result() or b"").decode(errors="replace"))
    if rc != 0:
        raise rt.ExtensionError((instance.result() or b"").decode(errors="replace") or f"import failed ({rc})")
    if not roots:
        raise rt.ExtensionError("The importer created no nodes")
    return roots[0], nodes


def formats(wasm_path: Path) -> list[dict]:
    instance = rt.Instance(rt.compile_module(wasm_path), wasm_path.parent.name, {}, {}, timeout_ms=CALL_TIMEOUT_MS)
    if instance.call("mircmd_formats") != 0:
        raise rt.ExtensionError((instance.result() or b"").decode(errors="replace") or "formats() failed")
    result = json.loads(instance.result() or b"[]")
    if not isinstance(result, list):
        raise rt.ExtensionError("formats() must return a JSON array")
    return result


def export(wasm_path: Path, data: NodeData, format_id: str, settings: str, file_path: Path):
    """Writes the file only if the export succeeds: the output goes to a temporary file first."""
    directory = file_path.parent
    fd, temporary = tempfile.mkstemp(prefix=f".{file_path.name}.", dir=directory)
    try:
        with os.fdopen(fd, "wb") as output:

            def output_write(chunk) -> int:
                output.write(chunk)
                return rt.OK

            instance = rt.Instance(
                rt.compile_module(wasm_path),
                wasm_path.parent.name,
                {"output_write": output_write},
                {"node": data.size},
                timeout_ms=EXPORT_TIMEOUT_MS,
            )
            offset, size = instance.map("node", data)
            format_ptr, format_len = instance.put(format_id.encode())
            settings_ptr, settings_len = instance.put(settings.encode())
            rc = instance.call("mircmd_export", format_ptr, format_len, settings_ptr, settings_len, offset, size)
            if rc != 0:
                raise rt.ExtensionError((instance.result() or b"").decode(errors="replace") or f"export failed ({rc})")
        os.replace(temporary, file_path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
