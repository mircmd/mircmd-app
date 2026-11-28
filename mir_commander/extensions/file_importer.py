from pathlib import Path

from mir_commander.extensions.extensions_manager import ExtensionsManager, FileImporterExtension
from mir_commander.extensions.process.files import ImportJob


class FileImporter:
    def __init__(self, extensions_manager: ExtensionsManager):
        self._extensions_manager = extensions_manager

    def candidates(self, file_path: Path) -> list[FileImporterExtension]:
        """The importers to try, in order: those that name the file's extension first, then the others."""
        suffix = file_path.suffix.lower()
        importers = [extension for extension in self._extensions_manager.get_file_importers() if extension.enabled]
        return sorted(importers, key=lambda extension: suffix not in extension.extensions)

    def import_file(self, file_path: Path) -> ImportJob:
        """A job that imports the file; start() it and wait for its `finished`."""
        return ImportJob(self.candidates(file_path), file_path)
