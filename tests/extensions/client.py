"""The extension side of the protocol (docs/extensions/README.md) for the host's tests: standard library only."""

import json
import struct
import sys
from typing import Any

if sys.platform == "win32":
    from windows import Link, Memory
else:
    from unix import Link, Memory


class Extension:
    def __init__(self):
        self.link = Link()
        self.buffer = bytearray()
        self.queue: list[dict[str, Any]] = []
        self.segments: dict[int, dict[str, Any]] = {}
        self.next_id = 1
        hello = self.receive()
        assert hello["type"] == "hello" and hello["protocol"] == 1, hello
        self.kind = hello["kind"]
        self.send({"type": "hello", "protocol": 1, "sdk": "python test client"})

    def send(self, message: dict[str, Any]):
        self.link.write(frame(message))

    def receive(self) -> dict[str, Any]:
        return self.queue.pop(0) if self.queue else self._read()

    def request(self, message: dict[str, Any]) -> dict[str, Any]:
        request_id, self.next_id = self.next_id, self.next_id + 1
        self.send({**message, "id": request_id})
        while True:
            message = self._read()
            if message["type"] == "reply" and message["re"] == request_id:
                return message
            self.queue.append(message)

    def reply(self, request: dict[str, Any], **data: Any):
        self.send({"type": "reply", "re": request["id"], "ok": True, **data})

    def reply_error(self, request: dict[str, Any], error: str, text: str):
        self.send({"type": "reply", "re": request["id"], "ok": False, "error": error, "text": text})

    def map(self, seg: int) -> memoryview:
        segment = self.segments[seg]
        if segment["map"] is None:
            segment["map"] = segment["memory"].map(segment["writable"])
        return segment["map"]

    def can_write(self, seg: int) -> bool:
        """Whether the process can get a writable mapping of a segment, whatever the host said about it."""
        return self.segments[seg]["memory"].can_write()

    def node_data(self, node: int) -> tuple[bytes, dict[str, Any]]:
        reply = self.request({"type": "node_data", "node": node})
        if not reply["ok"]:
            raise PermissionError(reply["text"])
        if reply["seg"] is None:
            return b"", reply
        return bytes(self.map(reply["seg"])[reply["offset"] : reply["offset"] + reply["size"]]), reply

    def staging(self, size: int) -> tuple[int, memoryview]:
        reply = self.request({"type": "staging", "size": size})
        assert reply["ok"], reply
        return reply["seg"], self.map(reply["seg"])

    def _read(self) -> dict[str, Any]:
        while True:
            if len(self.buffer) >= 4:
                (length,) = struct.unpack_from("<I", self.buffer)
                if len(self.buffer) >= 4 + length:
                    message = json.loads(bytes(self.buffer[4 : 4 + length]))
                    del self.buffer[: 4 + length]
                    if message["type"] == "segment":
                        memory = Memory(self.link.take(message), message["size"])
                        self.segments[message["seg"]] = {**message, "memory": memory, "map": None}
                    elif message["type"] == "drop_segment":
                        self.segments.pop(message["seg"])["memory"].close()
                    else:
                        return message
                    continue
            data = self.link.read()
            if not data:
                sys.exit(0)  # the host closed the channel
            self.buffer += data


def frame(message: dict[str, Any]) -> bytes:
    body = json.dumps(message).encode()
    return struct.pack("<I", len(body)) + body
