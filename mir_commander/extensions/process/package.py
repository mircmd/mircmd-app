"""The files of an extension package: which executable runs on this platform, and whether the package is sound."""

import ctypes
import ctypes.util
import os
import platform
import sys
from pathlib import Path

_OS = {"darwin": "macos", "linux": "linux", "win32": "windows"}
_ARCH = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}
QUARANTINE = "com.apple.quarantine"


def platform_key() -> str:
    """The key of the executable in the manifest: "macos-arm64", "linux-x86_64", ..."""
    system = _OS.get(sys.platform, sys.platform)
    machine = platform.machine().lower()
    return f"{system}-{_ARCH.get(machine, machine)}"


def check_package(root: Path) -> list[str]:
    """Problems of the package's files: links that lead outside the package."""
    root = root.resolve()
    errors = []
    for path in root.rglob("*"):
        if (path.is_symlink() or path.is_junction()) and not path.resolve().is_relative_to(root):
            errors.append(f"{path.relative_to(root)} links outside the package")
    return errors


def resolve_file(root: Path, path: str, what: str) -> Path:
    """The file of the package the manifest names; ValueError if it is outside the package or missing."""
    root = root.resolve()
    file = (root / path).resolve()
    if not file.is_relative_to(root):
        raise ValueError(f"the {what} {path} is outside the package")
    if not file.is_file():
        raise ValueError(f"the {what} {path} is missing")
    return file


def resolve_executable(root: Path, executables: dict[str, str]) -> Path:
    """The executable for this platform; ValueError says why there is none or why it cannot run."""
    key = platform_key()
    if key not in executables:
        available = ", ".join(sorted(executables)) or "none"
        raise ValueError(f"no executable for {key} (the package has: {available})")
    path = resolve_file(root, executables[key], "executable")
    if sys.platform == "win32":
        # A script would run in the process of its interpreter, which is not the one that gets the segments.
        if path.suffix.lower() != ".exe":
            raise ValueError(f"the executable {executables[key]} is not executable: it must be an .exe file")
    elif not os.access(path, os.X_OK):
        raise ValueError(f"the executable {executables[key]} is not executable (chmod +x)")
    if _quarantined(path):
        raise ValueError(
            f"the executable {executables[key]} is quarantined by macOS: a downloaded extension must be signed "
            f"and notarized, or the attribute {QUARANTINE} removed by the user"
        )
    return path


def _quarantined(path: Path) -> bool:
    if sys.platform != "darwin":
        return False
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    # ssize_t getxattr(const char *path, const char *name, void *value, size_t size, u_int32_t position, int options)
    libc.getxattr.restype = ctypes.c_ssize_t
    libc.getxattr.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.c_int,
    ]
    return libc.getxattr(os.fsencode(path), QUARANTINE.encode(), None, 0, 0, 0) >= 0
