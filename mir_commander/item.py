import weakref
from collections.abc import Buffer
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtGui import QIcon, QStandardItem
from PySide6.QtWidgets import QApplication

from mir_commander.extensions.extensions_manager import ProgramExtension
from mir_commander.node_data import NodeData
from mir_commander.utils import load_icon

if TYPE_CHECKING:
    from mir_commander.application import Application


class Item(QStandardItem):
    _id_counter = 0
    # Items by id: a node of a subtree is found without walking the subtree; an item that is gone drops out.
    _by_id: "weakref.WeakValueDictionary[int, Item]" = weakref.WeakValueDictionary()

    def __init__(self, name: str, type: str, data: Buffer | NodeData):
        super().__init__(name)

        # The node's data is kept once, in shared memory, for the host and every extension.
        self._data = data if isinstance(data, NodeData) else NodeData.from_bytes(data)
        self._type = type
        self._main = False
        # Grows whenever the data change, in place or replaced: extensions read the data again.
        self._version = 0

        self.setEditable(False)

        Item._id_counter += 1
        self._id = Item._id_counter
        Item._by_id[self._id] = self

        self.show_type()

    def show_type(self):
        """The icon and the name of the type, as the packages declare them now."""
        node_type = cast("Application", QApplication.instance()).extensions_manager.get_node_type(self._type)
        if node_type is None or node_type.icon is None:
            self.setIcon(QIcon(":/core/icons/unknown_node_type.png"))
        else:
            self.setIcon(load_icon(node_type.icon))
        self.setToolTip(node_type.name if node_type is not None else "")

    def get_id(self) -> int:
        return self._id

    @classmethod
    def by_id(cls, node_id: Any) -> "Item | None":
        """The item with this id, if it exists; node_id may come from an extension and be anything."""
        return cls._by_id.get(node_id) if type(node_id) is int else None

    def get_type(self) -> str:
        return self._type

    def get_data(self) -> memoryview:
        """The data, read-only and without a copy: changes made in place by programs are visible through it."""
        return self._data.view()

    def get_node_data(self) -> NodeData:
        return self._data

    def set_data(self, data: Buffer | NodeData):
        self._data = data if isinstance(data, NodeData) else NodeData.from_bytes(data)
        self._version += 1

    def get_version(self) -> int:
        return self._version

    def data_written(self):
        """The data were changed in place."""
        self._version += 1

    def is_main(self) -> bool:
        """Whether the node represents its file: the importer named it, or it is the root and none is named."""
        return self._main

    def set_main(self):
        self._main = True

    def get_supported_programs(self) -> list[ProgramExtension]:
        return cast("Application", QApplication.instance()).program.get_supported_programs(self.get_type())

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(id={self._id}, name={self.text()})"
