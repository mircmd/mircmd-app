"""Node data in shared memory: arenas, segments with read-only descriptors, arenas adopted from importers."""

import gc
import mmap
import subprocess
import sys

import pytest

from mir_commander.node_data import (
    ARENAS,
    DESCRIPTORS,
    LARGE_NODE,
    Arena,
    NodeData,
    Segment,
    raise_descriptor_limit,
    slice_size,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no descriptors of shared memory on Windows")


def free_bytes() -> int:
    return sum(free for _, free, _ in ARENAS.stats())


def test_small_nodes_share_an_arena_and_are_freed():
    before = free_bytes()
    nodes = [NodeData.from_bytes(bytes([i]) * 100) for i in range(50)]
    assert len({node.segment.id for node in nodes if node.segment}) == 1  # one segment, one descriptor
    assert [bytes(node.view())[:1] for node in nodes] == [bytes([i]) for i in range(50)]
    del nodes
    gc.collect()
    assert free_bytes() >= before


def test_a_view_keeps_the_slice():
    node = NodeData.from_bytes(b"abc")
    view = node.view()
    del node
    gc.collect()
    other = NodeData.from_bytes(b"xyz")  # cannot take the slice the view still reads
    assert bytes(view) == b"abc" and bytes(other.view()) == b"xyz"


def test_freeing_inside_allocate_on_the_same_thread():
    # the garbage collector may free a node inside ARENAS.allocate() on the same thread
    node = NodeData.from_bytes(b"x")
    with ARENAS._lock:
        del node
        gc.collect()
    assert NodeData.from_bytes(b"y").size == 1


def test_a_large_node_has_an_arena_of_its_own():
    before = len(ARENAS.stats())
    node = NodeData(LARGE_NODE + 1)
    assert node.offset == 0 and len(ARENAS.stats()) == before + 1
    del node
    gc.collect()
    assert len(ARENAS.stats()) == before  # returned to the system


def test_a_buffer_of_any_size_is_returned_when_its_nodes_are_freed():
    """An importer's buffer may be as large as its node, which need not be a multiple of the alignment."""
    before = len(ARENAS.stats())
    size = LARGE_NODE + 8
    segment = Segment(size, readonly_fd=True)
    arena = Arena(segment, dedicated=True, used=[(0, size)])
    ARENAS.adopt(arena)
    node = NodeData.in_arena(arena, 0, size)
    del node
    gc.collect()
    assert len(ARENAS.stats()) == before and segment.fd is None  # returned to the system
    shared = Arena(Segment(100), dedicated=False, used=[(80, 20)])  # the last node ends inside its slice
    shared.release(80, 20)
    assert shared.empty
    shared.close()


def test_another_process_maps_an_arena_read_only():
    node = NodeData.from_bytes(b"shared bytes")
    segment = node.segment
    assert segment is not None and segment.ro_fd is not None
    script = f"""
import mmap, os
fd = {segment.ro_fd}
view = mmap.mmap(fd, {segment.size}, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ)
print(view[{node.offset}:{node.offset + node.size}].decode())
try:
    mmap.mmap(fd, {segment.size}, flags=mmap.MAP_SHARED, prot=mmap.PROT_READ | mmap.PROT_WRITE)
    print("writable")
except PermissionError:
    print("read-only")
"""
    result = subprocess.run(
        [sys.executable, "-c", script], pass_fds=(segment.ro_fd,), capture_output=True, text=True, check=True
    )
    assert result.stdout.split("\n")[:2] == ["shared bytes", "read-only"]
    node.write(0, b"SHARED")  # a change of the host is seen through the same pages
    result = subprocess.run(
        [sys.executable, "-c", script], pass_fds=(segment.ro_fd,), capture_output=True, text=True, check=True
    )
    assert result.stdout.startswith("SHARED bytes")


def test_an_arena_from_a_buffer_that_holds_nodes():
    segment = Segment(1 << 20, readonly_fd=True)
    segment.view(0, 5)[:] = b"first"
    segment.view(32, 6)[:] = b"second"
    arena = Arena(segment, dedicated=False, used=[(0, 5), (32, 6)])
    ARENAS.adopt(arena)
    assert arena.free_bytes == segment.size - slice_size(5) - slice_size(6)  # the gap 16..32 is free too
    first, second = NodeData.in_arena(arena, 0, 5), NodeData.in_arena(arena, 32, 6)
    assert bytes(first.view()) == b"first" and bytes(second.view()) == b"second"
    assert arena.allocate(16) == 16  # the gap between them
    arena.release(16, 16)
    del first, second
    gc.collect()
    assert arena.empty or arena.segment.fd is None  # empty, or closed as a second empty arena


def test_segments_are_sparse():
    segment = Segment(256 << 20)  # untouched pages take no memory
    segment.view(0, 4)[:] = b"page"
    assert bytes(segment.view(0, 4)) == b"page" and mmap.PAGESIZE <= segment.size
    segment.close()


def test_the_limit_of_descriptors_is_raised():
    """256 descriptors (an application started from the Finder) are not enough for a thousand large nodes."""
    import resource  # Unix only

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
    try:
        wanted = DESCRIPTORS if hard == resource.RLIM_INFINITY else min(DESCRIPTORS, hard)
        assert raise_descriptor_limit() == wanted == resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
