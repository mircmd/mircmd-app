"""A test importer. The first line of the file says what to do: NODES <n>, NOTMINE, ERROR, CRASH, HANG, BADNODE, BIG,
RELEASE (releases the buffer of its node, which only programs may do), ENV (tells which variables it got),
UNKNOWN (sends requests the host does not take)."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Extension

ext = Extension()
request = ext.receive()
assert request["type"] == "import", request
with open(request["path"]) as file:
    command = file.readline().split()

if command[0] == "NOTMINE":
    ext.reply(request, result="not_mine")
elif command[0] == "ERROR":
    ext.reply_error(request, "failed", "broken file")
elif command[0] == "CRASH":
    os.abort()
elif command[0] == "HANG":
    time.sleep(3600)
elif command[0] == "BADNODE":
    seg, _ = ext.staging(1 << 16)
    reply = ext.request(
        {"type": "node_add", "parent": None, "name": "r", "node_type": "test:root", "seg": seg, "offset": 3, "size": 4}
    )
    ext.reply_error(request, "failed", f"{reply['error']}: {reply['text']}")
elif command[0] == "ENV":
    names = ["MIRCMD_IPC_FD", "MIRCMD_IPC_IN", "MIRCMD_IPC_OUT", "MIRCMD_TEST_KEPT"]
    names += ["LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "PYTHONPATH"]
    ext.send({"type": "notify", "channel": "console", "text": " ".join(n for n in names if n in os.environ)})
    ext.reply(request, result="not_mine")
elif command[0] == "UNKNOWN":
    unknown = ext.request({"type": "teleport"})
    denied = ext.request({"type": "node_write", "window": 1, "node": 1, "offset": 0, "seg": 1, "src": 0, "len": 1})
    ext.send({"type": "notify", "channel": "console", "text": f"{unknown['error']} {denied['error']}"})
    ext.reply(request, result="not_mine")
elif command[0] == "RELEASE":
    seg, buffer = ext.staging(1 << 16)
    buffer[:4] = b"kept"
    message = {"type": "node_add", "parent": None, "name": "root", "node_type": "test:root"}
    ext.request({**message, "seg": seg, "offset": 0, "size": 4})
    ext.send({"type": "release_staging", "seg": seg})
    ext.reply(request, result="done")
elif command[0] == "BIG":
    size = 20 << 20
    seg, buffer = ext.staging(size)
    buffer[size - 4 : size] = b"tail"
    ext.request(
        {
            "type": "node_add",
            "parent": None,
            "name": "big",
            "node_type": "test:big",
            "seg": seg,
            "offset": 0,
            "size": size,
        }
    )
    ext.reply(request, result="done")
else:
    count = int(command[1])
    seg, buffer = ext.staging(64 << 20)  # one chunk for all nodes, as the SDK packs them
    offset = 0

    def add(parent, name, node_type, data):
        global offset
        buffer[offset : offset + len(data)] = data
        message = {"type": "node_add", "parent": parent, "name": name, "node_type": node_type}
        reply = ext.request(
            {**message, "seg": seg if data else None, "offset": offset if data else 0, "size": len(data)}
        )
        assert reply["ok"], reply
        offset += (len(data) + 15) // 16 * 16
        return reply["node"]

    ext.send({"type": "notify", "channel": "console", "text": "Format: test"})
    ext.send({"type": "progress", "fraction": 0.5, "text": "half"})
    root = add(None, "root", "test:root", b"root")
    for i in range(count):
        add(root, f"leaf {i}", "test:leaf", f"leaf{i}".encode())
    add(root, "empty", "test:leaf", b"")
    ext.reply(request, result="done")
ext.receive()  # waits for the end of the channel
