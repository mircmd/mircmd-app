"""Project nodes as extensions see them: a subtree without data (docs/extensions/README.md, "Nodes and the tree")."""

from collections.abc import Iterator
from typing import Any

import shiboken6
from PySide6.QtGui import QStandardItem

from mir_commander.item import Item


def node_json(item: Item) -> dict[str, Any]:
    """The node and all its descendants, without their data."""
    main = {"main": True} if item.is_main() else {}
    return {
        "id": item.get_id(),
        "name": item.text(),
        "type": item.get_type(),
        "size": item.get_node_data().size,
        "version": item.get_version(),
        **main,
        "children": [node_json(child) for child in children(item)],
    }


def children(item: QStandardItem) -> Iterator[Item]:
    for row in range(item.rowCount()):
        if isinstance(child := item.child(row), Item):
            yield child


def walk(item: Item) -> Iterator[Item]:
    yield item
    for child in children(item):
        yield from walk(child)


def contains(root: Item, item: QStandardItem | None) -> bool:
    """Whether item is root or one of its descendants."""
    while item is not None:
        if item is root:
            return True
        item = item.parent()
    return False


def find(root: Item, node_id: Any) -> Item | None:
    """The node of root's subtree with this id: looked up by id and checked by its ancestors, the subtree is not
    walked (a program reads thousands of nodes of a trajectory one by one)."""
    item = Item.by_id(node_id)
    if item is not None and shiboken6.isValid(item) and contains(root, item):
        return item
    return None


def full_name(item: Item) -> str:
    """The path of the node in the project tree, "file/molecule/coordinates"."""
    names = []
    node: QStandardItem | None = item
    while node is not None:
        names.append(node.text())
        node = node.parent()
    return "/".join(reversed(names))
