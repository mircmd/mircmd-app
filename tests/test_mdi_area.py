"""The MDI area: actions of a control panel go to the windows of its program."""

from typing import Any

from PySide6.QtWidgets import QMdiSubWindow

from mir_commander.mdi_area import MdiArea


class Program:
    def __init__(self):
        self.indices: list[int] = []

    def action_event(self, action: str, data: dict[str, Any], instance_index: int):
        self.indices.append(instance_index)


def test_apply_for_all_numbers_only_the_windows_of_the_program(qapp):
    area = MdiArea(None)  # type: ignore[arg-type]  # the project window is needed only to open programs
    windows = []
    for program_id in ("a", "b", "a", "b", "a"):
        window: Any = QMdiSubWindow()
        window.program_id, window.program = program_id, Program()
        area.addSubWindow(window)
        window.show()
        area.setActiveSubWindow(window)
        windows.append(window)
    area.update_program_event("a", True, "x:click", {})
    assert sorted(i for w in windows if w.program_id == "a" for i in w.program.indices) == [0, 1, 2]
    assert windows[-1].program.indices == [0]  # the active window first
    assert all(not w.program.indices for w in windows if w.program_id == "b")
