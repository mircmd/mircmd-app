"""A test exporter: writes the names and the data of the subtree; the format "fail" fails, "hang" hangs."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Extension

ext = Extension()
request = ext.receive()
assert request["type"] == "export", request
if request["format"] == "fail":
    ext.reply_error(request, "failed", "cannot export")
elif request["format"] == "hang":
    time.sleep(3600)
else:
    lines = [f"settings {request['settings']}"]

    def visit(node):
        data, lease = ext.node_data(node["id"])
        lines.append(f"{node['name']} {node['type']} {data.decode()}")
        ext.send({"type": "release", "node": node["id"], "version": lease["version"]})
        for child in node["children"]:
            visit(child)

    visit(request["tree"])
    try:
        ext.node_data(10**9)
    except PermissionError:
        lines.append("outside denied")
    with open(request["output"], "w") as file:
        file.write("\n".join(lines) + "\n")
    ext.reply(request, result="done")
ext.receive()
