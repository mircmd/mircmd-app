"""Import and export of files by extension processes (docs/extensions/README.md, "Import", "Export").

An import tries the importers one by one, a new process each: the first that answers "done" wins. The nodes
it adds lie in staging buffers it wrote; once the process has exited, nobody writes there any more, and the
buffers become arenas of the nodes: their bytes are not copied after parsing.

An export runs one process that reads the node's subtree through leases and writes a temporary file next to
the target; the host replaces the target with it only on success.
"""

import bisect
import logging
import os
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal

from mir_commander.extensions.process import tree
from mir_commander.extensions.process.process import ExtensionProcess
from mir_commander.item import Item
from mir_commander.node_data import ALIGNMENT, ARENAS, LARGE_NODE, Arena, NodeData, slice_size
from mir_commander.shared_memory import Segment

if TYPE_CHECKING:
    from mir_commander.extensions.extensions_manager import FileExporterExtension, FileImporterExtension

logger = logging.getLogger(__name__)


@dataclass
class _Node:
    name: str
    node_type: str
    segment: Segment | None
    offset: int
    size: int
    children: list[int] = field(default_factory=list)
    main: bool = False


class _ImportedNodes:
    """What one importer process added, checked as it comes."""

    def __init__(self):
        self.nodes: dict[int, _Node] = {}
        self.root: int | None = None
        self._ranges: dict[int, list[tuple[int, int]]] = {}  # by segment id: (offset, end), sorted

    def add(self, process: ExtensionProcess, message: dict[str, Any]) -> int:
        parent, name, node_type = message.get("parent"), message["name"], message["node_type"]
        if not isinstance(name, str) or not isinstance(node_type, str) or not node_type:
            raise ValueError("name and node_type must be strings, node_type not empty")
        if parent is None and self.root is not None:
            raise ValueError("the import has a root already")
        if parent is not None and parent not in self.nodes:
            raise ValueError(f"no node {parent}")
        segment, offset, size = self._place(process, message)
        node_id = len(self.nodes) + 1
        self.nodes[node_id] = _Node(name, node_type, segment, offset, size)
        if parent is None:
            self.root = node_id
        else:
            self.nodes[parent].children.append(node_id)
        return node_id

    def _place(self, process: ExtensionProcess, message: dict[str, Any]) -> tuple[Segment | None, int, int]:
        size, offset = message.get("size", 0), message.get("offset", 0)
        if not isinstance(size, int) or not isinstance(offset, int) or size < 0 or offset < 0:
            raise ValueError("offset and size must be non-negative integers")
        if message.get("seg") is None:
            if size:
                raise ValueError("data without a buffer")
            return None, 0, 0
        segment = process.staging_segment(message["seg"])
        if offset % ALIGNMENT or offset + size > segment.size:
            raise ValueError(f"{size} bytes at {offset} do not fit the buffer, or the offset is not aligned")
        ranges = self._ranges.setdefault(segment.id, [])
        end = offset + slice_size(size)
        i = bisect.bisect(ranges, (offset, end))
        if (i > 0 and ranges[i - 1][1] > offset) or (i < len(ranges) and ranges[i][0] < end):
            raise ValueError(f"{size} bytes at {offset} overlap another node")
        ranges.insert(i, (offset, end))
        return segment, offset, size

    def set_main(self, numbers: Any) -> list[Any]:
        """The nodes that represent the file: those with these numbers, the root if there are none.
        Returns the numbers that are not of nodes."""
        numbers = numbers if isinstance(numbers, list) else [] if numbers is None else [numbers]
        unknown = [number for number in numbers if type(number) is not int or number not in self.nodes]
        named = [number for number in numbers if number not in unknown]
        for number in named or [self.root]:
            if number is not None:
                self.nodes[number].main = True
        return unknown

    def build(self, segments: list[Segment]) -> Item | None:
        """The nodes as items, their data in arenas made of the buffers; buffers without nodes are closed."""
        arenas = {}
        for segment in segments:
            used = [(n.offset, n.size) for n in self.nodes.values() if n.segment is segment]
            if not used:
                segment.close()
                continue
            dedicated = len(used) == 1 and used[0][1] > LARGE_NODE
            arenas[segment.id] = arena = Arena(segment, dedicated, used)
            ARENAS.adopt(arena)
        if self.root is None:
            return None
        return self._item(self.root, arenas)

    def _item(self, node_id: int, arenas: dict[int, Arena]) -> Item:
        node = self.nodes[node_id]
        if node.segment is None:
            data = NodeData(0)
        else:
            data = NodeData.in_arena(arenas[node.segment.id], node.offset, node.size)
        item = Item(name=node.name, type=node.node_type, data=data)
        if node.main:
            item.set_main()
        for child in node.children:
            item.appendRow(self._item(child, arenas))
        return item


