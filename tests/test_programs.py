"""Windows of program extensions: a process for every window, frames, the panel, writes, crashes, hangs."""

import struct
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton

from mir_commander.extensions.extensions_manager import ExtensionsManager
from mir_commander.extensions.process import process as process_module
from mir_commander.extensions.process.control_panel import ProcessControlPanel
from mir_commander.extensions.process.program import (
    ProcessProgram,
    ProgramPackage,
    ProgramProcess,
    extensions_reloaded,
)
from mir_commander.item import Item
from tests.helpers import make_package, pump
from tests.test_keys import key_event

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="extension processes are not supported on Windows")

SECTION = {"program": {"supported_node_types": ["test:root"], "capabilities": ["project.write"], "control_panel": {}}}


@pytest.fixture
def package(qapp, tmp_path) -> Iterator[ProgramPackage]:
    make_package(tmp_path, "program", "program.py", SECTION)
    extensions = ExtensionsManager()
    extensions.load_extensions(tmp_path)
    program = next(p for p in extensions.get_programs() if p.manifest.metadata.id == "test:program")
    yield program.package
    ProgramProcess.stop_all()


class Window:
    """A program window as the MDI area holds it, with what it reports."""

    def __init__(self, item: Item, package: ProgramPackage):
        self.program = ProcessProgram(item=item, package=package)
        self.messages: list[str] = []
        self.changes: list[tuple[int, Any]] = []
        self.program.send_message_signal.connect(lambda _channel, text: self.messages.append(text))
        self.program.node_changed_signal.connect(lambda node, details: self.changes.append((node, details)))
        self.view = self.program.view
        self.view.resize(64, 48)
        self.view.show()
        assert pump(lambda: self.view.state == "running" and self.view.frame is not None), self.view.state

    def pixel(self) -> int:
        assert self.view.frame is not None
        _, _, _, offset = self.view.frame
        return struct.unpack_from("<I", self.program.frame.view(offset, 4))[0]

    def popen(self) -> subprocess.Popen:
        process = self.program.process._process
        assert process is not None and process._popen is not None
        return process._popen

    def act(self, name: str):
        self.program.action_event(f"{name}:click", {}, 0)

    def wait_message(self, text: str) -> bool:
        return pump(lambda: any(text in message for message in self.messages))

    def overlay_text(self) -> str:
        return " ".join(label.text() for label in self.view.findChildren(QLabel) if label.isVisible())

    def button(self, text: str) -> QPushButton:
        return next(b for b in self.view.findChildren(QPushButton) if b.text() == text and b.isVisible())

    def close(self):
        self.program.close_event()
        self.view.close()


def node(data: bytes = b"\x80root") -> Item:
    root = Item("root", "test:root", data)
    root.appendRow(Item("child", "test:leaf", b"child"))
    return root


def test_every_window_has_its_own_process_and_draws_its_frames(package):
    first, second = Window(node(b"\x80"), package), Window(node(b"\x20"), package)
    assert first.popen().pid != second.popen().pid and len(ProgramProcess.running) == 2
    assert first.pixel() == 0xFF800000 and second.pixel() == 0xFF200000


def test_a_closed_window_frees_its_frame_and_ends_its_process(package):
    first, second = Window(node(b"\x80"), package), Window(node(b"\x20"), package)
    second.view.setFocus()
    assert pump(lambda: second.view.hasFocus() and second.view.inflight is None)
    frame, popen = second.program.frame, second.popen()
    second.close()  # the window loses the focus after close_window, and is hidden
    assert frame.fd is None and frame.map.closed
    assert pump(lambda: list(ProgramProcess.running) == [first.program.window_id])
    assert popen.returncode == 0  # the test program dies on a message about a window that it has closed
    assert first.view.state == "running"
    first.close()
    second.close()
    assert pump(lambda: ProgramProcess.running == {})


def test_a_window_closed_while_its_frame_is_drawn(package):
    """close_window is a request: the program may still read the nodes of the window for the frame it is drawing."""
    for _ in range(5):
        window = Window(node(), package)
        popen = window.popen()
        window.view.request_render()  # a frame in flight: the program reads the window's root for it
        window.close()
        assert pump(lambda: ProgramProcess.running == {}) and popen.returncode == 0


def test_empty_data_replace_a_node(package):
    item = node()
    window = Window(item, package)
    window.act("empty")
    assert window.wait_message("emptied True None") and item.get_node_data().size == 0


