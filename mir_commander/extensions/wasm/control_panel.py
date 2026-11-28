"""The control panel of a WASM program: the program describes blocks, the host decides how to show them.

A block is a view of ui_dsl (Root) with
- title: the header of the block;
- expanded: whether the block is open at first;
- enabled: whether the widgets of the block work;
- content: patch operations applied right after the blocks are built, for what the models do not hold
  (the rows of tables, the nodes of trees).

The ids are unique across all blocks: a patch may change widgets of any of them at once. Now the blocks lie one under
another in a dock, and the user collapses and expands them by their headers.

One panel serves all windows of a program and shows the active one:
- when a window becomes active, the panel asks its program for the blocks, with the program's current values,
  and builds them; the blocks the user collapsed stay collapsed;
- while the window stays active, the program changes the shown widgets with patches; patches of other windows
  are not shown (their values come with their blocks when they become active);
- the events of the widgets go to the program as actions ("<id>:<action>" and a payload): to the active window
  or, with "Apply for all", to every window of the program.
"""

import logging
import weakref
from typing import Any

from pydantic import Field, TypeAdapter
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from mir_commander.extensions.wasm.gpu import GpuProgram
from mir_commander.extensions.wasm.program import FrameProgram, WasmProgramExtension
from mir_commander.sdk.base_program import BaseControlPanel, BaseProgram
from mir_commander.sdk.ui_dsl.builder import Builder, PatchError
from mir_commander.sdk.ui_dsl.schema import Root
from mir_commander.sdk.widgets import StackItemLayout, VerticalStackLayout

logger = logging.getLogger(__name__)


class _Block(Root):
    title: str = Field(..., min_length=1)
    expanded: bool = True
    # Off: the whole block is grayed, whatever its widgets say.
    enabled: bool = True
    content: list[Any] = Field(default=[])


_BLOCKS = TypeAdapter(list[_Block])


class WasmControlPanel(BaseControlPanel):
    def __init__(self, extension: WasmProgramExtension):
        super().__init__()
        self._extension = extension
        self._widget = QWidget()
        self._layout = QVBoxLayout(self._widget)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._content: QWidget | None = None
        # The blocks being shown: their widgets and, by title, their places in the stack.
        self._builder: Builder | None = None
        self._items: dict[str, StackItemLayout] = {}
        self._program: weakref.ref[FrameProgram | GpuProgram] | None = None
        # Blocks collapsed or expanded by the user, by title: kept when the panel is built again.
        self._expanded: dict[str, bool] = {}

    def get_widget(self) -> QWidget:
        return self._widget

    def allows_apply_for_all(self) -> bool:
        section = self._extension.section.control_panel
        return section is not None and section.apply_for_all

    def update_event(self, program_state: bytes) -> None:
        pass

    def program_activated(self, program: BaseProgram) -> None:
        if not isinstance(program, FrameProgram | GpuProgram):
            return
        current = self._program() if self._program else None
        if current is not program:
            if current is not None:
                try:
                    current.control_panel_signal.disconnect(self._on_program)
                except (RuntimeError, TypeError):
                    pass  # the program is gone
            program.control_panel_signal.connect(self._on_program)
            self._program = weakref.ref(program)
        program.request_control_panel()

    def _on_program(self, kind: str, payload: Any):
        if kind == "blocks":
            self.show_blocks(payload)
        elif kind == "patch":
            self.patch(payload)

    def show_blocks(self, blocks: Any):
        """Shows the blocks a program described, parsed JSON; None: the program has no panel."""
        self._expanded |= {title: item.expanded for title, item in self._items.items()}
        self._builder, self._items = None, {}
        if blocks is None:
            content: QWidget = self._message(self.tr("The program has no settings"))
        else:
            try:
                content = self._build_blocks(blocks)
            except ValueError as error:  # invalid configs, or invalid operations of their content
                logger.error("[%s] invalid control panel: %s", self._extension.metadata.id, error)
                self._builder, self._items = None, {}
                content = self._message(self.tr("The program described its control panel incorrectly"))
        if self._content is not None:
            self._layout.removeWidget(self._content)
            self._content.deleteLater()
        self._layout.addWidget(content)
        self._content = content

    def _build_blocks(self, blocks: Any) -> QWidget:
        parsed = _BLOCKS.validate_python(blocks)
        self._builder = Builder(self._extension.root, self.program_action_signal.emit)
        widgets = [self._builder.build(block) for block in parsed]
        for block, widget in zip(parsed, widgets, strict=True):
            widget.setEnabled(block.enabled)
        # Before the blocks are laid out: an expanded block takes the height of its content.
        self._builder.patch([op for block in parsed for op in block.content])

        stack = VerticalStackLayout()
        for block, widget in zip(parsed, widgets, strict=True):
            expanded = self._expanded.get(block.title, block.expanded)
            self._items[block.title] = stack.add_widget(block.title, widget, expanded)
        content = QWidget()
        content.setLayout(stack)
        return content

    def patch(self, operations: Any):
        """Changes the widgets of the blocks being shown; an invalid patch changes nothing."""
        if self._builder is None:
            return
        try:
            self._builder.patch(operations)
        except PatchError as error:
            logger.error("[%s] invalid patch of the control panel: %s", self._extension.metadata.id, error)
            return
        for item in self._items.values():
            item.update_height()

    @staticmethod
    def _message(text: str) -> QLabel:
        label = QLabel(text, alignment=Qt.AlignmentFlag.AlignCenter, wordWrap=True)
        label.setEnabled(False)
        return label