class ImportJob(QObject):
    """Imports one file. finished: the root item or None, the error ("" on success), messages for the console."""

    finished = Signal(object, str, list)
    progress = Signal(object, str)  # fraction (0..1 or None), text

    def __init__(self, importers: list["FileImporterExtension"], path: Path):
        super().__init__()
        self.path = path
        self._importers = list(importers)
        self._process: ExtensionProcess | None = None
        self._nodes = _ImportedNodes()
        self._result: str | None = None
        self._errors: list[str] = []
        self._messages: list[str] = []
        self._cancelled = False

    def start(self):
        if not self._importers:
            self._finish(None, "No file importers found")
            return
        self._next()

    def cancel(self):
        self._cancelled = True
        if self._process is not None:
            self._process.kill()

    def _next(self):
        if not self._importers:
            error = "; ".join(self._errors) if self._errors else "The file format is not recognized"
            self._finish(None, error)
            return
        extension = self._importers.pop(0)
        self._nodes, self._result, self._messages = _ImportedNodes(), None, []
        manifest = extension.manifest
        process = ExtensionProcess(
            manifest.metadata.id, extension.executable, "file_importer", extension.path, manifest.protocol
        )
        process.on_message = self._on_message
        process.finished.connect(self._on_finished)
        self._process = process
        try:
            process.start()
        except OSError as error:
            self._errors.append(f"{extension.manifest.metadata.name}: {error}")
            self._process = None
            self._next()
            return
        process.request({"type": "import", "path": str(self.path.absolute())}, self._on_reply)

    def _on_message(self, message: dict[str, Any]):
        process = self._process
        assert process is not None
        kind = message["type"]
        if kind == "node_add":
            process.reply(message, node=self._nodes.add(process, message))
        elif kind == "notify":
            self._messages.append(str(message["text"]))
        elif kind == "progress":
            self.progress.emit(message.get("fraction"), str(message.get("text", "")))
        else:
            process.refuse(message)

    def _on_reply(self, reply: dict[str, Any]):
        assert self._process is not None
        if reply["ok"]:
            self._result = reply.get("result")
            if unknown := self._nodes.set_main(reply.get("main")):
                logger.warning("[%s] main names unknown nodes: %s", self._process.extension_id, unknown)
        else:
            self._errors.append(f"{self._process.extension_id}: {reply.get('text') or reply.get('error')}")
        self._process.stop()  # the nodes are built once it has exited: until then it may write the buffers

    def _on_finished(self, reason: str, by_host: bool):
        process, self._process = self._process, None
        assert process is not None
        segments = process.take_staging()
        if self._cancelled:
            _close(segments)
            self._finish(None, "Import cancelled")
        elif self._result == "done" and by_host:
            root = self._nodes.build(segments)
            self._finish(root, "" if root is not None else f"{process.extension_id}: the import has no nodes")
        else:
            _close(segments)
            if self._result not in ("done", "not_mine") and not self._errors:
                self._errors.append(f"{process.extension_id}: {reason}")
            self._next()

    def _finish(self, root: Item | None, error: str):
        self.finished.emit(root, error, self._messages)


class ExportJob(QObject):
    """Exports the subtree of a node with one format. finished: the error, "" on success."""

    finished = Signal(str)
    progress = Signal(object, str)

    def __init__(self, extension: "FileExporterExtension", item: Item, format_id: str, settings: dict, path: Path):
        super().__init__()
        self._extension, self._item, self._format_id, self._settings = extension, item, format_id, settings
        self.path = path.absolute()
        self._temporary: Path | None = None
        self._process: ExtensionProcess | None = None
        self._error: str | None = None
        self._cancelled = False

    def start(self):
        try:
            fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
            os.close(fd)
            self._temporary = Path(name)
            if sys.platform != "win32":  # mkstemp makes the file private (0600); there it has the usual access
                os.chmod(name, _file_mode(self.path))
            extension, manifest = self._extension, self._extension.manifest
            process = ExtensionProcess(
                manifest.metadata.id, extension.executable, "file_exporter", extension.path, manifest.protocol
            )
            process.find_node = lambda node_id: tree.find(self._item, node_id)
            process.on_message = self._on_message
            process.finished.connect(self._on_finished)
            self._process = process
            process.start()
        except OSError as error:
            self._done(str(error))
            return
        message = {
            "type": "export",
            "format": self._format_id,
            "settings": self._settings,
            "tree": tree.node_json(self._item),
            "output": str(self._temporary),
        }
        process.request(message, self._on_reply)

    def cancel(self):
        self._cancelled = True
        if self._process is not None:
            self._process.kill()

    def _on_message(self, message: dict[str, Any]):
        assert self._process is not None
        if message["type"] == "progress":
            self.progress.emit(message.get("fraction"), str(message.get("text", "")))
        elif message["type"] == "notify":
            logger.info("[%s] %s", self._process.extension_id, message["text"])
        else:
            self._process.refuse(message)

    def _on_reply(self, reply: dict[str, Any]):
        assert self._process is not None
        ok = reply["ok"] and reply.get("result") == "done"
        self._error = "" if ok else str(reply.get("text") or reply.get("error") or "the export failed")
        self._process.stop()

    def _on_finished(self, reason: str, by_host: bool):
        self._process = None
        if self._cancelled:
            self._done("Export cancelled")
        elif self._error is None or self._error == "" and not by_host:
            self._done(f"the exporter stopped: {reason}")
        else:
            self._done(self._error)

    def _done(self, error: str):
        if self._temporary is not None:
            if not error:
                try:
                    os.replace(self._temporary, self.path)
                except OSError as replace_error:  # e.g. Windows: the target is open in another application
                    error = str(replace_error)
            if error:
                _remove(self._temporary)
        self.finished.emit(error)


def _file_mode(path: Path) -> int:
    """The permissions of an exported file: those of the file it replaces, or what a new file gets."""
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)  # the only way to read it; set back at once (the GUI thread creates the files)
        os.umask(umask)
        return 0o666 & ~umask


def _remove(path: Path):
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("The temporary file of an export stays: %s", error)


def _close(segments: list[Segment]):
    for segment in segments:
        segment.close()
