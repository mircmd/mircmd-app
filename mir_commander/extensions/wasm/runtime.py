"""Runtime of WASM extensions, protocol v1: core WebAssembly modules inside the host process (wasmtime).

Isolation without processes: every extension instance has its own Store and linear memory and sees
nothing but that memory and the functions the host imports into module "mircmd".

Data is not copied into extensions: the shared memory of a node (node_data.NodeData) is mapped
READ-ONLY over a region of the module's linear memory (mmap MAP_FIXED). A write into it traps the
module; a module changes data only by asking the host (node_write / node_replace), and only with
the "project.write" capability. Where the data has no file descriptor (Windows), the region gets a
copy instead and is refreshed after changes.

Linear memory layout, decided by the host:

    0 .. REGION_BASE     the module's own static data, stack and the start of its heap
    REGION_BASE ...      host regions, each 1 MiB aligned, in the order the host asks for them,
                         e.g. "frame" (two RGB32 frames) and "node" (a node's data); the module's
                         heap continues above them (memory.grow).

Crashes are traps (exceptions); a call that runs past its deadline is interrupted by the epoch
watchdog. Host functions must not reference the Instance: the Store would keep it alive through
wasmtime, a cycle Python's garbage collector cannot see.
"""

import ctypes
import logging
import mmap
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import wasmtime as wt

from mir_commander.node_data import NodeData

logger = logging.getLogger(__name__)

PAGE = 65536
MIB = 1 << 20
REGION_BASE = 16 * MIB
MEMORY_LIMIT = 3 << 30
EPOCH_MS = 10
NAMESPACE = "mircmd"

FB_MAX_W, FB_MAX_H = 3840, 2400
FB_HALF = FB_MAX_W * FB_MAX_H * 4

# Results of host functions
OK, DENIED, INVALID, FAILED = 0, -1, -2, -3  # node_replace returns a pointer (> 0) on success

LOG_LEVELS = {0: logging.DEBUG, 1: logging.INFO, 2: logging.WARNING, 3: logging.ERROR}

_PROT_READ, _PROT_WRITE, _MAP_SHARED, _MAP_PRIVATE, _MAP_FIXED = 1, 2, 1, 2, 0x10
_MAP_ANONYMOUS = getattr(mmap, "MAP_ANONYMOUS", 0x1000 if sys.platform == "darwin" else 0x20)
_libc = None if sys.platform == "win32" else ctypes.CDLL(None, use_errno=True)
if _libc is not None:
    _libc.mmap.restype = ctypes.c_void_p
    _libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]


class ExtensionError(Exception):
    pass


class Trapped(ExtensionError):
    """The module crashed (a trap) or was interrupted by the watchdog."""

    def __init__(self, reason: str, interrupted: bool):
        super().__init__(reason)
        self.interrupted = interrupted


class RegionTooSmall(ExtensionError):
    pass


def align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def _engine() -> wt.Engine:
    config = wt.Config()
    config.epoch_interruption = True
    try:
        config.cache = True  # compiled code is cached on disk: a large module starts at once next time
    except wt.WasmtimeError:
        pass
    engine = wt.Engine(config)

    def tick():
        while True:
            time.sleep(EPOCH_MS / 1000)
            engine.increment_epoch()

    threading.Thread(target=tick, name="wasm-epoch", daemon=True).start()
    return engine


_engine_instance: wt.Engine | None = None
_modules: dict[tuple[str, float], wt.Module] = {}
_lock = threading.Lock()


def engine() -> wt.Engine:
    global _engine_instance
    with _lock:
        if _engine_instance is None:
            _engine_instance = _engine()
        return _engine_instance


def compile_module(path: Path) -> wt.Module:
    """Compiled once per file version, shared by all instances (wasmtime modules are thread-safe)."""
    key = (str(path), path.stat().st_mtime)
    if (module := _modules.get(key)) is None:
        try:
            module = wt.Module.from_file(engine(), str(path))
        except wt.WasmtimeError as error:
            raise ExtensionError(f"Invalid WASM module {path.name}: {trap_reason(error)}") from error
        _modules[key] = module
    return module


