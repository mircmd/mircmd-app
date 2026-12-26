import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QModelIndex, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QStandardItemModel
from PySide6.QtWidgets import QApplication, QMenu, QTreeView

from mir_commander.docks.project_dock.config import TreeConfig
from mir_commander.item import Item
from mir_commander.utils import load_icon

if TYPE_CHECKING:
    from mir_commander.application import Application

logger = logging.getLogger(__name__)


class TreeView(QTreeView):
    open_item = Signal(Item, str)  # type: ignore[arg-type]

    def __init__(self, item_model: QStandardItemModel, config: TreeConfig, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)

        self._model = item_model

        icon_size = config.icon_size

        self.setHeaderHidden(True)
        self.setExpandsOnDoubleClick(False)
        self.setIconSize(QSize(icon_size, icon_size))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.doubleClicked.connect(self._item_double_clicked)
        self.setModel(self._model)

    def _show_context_menu(self, pos: QPoint):
        item: Item = cast(Item, self._model.itemFromIndex(self.indexAt(pos)))
        if item:
            self._build_context_menu(item).exec(self.mapToGlobal(pos))

    def _build_context_menu(self, item: Item) -> QMenu:
        result = QMenu()

        import_file_action = QAction(text=self.tr("Import File"), parent=result)
        import_file_action.triggered.connect(lambda: self.import_file(item))
        result.addAction(import_file_action)

        application = cast("Application", QApplication.instance())
        if application.file_exporter.get_exporters(item.get_type()):
            export_item_action = QAction(text=self.tr("Export..."), parent=result)
            export_item_action.triggered.connect(lambda: application.project_window.export_file(item))
            result.addAction(export_item_action)

        def trigger(program_id: str) -> Callable[[], None]:
            return lambda: self.open_item.emit(item, program_id)

        if programs := item.get_supported_programs():
            open_with_menu = QMenu(self.tr("Open With"))
            for program in programs:
                action = QAction(load_icon(program.icon), program.manifest.metadata.name, open_with_menu)
                action.triggered.connect(trigger(program.manifest.metadata.id))
                open_with_menu.addAction(action)
            result.addMenu(open_with_menu)

        return result

    def _item_double_clicked(self, index: QModelIndex):
        item: Item = cast(Item, self._model.itemFromIndex(index))
        if item.get_supported_programs():
            cast("Application", QApplication.instance()).project_window.open_item(item)
        else:
            self.setExpanded(index, not self.isExpanded(index))

    def import_file(self, parent: Item) -> None:
        cast("Application", QApplication.instance()).project_window.import_files_dialog(parent)

    def add_item(self, item: Item):
        self._model.invisibleRootItem().appendRow(item)

    def expand_top_items(self):
        logger.debug("Expanding top items ...")
        root_item = self._model.invisibleRootItem()
        for i in range(root_item.rowCount()):
            self.setExpanded(self._model.indexFromItem(root_item.child(i)), True)
