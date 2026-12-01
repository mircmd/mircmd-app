"""The subtree a program or an exporter sees: nodes are found by id."""

import pytest

from mir_commander.extensions.process import tree
from mir_commander.item import Item


def test_a_node_is_found_without_walking_the_subtree(qapp, monkeypatch):
    """A program reads the nodes of a trajectory one by one: walking thousands of them for each would be quadratic."""
    root, child, outside = Item("root", "t", b"r"), Item("child", "t", b"c"), Item("outside", "t", b"o")
    root.appendRow(child)
    monkeypatch.setattr(tree, "walk", lambda _: pytest.fail("the subtree was walked"))
    assert tree.find(root, child.get_id()) is child and tree.find(root, root.get_id()) is root
    assert tree.find(root, outside.get_id()) is None and tree.find(child, root.get_id()) is None
    assert tree.find(root, [child.get_id()]) is None and tree.find(root, True) is None  # ids come from extensions
