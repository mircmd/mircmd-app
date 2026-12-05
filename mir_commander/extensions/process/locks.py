"""Node data under a lease does not change (docs/extensions/README.md, "Аренда"): a lease is a shared lock of the
node's bytes, a write into them an exclusive one, as PostgreSQL treats the pages of its shared buffers and SQLite its
database file.

- A lease (`node_data`) keeps the bytes for the process until its `release` or exit. A write into a node waits while
  other processes lease the node's data and is done after their release or exit. The writer's own leases do not hold
  it up: it does not read them while it writes.
- While a write waits, and until it ends (`node_commit`, the announcement of the writes, the writer's exit), a lease
  of the node for another process waits for the end: new readers do not put the write off forever, and a change of
  several writes is seen whole. A process that already holds leases gets its lease at once.
- A write that would have to wait while its process holds leases is refused ("busy"). So a waiting writer holds no
  leases and a holder of leases waits for no lock: waits never go round in a circle.
- `node_replace` does not wait: the new data take new bytes, and leases keep the previous ones.

The host never interrupts a process by time: a reader that keeps its lease holds a write up until the user stops it.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from mir_commander.node_data import NodeData

if TYPE_CHECKING:
    from mir_commander.extensions.process.process import ExtensionProcess
    from mir_commander.item import Item

Action = Callable[[], None]


@dataclass
class _Write:
    process: "ExtensionProcess"
    item: "Item"
    apply: Action  # writes and answers the request
    refuse: Action  # answers "busy"


@dataclass
class _Lock:
    """The writes and waiting leases of one node."""

    writer: "ExtensionProcess | None" = None  # its writes wait for leases, or are not announced yet
    pending: deque[_Write] = field(default_factory=deque)  # the writer's writes waiting for other processes' leases
    queue: deque[_Write] = field(default_factory=deque)  # writes of other processes waiting for the writer's end
    readers: list[tuple["ExtensionProcess", Action]] = field(default_factory=list)  # leases waiting for the end

    @property
    def idle(self) -> bool:
        return self.writer is None and not self.pending and not self.queue and not self.readers


class NodeLocks:
    def __init__(self):
        # leases of each process by (node id, version at the lease); several leases of one version are a list
        self._leases: dict[ExtensionProcess, dict[tuple[int, int], list[NodeData]]] = {}
        self._locks: dict[int, _Lock] = {}  # by node id

    # --- leases -----------------------------------------------------------------------------------------
    def lease(self, process: "ExtensionProcess", node_id: int, version: int, data: NodeData):
        self._leases.setdefault(process, {}).setdefault((node_id, version), []).append(data)

    def release(self, process: "ExtensionProcess", node_id: int, version: int):
        leases = self._leases.get(process, {})
        if datas := leases.get((node_id, version)):
            datas.pop()
            if not datas:
                del leases[(node_id, version)]
            self._retry()

    def holds(self, process: "ExtensionProcess") -> bool:
        return bool(self._leases.get(process))

    def _leased_by_others(self, item: "Item", process: "ExtensionProcess") -> bool:
        data = item.get_node_data()
        return any(
            leased is data
            for holder, leases in self._leases.items()
            if holder is not process
            for datas in leases.values()
            for leased in datas
        )

    # --- reads and writes -------------------------------------------------------------------------------
    def read(self, process: "ExtensionProcess", item: "Item", grant: Action):
        """`grant` leases the node to the process: now, or at the end of another process's write."""
        lock = self._locks.get(item.get_id())
        if lock is not None and lock.writer not in (None, process) and not self.holds(process):
            lock.readers.append((process, grant))
        else:
            grant()

    def write(self, process: "ExtensionProcess", item: "Item", apply: Action, refuse: Action):
        """`apply` writes into the node's data: now or after the leases of other processes; `refuse` answers "busy"
        when the write would wait while the process holds leases."""
        lock = self._locks.setdefault(item.get_id(), _Lock())
        write = _Write(process, item, apply, refuse)
        if lock.writer not in (None, process):
            self._wait(lock.queue, write)
        elif lock.pending or self._leased_by_others(item, process):
            if self._wait(lock.pending, write):
                lock.writer = process
        else:
            lock.writer = process
            apply()
        self._drop_idle(item.get_id())

    def _wait(self, writes: deque[_Write], write: _Write) -> bool:
        """Puts the write in `writes`; False if it is refused: its process holds leases."""
        if self.holds(write.process):
            write.refuse()
            return False
        writes.append(write)
        return True

    def end(self, process: "ExtensionProcess", node_id: int):
        """The writes of `process` into the node are announced: waiting leases are given, then the next write."""
        lock = self._locks.get(node_id)
        if lock is None or lock.writer is not process or lock.pending:
            return
        self._next(lock)
        self._drop_idle(node_id)

    def forget(self, process: "ExtensionProcess"):
        """The process has exited: its leases, writes and waits are gone."""
        self._leases.pop(process, None)
        for node_id, lock in list(self._locks.items()):
            lock.queue = deque(write for write in lock.queue if write.process is not process)
            lock.readers = [(reader, grant) for reader, grant in lock.readers if reader is not process]
            if lock.writer is process:
                lock.pending.clear()
                self._next(lock)
            self._drop_idle(node_id)
        self._retry()

    def _next(self, lock: _Lock):
        lock.writer = None
        readers, lock.readers = lock.readers, []
        for _, grant in readers:
            grant()
        while lock.queue and lock.writer is None:
            write = lock.queue.popleft()
            self.write(write.process, write.item, write.apply, write.refuse)

    def _retry(self):
        """Writes whose leases of other processes are released go on."""
        for node_id, lock in list(self._locks.items()):
            while lock.pending and lock.writer is not None:
                write = lock.pending[0]
                if self._leased_by_others(write.item, lock.writer):
                    break
                lock.pending.popleft()
                write.apply()
            self._drop_idle(node_id)

    def _drop_idle(self, node_id: int):
        if (lock := self._locks.get(node_id)) is not None and lock.idle:
            del self._locks[node_id]


LOCKS = NodeLocks()