def test_a_write_is_seen_by_the_other_windows(package):
    item = node()
    writer, reader = Window(item, package), Window(item, package)
    writer.program.node_changed_signal.connect(reader.program.node_changed_event)  # what the MDI area does
    version = item.get_version()
    writer.act("write")
    assert writer.wait_message("written True")
    assert bytes(item.get_data())[:1] == b"\x07" and item.get_version() == version + 1
    assert pump(lambda: writer.changes == [(item.get_id(), {"action": "seven"})])
    assert reader.wait_message('"op": "data"') and reader.wait_message('"action": "seven"')
    assert pump(lambda: reader.pixel() == 0xFF070000)  # the reader drew the new data


def test_writes_without_a_commit_are_announced_anyway(package):
    item = node()
    window = Window(item, package)
    window.act("nocommit")
    assert window.wait_message("after the write")
    assert window.changes == [(item.get_id(), None)] and bytes(item.get_data())[:1] == b"\x09"


def test_a_write_is_announced_when_its_process_crashes(package):
    item = node()
    writer, reader = Window(item, package), Window(item, package)
    writer.program.node_changed_signal.connect(reader.program.node_changed_event)
    writer.act("writecrash")
    assert pump(lambda: writer.view.state == "stopped") and writer.changes == [(item.get_id(), None)]
    assert pump(lambda: reader.pixel() == 0xFF0B0000)


@pytest.fixture
def three(qapp, tmp_path) -> Iterator[tuple[ProgramPackage, ProgramPackage, ProgramPackage]]:
    """Three programs from the same script: three processes."""
    for name in ("writer", "holder", "reader"):
        make_package(tmp_path, "program", "program.py", SECTION, name=name)
    extensions = ExtensionsManager()
    extensions.load_extensions(tmp_path)
    packages = {p.manifest.metadata.id: p.package for p in extensions.get_programs()}
    yield packages["test:writer"], packages["test:holder"], packages["test:reader"]
    ProgramProcess.stop_all()


def test_a_write_waits_until_other_processes_release_the_node(three):
    """Bytes under a lease do not change; a lease asked for meanwhile waits for the end of the write and sees it."""
    item = node()
    writer, holder, reader = (Window(item, package) for package in three)
    holder.act("hold")
    assert holder.wait_message("holding 128")
    writer.act("write")
    assert not pump(lambda: any("written" in m for m in writer.messages), 0.5)
    assert bytes(item.get_data())[:1] == b"\x80"
    reader.act("read")  # the reader holds no leases: it waits for the write
    assert not pump(lambda: any("read" in m for m in reader.messages), 0.5)
    holder.act("drop")
    assert writer.wait_message("written True") and bytes(item.get_data())[:1] == b"\x07"
    assert reader.wait_message("read 7")  # after the commit, the whole change


def test_a_write_that_would_wait_while_its_process_holds_leases_is_busy(three):
    item = node()
    writer, holder, _ = (Window(item, package) for package in three)
    holder.act("hold")
    assert holder.wait_message("holding")
    writer.act("holdwrite")
    assert writer.wait_message("holdwrite busy") and bytes(item.get_data())[:1] == b"\x80"


def test_the_leases_of_an_exited_process_hold_nothing_up(three):
    item = node()
    writer, holder, _ = (Window(item, package) for package in three)
    holder.act("hold")
    assert holder.wait_message("holding")
    writer.act("write")
    assert not pump(lambda: any("written" in m for m in writer.messages), 0.5)
    holder.act("crash")
    assert writer.wait_message("written True")


def test_a_frame_answered_unchanged_stays_on_screen(package, caplog):
    window = Window(node(), package)
    shown, pixel = window.view.frame, window.pixel()
    assert shown is not None
    window.act("still")
    assert window.wait_message("still")
    window.view.request_render()
    assert window.wait_message(f"unchanged {shown[0]}")
    assert pump(lambda: window.view.inflight is None)
    assert window.view.frame == shown and window.pixel() == pixel
    window.view.resize(200, 150)  # a frame of another size cannot be kept
    assert window.wait_message(f"unchanged {round(200 * window.view.devicePixelRatioF())}")
    assert pump(lambda: "no frame of this size to keep" in caplog.text)
    assert window.view.frame == shown


