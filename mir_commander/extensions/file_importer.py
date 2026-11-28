import logging
from pathlib import Path

from mir_commander.extensions.errors import FileImporterError
from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.wasm import files as wasm_files
from mir_commander.extensions.wasm import runtime as wasm_runtime
from mir_commander.item import Item

logger = logging.getLogger(__name__)


class FileImporter:
    def __init__(self, extensions_manager: ExtensionsManager):
        self._extensions_manager = extensions_manager

    def import_file(self, file_path: Path) -> Item:
        for extension in self._extensions_manager.get_file_importers():
            try:
                root, nodes = wasm_files.import_file(extension.wasm_path, file_path)
            except wasm_files.NotMine:
                continue
            except (wasm_runtime.ExtensionError, OSError) as error:
                logger.error("Failed to import file %s: %s", file_path, error)
                continue
            return _item_from_imported(root, nodes)

        raise FileImporterError("No file importers found")


def _item_from_imported(index: int, nodes: list[wasm_files.ImportedNode]) -> Item:
    node = nodes[index]
    item = Item(name=node.name, type=node.type_id, data=node.data)  # the data stays in its shared memory
    for child in node.children:
        item.appendRow(_item_from_imported(child, nodes))
    return item
