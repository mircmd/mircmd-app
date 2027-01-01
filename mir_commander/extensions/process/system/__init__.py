"""What depends on the operating system in extension processes: the start of a process with its channel, how it
gets segments, and how it ended.

Every module has the same functions: start(), was_killed(), exit_text(); and the same class ChannelEnd, the
host's end of the channel, which Channel reads and writes in its threads.
"""

import sys

if sys.platform == "win32":
    from mir_commander.extensions.process.system.windows import ChannelEnd, exit_text, start, was_killed
else:
    from mir_commander.extensions.process.system.unix import ChannelEnd, exit_text, start, was_killed

__all__ = ["ChannelEnd", "exit_text", "start", "was_killed"]