def test_replace_and_insert(package):
    item = node()
    window = Window(item, package)
    window.act("replace")
    assert window.wait_message("replaced True")
    assert bytes(item.get_data()) == b"replaced" and window.changes == [(item.get_id(), {"action": "replace"})]
    child = Item("imported", "test:leaf", b"new")
    item.appendRow(child)
    window.program.nodes_inserted_event(item, item.rowCount() - 1, child)
    assert window.wait_message('"op": "insert"') and window.wait_message('"name": "imported"')


def test_what_a_program_may_not_do(package, tmp_path):
    window = Window(node(), package)
    window.act("outside")
    assert window.wait_message("outside denied")
    window.act("readonly")
    assert window.wait_message("readonly ok")  # the arena came with a read-only descriptor


def test_without_the_capability_nothing_is_written(qapp, tmp_path):
    make_package(tmp_path, "program", "program.py", {"program": {"supported_node_types": ["test:root"]}})
    extensions = ExtensionsManager()
    extensions.load_extensions(tmp_path)
    package = next(p for p in extensions.get_programs() if p.manifest.metadata.id == "test:program").package
    item = node()
    window = Window(item, package)
    window.act("write")
    assert window.wait_message("written False") and bytes(item.get_data())[:1] == b"\x80"
    ProgramProcess.stop_all()


def test_the_control_panel_and_the_menu(package):
    window = Window(node(), package)
    panel = ProcessControlPanel(package)
    panel.program_action_signal.connect(lambda action, data: window.program.action_event(action, data, 0))
    panel.program_activated(window.program)
    labels = lambda: {label.text() for label in panel.get_widget().findChildren(QLabel)}
    assert pump(lambda: "none" in labels())
    next(b for b in panel.get_widget().findChildren(QPushButton) if b.text() == "patch").click()
    assert pump(lambda: "clicked" in labels())
    assert pump(lambda: window.program.ui._menu is not None)
    menu = window.program.ui._menu
    assert menu is not None
    action = menu.actions()[0]
    assert action.text() == "Go" and action.shortcut().toString() == "Ctrl+G"  # Mod: Cmd on macOS, Ctrl elsewhere


def test_dialog_image_title_and_keys(package, tmp_path, monkeypatch):
    image = tmp_path / "image.png"
    monkeypatch.setenv("MIRCMD_TEST_IMAGE", str(image))  # the process inherits the environment
    item = node()
    window = Window(item, package)
    window.act("dialog")
    assert pump(lambda: window.program.ui._dialog is not None)
    window.act("save")
    assert window.wait_message("saved True") and image.exists()
    image.write_bytes(b"old")
    window.messages.clear()
    window.act("save")  # the file exists: the host asks
    assert pump(lambda: any(b.isVisible() for b in window.view.findChildren(QMessageBox)))
    box = next(b for b in window.view.findChildren(QMessageBox) if b.isVisible())
    box.button(QMessageBox.StandardButton.No).click()
    assert window.wait_message("saved False") and image.read_bytes() == b"old"

    titles: list[str] = []
    window.program.update_window_title_signal.connect(titles.append)
    window.act("show")
    assert pump(lambda: titles == ["root/child"]) and window.program.get_title() == "root/child"

    event = key_event(Qt.Key.Key_A, "A", "KeyA", Qt.KeyboardModifier.ShiftModifier)
    window.view.keyPressEvent(event)
    assert window.wait_message("key A KeyA ['shift']")


def test_an_image_that_cannot_be_written_is_an_error(package, tmp_path, monkeypatch):
    monkeypatch.setenv("MIRCMD_TEST_IMAGE", str(tmp_path / "missing" / "image.png"))
    window = Window(node(), package)
    window.act("save")
    assert window.wait_message("saved None failed")  # the program tells the user, the host only logs it


def test_waiting_for_the_answer_of_the_user_is_not_a_hang(package, tmp_path, monkeypatch):
    """While the host asks whether to overwrite the image, the program waits for the host, not the other way round."""
    monkeypatch.setattr(process_module, "BUSY_AFTER_MS", 200)
    image = tmp_path / "image.png"
    image.write_bytes(b"old")
    monkeypatch.setenv("MIRCMD_TEST_IMAGE", str(image))
    window = Window(node(), package)
    window.act("save")
    assert pump(lambda: any(b.isVisible() for b in window.view.findChildren(QMessageBox)))
    window.view.request_render()  # the program answers it only after the host has answered the program
    assert not pump(lambda: window.view.busy, 1.0)
    next(b for b in window.view.findChildren(QMessageBox) if b.isVisible()).button(
        QMessageBox.StandardButton.No
    ).click()
    process = window.program.process._process
    assert process is not None
    process._check_busy()  # as the timer may do before the program answers: the wait for the user does not count
    assert not window.view.busy
    assert window.wait_message("saved False")


