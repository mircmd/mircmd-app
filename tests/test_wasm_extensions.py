"""WASM extensions, protocol v1: node data in shared memory, mapped read-only into the modules."""

import gc
import json
import mmap
import os
import resource
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import wasmtime as wt
from pydantic import ValidationError
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from mir_commander.builtin_extensions.utils.data_structures.atomic_coordinates import (
    AtomicCoordinates,
    atomic_coordinates_to_bytes,
    bytes_to_atomic_coordinates,
)
from mir_commander.builtin_extensions.utils.data_structures.layout import LayoutError
from mir_commander.extensions.manifest import ExtensionManifest, ExtensionProtocol, Metadata
from mir_commander.extensions.wasm import files
from mir_commander.extensions.wasm import runtime as rt
from mir_commander.extensions.wasm.program import FrameProgram, WasmProgramExtension, WasmProgramSection, _NodeAccess
from mir_commander.node_data import ARENAS, LARGE_NODE, NodeData

EXTENSIONS_REPO = Path(__file__).resolve().parents[2] / "mircmd-extensions/mircmd-chemistry-extensions"
IMPORTER_WASM = EXTENSIONS_REPO / "files-importer/target/wasm32-unknown-unknown/release/files_importer_extension.wasm"
EDITOR_WASM = Path(
    os.environ.get(
        "MIRCMD_CARTESIAN_EDITOR_WASM",
        EXTENSIONS_REPO / "cartesian-editor/target/wasm32-unknown-unknown/release/cartesian_editor_extension.wasm",
    )
)
NODE_TYPE = "mircmd:chemistry:atomic_coordinates"
TRAJECTORY = Path(__file__).resolve().parents[2] / "files/simulation.pos_00.xyz"

# A module that reads and writes the node region directly, and asks the host to write.
PROBE = """
(module
  (import "mircmd" "node_write" (func $write (param i64 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (data (i32.const 64) "\\2a")
  (func (export "read") (param $p i32) (result i32) (i32.load8_u (local.get $p)))
  (func (export "poke") (param $p i32) (i32.store8 (local.get $p) (i32.const 7)))
  (func (export "ask") (param $offset i64) (result i32) (call $write (local.get $offset) (i32.const 64) (i32.const 1)))
  (func (export "spin") (loop $l (br $l)))
)
"""


def water() -> AtomicCoordinates:
    return AtomicCoordinates(
        np.array([8, 1, 1]), np.array([0.0, 0.76, -0.76]), np.array([0.0, 0.59, 0.59]), np.zeros(3)
    )


def probe(data: NodeData, writable: bool, timeout_ms: int = 3000) -> tuple[rt.Instance, _NodeAccess, int]:
    access = _NodeAccess(data, writable, lambda kind, payload: None)
    module = wt.Module(rt.engine(), PROBE)
    instance = rt.Instance(module, "probe", access.handlers(), {"node": 1 << 20}, timeout_ms=timeout_ms)
    access.instance = lambda: instance
    offset, _ = instance.map("node", data)
    return instance, access, offset


def test_only_protocol_v1_is_known():
    metadata = {"id": "a", "name": "a", "version": "1", "publisher": "a", "description": ""}
    assert ExtensionManifest(type="program", protocol="v1", metadata=metadata).protocol == ExtensionProtocol.V1
    with pytest.raises(ValidationError):
        ExtensionManifest(type="program", protocol="v4", metadata=metadata)


def test_node_data_is_shared_and_read_only():
    data = NodeData.from_bytes(b"hello world")
    view = data.view()
    with pytest.raises(TypeError):
        view[0] = 0  # type: ignore[index]
    data.write(0, b"J")
    assert bytes(view) == b"Jello world"  # the same memory, not a copy
    with pytest.raises(ValueError):
        data.write(10, b"too long")
    assert bytes(NodeData.from_bytes(b"").view()) == b""


