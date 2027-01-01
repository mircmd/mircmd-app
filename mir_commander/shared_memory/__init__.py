"""Shared memory of the host and the extension processes: segments.

A segment is an anonymous shared memory object with the host's writable mapping of it, so nothing is left
behind if the process dies. Extension processes get the same physical pages, for arenas read-only: a write
through their mapping is a crash of the extension, not a change of the data.

Segment has the same interface on every system: id, size, address, view(), forbid_writing(), close(), closed.
How a segment is given to a process differs: a file descriptor (unix.py) or a handle duplicated into the
process (windows.py); the code that does it is in extensions/process/system.
"""

import sys

if sys.platform == "win32":
    from mir_commander.shared_memory.windows import Segment, raise_descriptor_limit
else:
    from mir_commander.shared_memory.unix import Segment, raise_descriptor_limit

__all__ = ["Segment", "raise_descriptor_limit"]