def trap_reason(error: Exception) -> str:
    """The cause line of a wasmtime error ("wasm trap: out of bounds memory access"), not the backtrace."""
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    for line in lines:
        if "wasm trap" in line:
            return line.split(": ", 1)[1] if line.split(":", 1)[0].isdigit() else line
    return lines[-1] if lines else type(error).__name__


def _is_interrupt(error: Exception) -> bool:
    code = getattr(error, "trap_code", None)
    return code == getattr(wt.TrapCode, "INTERRUPT", object()) or "interrupt" in str(error).lower()


def _map_fixed(address: int, length: int, prot: int, flags: int, fd: int, offset: int = 0) -> None:
    assert _libc is not None
    mapped = _libc.mmap(address, length, prot, flags | _MAP_FIXED, fd, offset)
    if mapped != address:
        raise ExtensionError(f"Cannot map memory into the extension (errno {ctypes.get_errno()})")


class HostContext:
    """State of the import functions of one instance: the memory base, the result of the current call
    and the operations the host allows this instance (handlers). It never references the Instance."""

    def __init__(self, name: str, handlers: dict[str, Callable[..., int]]):
        self.name = name
        self.base = 0
        self.result: bytes | None = None
        self.handlers = handlers

    def bytes(self, caller: wt.Caller, ptr: int, length: int) -> bytes:
        if ptr < 0 or length < 0 or ptr + length > _memory(caller).data_len(caller):
            raise ExtensionError("a pointer is outside the module's memory")
        return ctypes.string_at(self.base + ptr, length)

    def view(self, caller: wt.Caller, ptr: int, length: int) -> ctypes.Array:
        """The bytes inside the module's memory, without a copy; valid during the call only."""
        if ptr < 0 or length < 0 or ptr + length > _memory(caller).data_len(caller):
            raise ExtensionError("a pointer is outside the module's memory")
        return (ctypes.c_char * length).from_address(self.base + ptr)

    def text(self, caller: wt.Caller, ptr: int, length: int) -> str:
        return self.bytes(caller, ptr, length).decode("utf-8", errors="replace")


def _memory(caller: wt.Caller) -> wt.Memory:
    memory = caller.get("memory")
    if not isinstance(memory, wt.Memory):
        raise ExtensionError("the module does not export its memory")
    return memory


def _define_imports(linker: wt.Linker, ctx: HostContext):
    i32, i64, f64 = wt.ValType.i32(), wt.ValType.i64(), wt.ValType.f64()

    def guarded(name: str, func: Callable[..., int]) -> Callable[..., int]:
        def call(caller: wt.Caller, *args: Any) -> int:
            try:
                return func(caller, *args)
            except ExtensionError as error:
                logger.warning("[%s] %s: %s", ctx.name, name, error)
                return INVALID

        return call

    def handler(name: str) -> Callable[..., int] | None:
        return ctx.handlers.get(name)

    def log(caller, level, ptr, length):
        logger.log(LOG_LEVELS.get(level, logging.INFO), "[%s] %s", ctx.name, ctx.text(caller, ptr, length))
        return OK

    def set_result(caller, ptr, length):
        ctx.result = ctx.bytes(caller, ptr, length)
        return OK

    def node_add(caller, parent, name_ptr, name_len, type_ptr, type_len, data_ptr, data_len):
        if (h := handler("node_add")) is None:
            return DENIED
        return h(
            parent,
            ctx.text(caller, name_ptr, name_len),
            ctx.text(caller, type_ptr, type_len),
            ctx.view(caller, data_ptr, data_len),
        )

    def output_write(caller, ptr, length):
        if (h := handler("output_write")) is None:
            return DENIED
        return h(ctx.view(caller, ptr, length))

    def node_write(caller, offset, ptr, length):
        if (h := handler("node_write")) is None:
            return DENIED
        return h(offset, ctx.view(caller, ptr, length))

    def node_replace(caller, ptr, length, details_ptr, details_len):
        if (h := handler("node_replace")) is None:
            return DENIED
        details = ctx.text(caller, details_ptr, details_len) if details_len else None
        return h(ctx.view(caller, ptr, length), details)

    def node_commit(caller, details_ptr, details_len):
        if (h := handler("node_commit")) is None:
            return DENIED
        return h(ctx.text(caller, details_ptr, details_len) if details_len else None)

    def notify(caller, channel, ptr, length):
        if (h := handler("notify")) is None:
            return DENIED
        return h(channel, ctx.text(caller, ptr, length))

    def control_panel_patch(caller, ptr, length):
        if (h := handler("control_panel_patch")) is None:
            return DENIED
        return h(ctx.text(caller, ptr, length))

    def ui(name: str) -> Callable[..., int]:
        def call(caller, ptr, length):
            if (h := handler(name)) is None:
                return DENIED
            return h(ctx.text(caller, ptr, length))

        return call

    def save_image(caller, path_ptr, path_len, width, height, ptr, length):
        if (h := handler("save_image")) is None:
            return DENIED
        return h(ctx.text(caller, path_ptr, path_len), width, height, ctx.bytes(caller, ptr, length))

    funcs: list[tuple[str, list[wt.ValType], Callable[..., int]]] = [
        ("log", [i32, i32, i32], log),
        ("set_result", [i32, i32], set_result),
        ("node_add", [i32, i32, i32, i32, i32, i32, i32], node_add),
        ("output_write", [i32, i32], output_write),
        ("node_write", [i64, i32, i32], node_write),
        ("node_replace", [i32, i32, i32, i32], node_replace),
        ("node_commit", [i32, i32], node_commit),
        ("notify", [i32, i32, i32], notify),
        ("control_panel_patch", [i32, i32], control_panel_patch),
        ("dialog", [i32, i32], ui("dialog")),
        ("dialog_patch", [i32, i32], ui("dialog_patch")),
        ("message_box", [i32, i32], ui("message_box")),
        ("save_image", [i32, i32, i32, i32, i32, i32], save_image),
    ]
    for name, params, func in funcs:
        # node_replace returns the new pointer of the node's data (or an error): an i64
        result = i64 if name == "node_replace" else i32
        linker.define_func(NAMESPACE, name, wt.FuncType(params, [result]), guarded(name, func), access_caller=True)
    linker.define_func(NAMESPACE, "time", wt.FuncType([], [f64]), time.monotonic)


