"""A test program. It paints its frames in a color from the first byte of its root's data and reacts to the actions
of its panel and menu by their ids: write, nocommit, replace, empty, crash, hang, dialog, save, show, readonly, patch.
"save" writes the image to MIRCMD_TEST_IMAGE."""

import json
import mmap
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Extension

BLOCKS = [
    {
        "title": "Test",
        "item": {
            "type": "vertical_layout",
            "id": "rows",
            "items": [{"item": {"type": "label", "id": "count", "text": "none"}}]
            + [
                {"item": {"type": "button", "id": name, "text": name, "on_click": "click"}}
                for name in ("write", "patch")
            ],
        },
    }
]
MENU = [{"type": "action", "id": "go", "text": "Go", "shortcut": "Mod+G"}]

ext = Extension()
windows: dict[int, dict] = {}


def notify(window, text):
    ext.send({"type": "notify", "window": window, "channel": "console", "text": text})


def staged(data: bytes) -> int:
    seg, buffer = ext.staging(max(len(data), 1))
    buffer[: len(data)] = data
    return seg


def act(window: int, name: str):
    root = windows[window]["tree"]["id"]
    if name == "write":
        reply = ext.request(
            {
                "type": "node_write",
                "window": window,
                "node": root,
                "offset": 0,
                "seg": staged(b"\x07"),
                "src": 0,
                "len": 1,
            }
        )
        if reply["ok"]:
            ext.send({"type": "node_commit", "window": window, "node": root, "details": {"action": "seven"}})
        notify(window, f"written {reply['ok']} {reply.get('version')}")
    elif name == "nocommit":
        ext.request(
            {
                "type": "node_write",
                "window": window,
                "node": root,
                "offset": 0,
                "seg": staged(b"\x09"),
                "src": 0,
                "len": 1,
            }
        )
        ext.send({"type": "log", "level": "info", "text": "a log does not end the writes"})
        notify(window, "after the write")
    elif name == "replace":
        data = b"replaced"
        reply = ext.request(
            {
                "type": "node_replace",
                "window": window,
                "node": root,
                "seg": staged(data),
                "src": 0,
                "len": len(data),
                "details": {"action": "replace"},
            }
        )
        notify(window, f"replaced {reply['ok']}")
    elif name == "empty":
        reply = ext.request(
            {"type": "node_replace", "window": window, "node": root, "seg": None, "src": 0, "len": 0, "details": None}
        )
        notify(window, f"emptied {reply['ok']} {reply.get('error')}")
    elif name == "crash":
        os.abort()
    elif name == "hang":
        time.sleep(3600)
    elif name == "dialog":
        ext.send(
            {
                "type": "dialog",
                "window": window,
                "description": {
                    "id": "ask",
                    "title": "Ask",
                    "buttons": ["ok"],
                    "item": {"type": "label", "id": "hello", "text": "Hello"},
                },
            }
        )
    elif name == "save":
        reply = ext.request(
            {
                "type": "save_image",
                "window": window,
                "path": os.environ["MIRCMD_TEST_IMAGE"],
                "width": 1,
                "height": 1,
                "seg": staged(b"\xff\x00\x00\xff"),
                "src": 0,
            }
        )
        notify(window, f"saved {reply.get('saved')} {reply.get('error')}")
    elif name == "show":
        child = windows[window]["tree"]["children"][0]["id"]
        ext.send({"type": "show_node", "window": window, "node": child})
    elif name == "readonly":
        reply = ext.request({"type": "node_data", "node": root})
        fd = ext.segments[reply["seg"]]["fd"]
        try:
            mmap.mmap(
                fd, ext.segments[reply["seg"]]["size"], flags=mmap.MAP_SHARED, prot=mmap.PROT_READ | mmap.PROT_WRITE
            )
            notify(window, "readonly broken")
        except PermissionError:
            notify(window, "readonly ok")
    elif name == "patch":
        ext.send(
            {
                "type": "panel_patch",
                "window": window,
                "ops": [{"op": "set", "id": "count", "props": {"text": "clicked"}}],
            }
        )
    elif name == "outside":
        reply = ext.request(
            {
                "type": "node_write",
                "window": window,
                "node": 10**9,
                "offset": 0,
                "seg": staged(b"x"),
                "src": 0,
                "len": 1,
            }
        )
        notify(window, f"outside {reply.get('error')}")


while True:
    message = ext.receive()
    kind = message["type"]
    if kind == "open_window":
        if message["tree"]["name"] == "fail-open":
            ext.reply_error(message, "failed", "cannot show it")
            continue
        windows[message["window"]] = message
        ext.reply(message)
    elif kind == "close_window":
        windows.pop(message["window"], None)
        ext.reply(message)
    elif kind == "render":
        window = windows[message["window"]]
        data, lease = ext.node_data(window["tree"]["id"])
        ext.send({"type": "release", "node": window["tree"]["id"], "version": lease["version"]})
        red = data[0] if data else 0
        frame = ext.map(window["frame"]["seg"])
        count = message["width"] * message["height"]
        frame[message["offset"] : message["offset"] + 4 * count] = struct.pack("<I", 0xFF000000 | red << 16) * count
        ext.reply(message, again_ms=0)
    elif kind == "panel":
        ext.reply(message, blocks=BLOCKS)
    elif kind == "context_menu":
        ext.reply(message, items=MENU)
    elif kind == "action":
        act(message["window"], message["action"].split(":")[0])
    elif kind == "tree_changed":
        notify(message["window"], "tree " + json.dumps(message["ops"]))
    elif kind == "wheel":
        notify(message["window"], f"wheel {message['px']} {message['py']}")
    elif kind == "key" and message["kind"] == "press":
        notify(message["window"], f"key {message['key']} {message['code']} {message['modifiers']}")
    elif "id" in message:
        ext.reply(message)
