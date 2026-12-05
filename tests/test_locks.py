"""Locks of node data (locks.py): bytes under a lease of another process are not written."""

from dataclasses import dataclass, field

from mir_commander.extensions.process.locks import NodeLocks
from mir_commander.node_data import NodeData


@dataclass(eq=False)
class Process:
    name: str


@dataclass
class Node:
    """What the locks need of an Item."""

    id: int = 1
    data: NodeData = field(default_factory=lambda: NodeData.from_bytes(b"data"))

    def get_id(self) -> int:
        return self.id

    def get_node_data(self) -> NodeData:
        return self.data


class Log:
    """What the actions did, in order."""

    def __init__(self):
        self.done: list[str] = []

    def action(self, text: str):
        return lambda: self.done.append(text)


def write(locks: NodeLocks, log: Log, process: Process, node: Node):
    locks.write(process, node, log.action(f"{process.name} wrote"), log.action(f"{process.name} busy"))  # type: ignore[arg-type]


def lease(locks: NodeLocks, process: Process, node: Node):
    locks.lease(process, node.id, 0, node.data)  # type: ignore[arg-type]


def read(locks: NodeLocks, log: Log, process: Process, node: Node):
    """A node_data: the grant leases the node, as the host's does."""

    def grant():
        log.done.append(f"{process.name} read")
        lease(locks, process, node)

    locks.read(process, node, grant)  # type: ignore[arg-type]


def test_a_write_without_other_leases_is_done_at_once_and_own_leases_do_not_hold_it_up():
    locks, log, node, writer = NodeLocks(), Log(), Node(), Process("writer")
    lease(locks, writer, node)
    write(locks, log, writer, node)
    assert log.done == ["writer wrote"]


def test_a_write_waits_for_the_leases_of_other_processes():
    locks, log, node = NodeLocks(), Log(), Node()
    writer, first, second = Process("writer"), Process("first"), Process("second")
    lease(locks, first, node)
    lease(locks, first, node)
    lease(locks, second, node)
    write(locks, log, writer, node)
    locks.release(first, node.id, 0)  # type: ignore[arg-type]
    locks.release(second, node.id, 0)  # type: ignore[arg-type]
    assert log.done == []  # the first holds one more lease
    locks.forget(first)  # type: ignore[arg-type]
    assert log.done == ["writer wrote"]


def test_a_write_that_would_wait_while_its_process_holds_leases_is_refused():
    locks, log, node, other = NodeLocks(), Log(), Node(), Node(id=2)
    writer, holder = Process("writer"), Process("holder")
    lease(locks, holder, node)
    lease(locks, writer, other)
    write(locks, log, writer, node)
    assert log.done == ["writer busy"]
    read(locks, log, holder, other)
    assert log.done == ["writer busy", "holder read"]  # the refused write left no lock


def test_leases_wait_while_a_write_waits_and_until_it_ends_unless_the_reader_holds_leases():
    locks, log, node, other = NodeLocks(), Log(), Node(), Node(id=2)
    writer, holder, reader, busy_reader = Process("writer"), Process("holder"), Process("reader"), Process("busy")
    lease(locks, holder, node)
    lease(locks, busy_reader, other)
    write(locks, log, writer, node)
    read(locks, log, reader, node)
    read(locks, log, busy_reader, node)
    read(locks, log, writer, node)
    assert log.done == ["busy read", "writer read"]
    locks.release(holder, node.id, 0)  # type: ignore[arg-type]
    assert log.done == ["busy read", "writer read"]  # busy_reader leased the node meanwhile
    locks.forget(busy_reader)  # type: ignore[arg-type]
    assert log.done == ["busy read", "writer read", "writer wrote"]
    locks.end(writer, node.id)  # type: ignore[arg-type]
    assert log.done[-1] == "reader read"


def test_writes_of_several_processes_take_turns_and_waiting_leases_come_first():
    locks, log, node = NodeLocks(), Log(), Node()
    first, second, reader = Process("first"), Process("second"), Process("reader")
    write(locks, log, first, node)
    write(locks, log, second, node)
    read(locks, log, reader, node)
    assert log.done == ["first wrote"]
    locks.end(second, node.id)  # type: ignore[arg-type]  # not its write
    locks.end(first, node.id)  # type: ignore[arg-type]
    assert log.done == ["first wrote", "reader read"]  # the second waits for the reader's lease
    locks.release(reader, node.id, 0)  # type: ignore[arg-type]
    assert log.done[-1] == "second wrote"


def test_the_exit_of_a_writer_gives_the_waiting_leases_and_the_next_write():
    locks, log, node = NodeLocks(), Log(), Node()
    first, second, reader = Process("first"), Process("second"), Process("reader")
    write(locks, log, first, node)
    write(locks, log, second, node)
    read(locks, log, reader, node)
    locks.forget(first)  # type: ignore[arg-type]
    assert log.done == ["first wrote", "reader read"]  # the second waits for the reader's lease
    locks.forget(reader)  # type: ignore[arg-type]
    assert log.done[-1] == "second wrote"


def test_leases_of_replaced_data_do_not_hold_a_write_up():
    locks, log, node = NodeLocks(), Log(), Node()
    writer, holder = Process("writer"), Process("holder")
    lease(locks, holder, node)
    node.data = NodeData.from_bytes(b"replaced")
    write(locks, log, writer, node)
    assert log.done == ["writer wrote"]