def test_wheel_pixels_are_physical_like_the_coordinates(package):
    window = Window(node(), package)
    assert window.view.frame is not None
    w, h, _, offset = window.view.frame
    window.view.frame = (w, h, 2.0, offset)  # a frame drawn for two physical pixels per logical one
    no_button, no_modifier = Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier
    position, pixels, angle = QPointF(10, 10), QPoint(3, 4), QPoint(0, 120)
    event = QWheelEvent(position, position, pixels, angle, no_button, no_modifier, Qt.ScrollPhase.NoScrollPhase, False)
    window.view.wheelEvent(event)
    assert window.wait_message("wheel 6 8")


@pytest.mark.parametrize(
    "hello, reason",
    [("protocol2", "speaks protocol 2, its package says 1"), ("late", "sent log before hello")],
)
def test_a_wrong_start_is_shown_with_its_reason(qapp, tmp_path, monkeypatch, hello, reason):
    monkeypatch.setenv("MIRCMD_TEST_HELLO", hello)  # the process inherits the environment
    make_package(tmp_path, "program", "bad_hello.py", {"program": {"supported_node_types": ["test:root"]}})
    extensions = ExtensionsManager()
    extensions.load_extensions(tmp_path)
    window = ProcessProgram(item=node(), package=next(iter(extensions.get_programs())).package)
    window.view.show()
    assert pump(lambda: window.view.state == "stopped")
    assert reason in " ".join(label.text() for label in window.view.findChildren(QLabel))
    ProgramProcess.stop_all()


def test_at_the_exit_the_process_ends_by_itself(package):
    """The end of the channel is enough: SIGTERM comes only if the process does not end in time."""
    popen = Window(node(), package).popen()
    ProgramProcess.stop_all()
    assert popen.returncode == 0


def test_a_crash_leaves_the_last_frame_and_a_restart(package):
    window, other = Window(node(), package), Window(node(), package)
    window.act("crash")
    assert pump(lambda: window.view.state == "stopped")
    assert "Program crashed: killed by signal SIGABRT" in window.overlay_text()
    assert window.view.frame is not None  # the last frame stays
    other.act("read")
    assert other.wait_message("read 128") and other.view.state == "running"  # the crash concerns one window only
    window.button("Restart").click()
    assert pump(lambda: window.view.state == "running") and pump(lambda: window.pixel() == 0xFF800000)


def test_a_hang_is_shown_and_stopped_by_the_user(package):
    window, other = Window(node(), package), Window(node(), package)
    window.act("hang")
    window.view.request_render()  # a request the program does not answer
    assert pump(lambda: window.view.busy, 5)
    other.act("read")
    assert other.wait_message("read 128") and not other.view.busy  # the hang concerns one window only
    assert "Program is not responding" in window.overlay_text()
    window.button("Stop").click()
    assert pump(lambda: window.view.state == "stopped")
    assert "Restart" in [b.text() for b in window.view.findChildren(QPushButton) if b.isVisible()]


def test_a_hanging_process_of_a_closed_window_is_stopped_by_the_host(package):
    before, after = Window(node(), package), Window(node(), package)
    for window in (before, after):
        window.act("hang")
    before.close()  # before the host has noticed the hang
    after.view.request_render()
    assert pump(lambda: after.view.busy, 5)
    after.close()
    assert pump(lambda: ProgramProcess.running == {}, 5)


def test_a_window_the_program_cannot_open(package):
    window = ProcessProgram(item=Item("fail-open", "test:root", b"x"), package=package)
    view = window.view
    assert pump(lambda: view.state == "stopped")
    assert "cannot show it" in " ".join(label.text() for label in view.findChildren(QLabel))


def test_a_new_version_restarts_the_windows(package, tmp_path):
    windows = [Window(node(), package), Window(node(), package)]
    old = {window.popen().pid for window in windows}
    extensions_reloaded({"test:program"}, set(), {"test:program": package})
    assert pump(lambda: all(w.view.state == "running" and w.popen().pid not in old for w in windows))
    assert Path(package.executable).exists()