def test_layout_readers_are_views():
    data = NodeData.from_bytes(atomic_coordinates_to_bytes(water()))
    coordinates = bytes_to_atomic_coordinates(data.view())
    assert coordinates.atomic_num.tolist() == [8, 1, 1]
    assert not coordinates.x.flags.writeable
    data.write(32, np.float64(1.5).tobytes())  # x[0]: the arrays follow the change
    assert coordinates.x[0] == 1.5
    with pytest.raises(LayoutError):
        bytes_to_atomic_coordinates(b"XXXX" + bytes(12))


def test_module_reads_mapped_data_and_cannot_write_it():
    data = NodeData.from_bytes(b"hello")
    instance, _, offset = probe(data, writable=False)
    assert instance.call("read", offset) == ord("h")
    data.write(0, b"y")
    assert instance.call("read", offset) == ord("y")  # the host's change is visible at once
    with pytest.raises(rt.Trapped) as trap:
        instance.call("poke", offset)
    assert not trap.value.interrupted
    assert bytes(data.view()) == b"yello"


def test_writes_go_through_the_host_with_permission():
    data = NodeData.from_bytes(b"hello")
    instance, access, offset = probe(data, writable=False)
    assert instance.call("ask", 1) == rt.DENIED
    instance, access, offset = probe(data, writable=True)
    assert instance.call("ask", 1) == rt.OK
    assert bytes(data.view()) == b"h*llo" and access.dirty
    assert instance.call("read", offset + 1) == 42
    assert instance.call("ask", 5) == rt.INVALID  # beyond the node


def test_replaced_data_is_mapped_into_the_region():
    instance, access, _ = probe(NodeData.from_bytes(b"x" * 100_000), writable=True)
    pointer = access.replace(b"short", None)  # the module learns where the new data starts
    assert pointer > 0 and instance.call("read", pointer) == ord("s")
    region = instance.regions["node"]
    assert region.pointer == pointer and region.size == 5 and region.extent % mmap.PAGESIZE == 0
    assert region.extent < 100_000  # the previous data's extra pages are ordinary memory again
    assert access.replace(b"z" * (2 << 20), None) == rt.FAILED  # beyond the region


def arena_free() -> int:
    return sum(free for _, free, _ in ARENAS.stats())


def test_small_nodes_share_an_arena():
    nodes = [NodeData.from_bytes(bytes([i % 256]) * 700) for i in range(1000)]
    assert len({node.fd for node in nodes}) == 1  # one descriptor for all of them
    assert all(node.offset % 16 == 0 for node in nodes)
    assert all(bytes(node.view()[:1]) == bytes([i % 256]) for i, node in enumerate(nodes))


def test_views_keep_the_slice_until_released():
    node = NodeData.from_bytes(b"a" * 1000)
    array = np.frombuffer(node.view(), dtype=np.uint8)
    free = arena_free()
    del node
    gc.collect()
    assert arena_free() == free  # the numpy array still reads the slice: it is not given away
    assert array[0] == ord("a")
    del array
    gc.collect()
    assert arena_free() == free + 1008  # 1000 bytes, aligned to 16


def test_node_freed_while_arenas_are_locked():
    # the garbage collector may free a node inside ARENAS.allocate() on the same thread
    node = NodeData.from_bytes(b"x" * 100)
    free = arena_free()
    with ARENAS._lock:
        node.__del__()  # used to wait for the lock forever
    assert arena_free() == free + 112  # freed once the lock is available


def test_large_node_gets_its_own_arena():
    before = len(ARENAS.stats())
    node = NodeData(LARGE_NODE + 1)
    assert [dedicated for *_, dedicated in ARENAS.stats()].count(True) >= 1
    assert node.offset == 0 and len(ARENAS.stats()) == before + 1
    del node
    gc.collect()
    assert len(ARENAS.stats()) == before  # returned to the system


