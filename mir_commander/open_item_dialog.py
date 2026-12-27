from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from mir_commander.extensions.extensions_manager import ProgramExtension
from mir_commander.item import Item

if TYPE_CHECKING:
    from mir_commander.application import Application


class OpenItemDialog(QDialog):
    """Asks which of the programs opens the item. No program is selected until the user selects one."""

    def __init__(self, item: Item, programs: list[ProgramExtension], *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.setWindowTitle(self.tr('Open "{}" With').format(item.text()))
        self.resize(400, 300)
        self._create_programs_list(programs)
        self._always_use_checkbox = QCheckBox(self.tr("Always use this program to open objects of this type"))
        layout = QVBoxLayout(self)
        layout.addWidget(self._programs_list)
        layout.addWidget(self._always_use_checkbox)
        layout.addWidget(self._create_buttons())

    def _create_programs_list(self, programs: list[ProgramExtension]):
        self._programs_list = QListWidget()
        icons = cast("Application", QApplication.instance()).icons
        for program in programs:
            metadata = program.manifest.metadata
            list_item = QListWidgetItem(icons.program(metadata.id), metadata.name, self._programs_list)
            list_item.setData(Qt.ItemDataRole.UserRole, metadata.id)
        # Without this the first item becomes current when the list gets focus, and its frame looks like a selection.
        self._programs_list.setCurrentIndex(QModelIndex())
        self._programs_list.itemSelectionChanged.connect(self._selection_changed)
        self._programs_list.itemDoubleClicked.connect(self._program_double_clicked)

    def _create_buttons(self) -> QDialogButtonBox:
        buttons = QDialogButtonBox()
        self._open_button = QPushButton(self.tr("Open"))
        self._open_button.setEnabled(False)
        buttons.addButton(self._open_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QPushButton(self.tr("Close")), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        return buttons

    def _selection_changed(self):
        self._open_button.setEnabled(self.program_id is not None)

    def _program_double_clicked(self, list_item: QListWidgetItem):
        self._programs_list.setCurrentItem(list_item)  # a double click with Ctrl leaves the item unselected
        self.accept()

    @property
    def program_id(self) -> str | None:
        """The id of the selected program."""
        selected = self._programs_list.selectedItems()
        return selected[0].data(Qt.ItemDataRole.UserRole) if selected else None

    @property
    def always_use(self) -> bool:
        """Whether the selected program becomes the default one for the type of the item."""
        return self._always_use_checkbox.isChecked()
