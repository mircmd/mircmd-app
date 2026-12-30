from typing import TYPE_CHECKING

from PySide6.QtCore import QObject

from mir_commander.extensions.process.tree import full_name, walk
from mir_commander.item import Item

if TYPE_CHECKING:
    from mir_commander.project_window import ProjectWindow


class AutoOpen(QObject):
    """Opens the main nodes of imported files without asking anything.

    A batch is the files imported one after another; finish() ends it: the windows of the files given at the start of
    the application are tiled. It returns the messages about what was not opened."""

    def __init__(self, project_window: "ProjectWindow"):
        super().__init__(project_window)
        self._project_window = project_window
        self._rules = project_window.app_config.import_file_rules
        self._at_startup = False
        self._opened = 0
        self._over_limit = 0
        self._undecided: list[str] = []

    def file_imported(self, root: Item, at_startup: bool):
        enabled = self._rules.open_nodes_on_startup if at_startup else self._rules.open_nodes_on_import
        if not enabled:
            return
        self._at_startup |= at_startup
        for item in walk(root):
            if item.is_main():
                self._open(item)

    def _open(self, item: Item):
        programs = item.get_supported_programs()
        program_id = self._project_window.default_program(item, programs)
        if program_id is None and len(programs) == 1:
            program_id = programs[0].manifest.metadata.id
        if program_id is None:
            if programs:
                self._undecided.append(full_name(item))
        elif self._opened >= self._rules.max_opened_nodes:
            self._over_limit += 1
        else:
            self._opened += 1
            self._project_window.mdi_area.open_program(item, program_id)

    def finish(self) -> list[str]:
        if self._at_startup and self._opened:
            self._project_window.mdi_area.tileSubWindows()
        messages = []
        if self._undecided:
            text = self.tr(
                "Not opened, several programs can do it: {}. Double-click the node and choose the default program."
            )
            messages.append(text.format(_shortened(self._undecided)))
        if self._over_limit:
            text = self.tr("Opened nodes: {opened}. Not opened, over the limit: {left}.")
            messages.append(text.format(opened=self._opened, left=self._over_limit))
        self._at_startup, self._opened, self._over_limit, self._undecided = False, 0, 0, []
        return messages


def _shortened(names: list[str], limit: int = 3) -> str:
    return ", ".join(names[:limit]) + ("…" if len(names) > limit else "")