@pytest.mark.skipif(not (IMPORTER_WASM.is_file() and TRAJECTORY.is_file()), reason="Build the importer first")
def test_many_nodes_need_few_descriptors():
    # GUI applications on macOS start with a limit of 256 open files
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
    try:
        _, nodes = files.import_file(IMPORTER_WASM, TRAJECTORY)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    with_data = [n for n in nodes if n.data.size]
    assert len(with_data) > 900 and len({n.data.fd for n in with_data}) <= 2


def test_watchdog_interrupts_a_hung_call():
    instance, _, _ = probe(NodeData.from_bytes(b"x"), writable=False, timeout_ms=100)
    t0 = time.monotonic()
    with pytest.raises(rt.Trapped) as trap:
        instance.call("spin")
    assert trap.value.interrupted and time.monotonic() - t0 < 2


@pytest.mark.skipif(not IMPORTER_WASM.is_file(), reason="Build the files importer first")
def test_importer_creates_nodes_in_shared_memory(tmp_path):
    source = tmp_path / "water.xyz"
    source.write_text("3\nWater\nO 0 0 0\nH 0.7586 0 0.5043\nH -0.7586 0 0.5043\n")
    root, nodes = files.import_file(IMPORTER_WASM, source)
    assert nodes[root].type_id == "mircmd:chemistry:molecule"
    coordinates = next(n for n in nodes if n.type_id == NODE_TYPE)
    assert coordinates.data.fd is not None or os.name == "nt"
    assert bytes_to_atomic_coordinates(coordinates.data.view()).x.tolist() == [0.0, 0.7586, -0.7586]
    unknown = tmp_path / "notes.txt"
    unknown.write_text("not a chemistry file")
    with pytest.raises(files.NotMine):
        files.import_file(IMPORTER_WASM, unknown)


@pytest.fixture
def qapp(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app, "icons", SimpleNamespace(get_icon_path=lambda _: None), raising=False)
    return app


def pump(app, condition, seconds=10.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return condition()


@pytest.mark.skipif(not EDITOR_WASM.is_file(), reason="Build the Cartesian Editor first")
def test_cartesian_editor_edits_shared_data_and_notifies(qapp):
    from mir_commander.item import Item

    item = Item("water", NODE_TYPE, atomic_coordinates_to_bytes(water()))
    extension = WasmProgramExtension(
        Metadata(id="test:editor", name="Cartesian Editor", version="4", publisher="test", description=""),
        EDITOR_WASM.parent,
        EDITOR_WASM,
        WasmProgramSection(supported_node_types=[NODE_TYPE], capabilities=["project.write"]),
    )
    changes = []
    program = FrameProgram(item=item, extension=extension)
    program.node_changed_signal.connect(lambda node_id, details: changes.append((node_id, details)))
    view = program.get_widget()
    view.resize(640, 360)
    view.show()
    assert pump(qapp, lambda: view.state == "running" and view.frame is not None), view.message

    def key(code, text=""):
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            qapp.sendEvent(
                view,
                QKeyEvent(kind, code, Qt.KeyboardModifier.NoModifier, text if kind == QEvent.Type.KeyPress else ""),
            )
            pump(qapp, lambda: False, 0.05)

    key(Qt.Key.Key_Right)  # from the symbol of atom 1 to its x
    for ch in "1.25":
        key(ord(ch), ch)
    key(Qt.Key.Key_Return)
    assert pump(qapp, lambda: bool(changes))
    assert bytes_to_atomic_coordinates(item.get_data()).x.tolist() == [1.25, 0.76, -0.76]
    assert changes == [(item.get_id(), {"action": "new_position", "index": 0})]

    changes.clear()
    key(Qt.Key.Key_Delete)  # the selected row (moved down after Enter): atom 2
    assert pump(qapp, lambda: bool(changes))
    assert bytes_to_atomic_coordinates(item.get_data()).atomic_num.tolist() == [8, 1]
    assert changes == [(item.get_id(), {"action": "remove_atoms", "indices": [1]})]
    assert json.dumps(changes)  # details are plain JSON for other programs
    view.close()