class MappedFile:
    """A file to show in a region like node data: its pages are mapped read-only, not read."""

    def __init__(self, path: Path):
        self._file = open(path, "rb")  # noqa: SIM115 - open until close(): the descriptor is mapped
        self.fd: int | None = self._file.fileno()
        self.offset = 0  # of the data in the descriptor's file
        self.size = path.stat().st_size

    def copy_to(self, address: int):
        self._file.seek(0)
        ctypes.memmove(address, self._file.read(), self.size)

    def close(self):
        self._file.close()


@dataclass
class Region:
    offset: int
    reserve: int
    size: int = 0  # bytes of the data shown
    pointer: int = 0  # where the data starts for the module: offset + its place in its first page
    extent: int = 0  # bytes from offset that show shared memory pages; 0: a copy (or nothing)
    data: "NodeData | MappedFile | None" = None


class Instance:
    """One instance of a module. Call it from one thread at a time: a Store is not thread-safe."""

    def __init__(
        self,
        module: wt.Module,
        name: str,
        handlers: dict[str, Callable[..., int]],
        regions: dict[str, int],
        timeout_ms: int = 3000,
    ):
        self.name = name
        self.timeout_ms = timeout_ms
        self._ctx = HostContext(name, handlers)
        self.store = wt.Store(engine())
        self.store.set_limits(memory_size=MEMORY_LIMIT)
        self.store.set_epoch_deadline(self._ticks(timeout_ms))  # a new store's deadline is 0: instantiation would trap
        linker = wt.Linker(engine())
        _define_imports(linker, self._ctx)
        try:
            instance = linker.instantiate(self.store, module)
        except wt.Trap as error:
            raise Trapped(trap_reason(error), _is_interrupt(error)) from error
        except wt.WasmtimeError as error:
            raise ExtensionError(f"Cannot instantiate {name}: {trap_reason(error)}") from error
        exports = instance.exports(self.store)
        memory = exports.get("memory")
        if not isinstance(memory, wt.Memory):
            raise ExtensionError(f"{name} does not export its memory")
        self.memory = memory
        self._exports = exports

        have = memory.size(self.store) * PAGE
        if have > REGION_BASE:
            raise ExtensionError(
                f"{name}: the module's own memory ({have >> 20} MiB) overlaps the host regions "
                f"at {REGION_BASE >> 20} MiB"
            )
        self.regions: dict[str, Region] = {}
        offset = REGION_BASE
        for region_name, reserve in regions.items():
            reserve = align(max(reserve, PAGE), MIB)
            self.regions[region_name] = Region(offset, reserve)
            offset += reserve
        if offset > have:
            memory.grow(self.store, (offset - have + PAGE - 1) // PAGE)
        self.linear_bytes = memory.size(self.store) * PAGE
        self.base = self._ctx.base = ctypes.cast(memory.data_ptr(self.store), ctypes.c_void_p).value or 0

    @staticmethod
    def _ticks(ms: int) -> int:
        return max(1, ms // EPOCH_MS)

    # --- calls -------------------------------------------------------------------------------------------
    def has(self, name: str) -> bool:
        return isinstance(self._exports.get(name), wt.Func)

    def call(self, name: str, *args: Any, timeout_ms: int | None = None) -> Any:
        func = self._exports.get(name)
        if not isinstance(func, wt.Func):
            raise ExtensionError(f"{self.name} does not export {name}")
        self.store.set_epoch_deadline(self._ticks(timeout_ms or self.timeout_ms))
        self._ctx.result = None
        try:
            return func(self.store, *args)
        except wt.Trap as error:
            raise Trapped(trap_reason(error), _is_interrupt(error)) from error
        except wt.WasmtimeError as error:
            raise Trapped(trap_reason(error), False) from error

    def result(self) -> bytes | None:
        """What the module passed to set_result during the last call."""
        return self._ctx.result

    def put(self, data: bytes) -> tuple[int, int]:
        """Copies small arguments (names, JSON) into the module's memory through its allocator."""
        if not data:
            return 0, 0
        ptr = self.call("mircmd_alloc", len(data))
        if not ptr:
            raise ExtensionError(f"{self.name}: cannot allocate {len(data)} bytes")
        ctypes.memmove(self.base + ptr, data, len(data))
        return ptr, len(data)

    def free(self, ptr: int, length: int):
        if ptr:
            self.call("mircmd_free", ptr, length)

    # --- regions -----------------------------------------------------------------------------------------
    def map(self, region_name: str, data: "NodeData | MappedFile") -> tuple[int, int]:
        """Shows `data` in the region, read-only and without a copy when possible.
        Returns (pointer, size) for the module. Raises RegionTooSmall if the data does not fit.

        The data's pages are mapped from its descriptor: the whole pages around it, so a node that
        shares pages with others in its arena starts inside the first page (the pointer says where)."""
        region = self.regions[region_name]
        page = mmap.PAGESIZE
        address = self.base + region.offset
        start = skip = extent = 0
        if _libc is not None and data.fd is not None and data.size:
            start = data.offset - data.offset % page
            skip = data.offset - start
            extent = align(skip + data.size, page)
        if max(extent, data.size) > region.reserve:
            raise RegionTooSmall(f"{data.size} bytes do not fit the region of {region.reserve} bytes")
        if extent and data.fd is not None:
            _map_fixed(address, extent, _PROT_READ, _MAP_SHARED, data.fd, start)
        if region.extent > extent:  # pages of the previous, larger data become ordinary memory again
            tail = region.extent - extent
            _map_fixed(address + extent, tail, _PROT_READ | _PROT_WRITE, _MAP_PRIVATE | _MAP_ANONYMOUS, -1)
        if not extent:  # no descriptor (Windows, empty data): a copy
            data.copy_to(address)
            if not region.extent and region.size > data.size:
                ctypes.memset(address + data.size, 0, region.size - data.size)
        region.size, region.pointer, region.extent, region.data = data.size, region.offset + skip, extent, data
        return region.pointer, data.size

    def refresh(self, region_name: str):
        """After an in-place change of the data: needed only where the region holds a copy."""
        region = self.regions[region_name]
        if region.data is not None and not region.extent and region.size:
            region.data.copy_to(self.base + region.pointer)

    def frame(self, buf: int, w: int, h: int) -> ctypes.Array:
        """A frame inside the "frame" region, as a ctypes array (no copy)."""
        return (ctypes.c_char * (w * h * 4)).from_address(self.base + self.regions["frame"].offset + buf * FB_HALF)
