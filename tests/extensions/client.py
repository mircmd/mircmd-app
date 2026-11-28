"""The extension side of the protocol (docs/extensions/README.md) for the host's tests: standard library only."""

import array
import json
import mmap
import os
import socket
import struct
import sys
from typing import Any


class Extension:
    def __init__(self):
        self.sock = socket.socket(fileno=int(os.environ["MIRCMD_IPC_FD"]))
        self.buffer = bytearray()
        self.fds: list[int] = []
        self.queue: list[dict[str, Any]] = []
        self.segments: dict[int, dict[str, Any]] = {}
        self.next_id = 1
        hello = self.receive()
        assert hello["type"] == "hello" and hello["protocol"] == 1, hello
        self.kind = hello["kind"]
        self.send({"type": "hello", "protocol": 1, "sdk": "python test client"})

    def send(self, message: dict[str, Any]):
        body = json.dumps(message).encode()
        self.sock.sendall(struct.pack("<I", len(body)) + body)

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

    def map(self, seg: int) -> mmap.mmap:
        segment = self.segments[seg]
        if segment["map"] is None:
            prot = mmap.PROT_READ | (mmap.PROT_WRITE if segment["writable"] else 0)
            segment["map"] = mmap.mmap(segment["fd"], segment["size"], flags=mmap.MAP_SHARED, prot=prot)
        return segment["map"]

    def node_data(self, node: int) -> tuple[bytes, dict[str, Any]]:
        reply = self.request({"type": "node_data", "node": node})
        if not reply["ok"]:
            raise PermissionError(reply["text"])
        if reply["seg"] is None:
            return b"", reply
        return bytes(self.map(reply["seg"])[reply["offset"] : reply["offset"] + reply["size"]]), reply

    def staging(self, size: int) -> tuple[int, mmap.mmap]:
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
                        fd = self.fds.pop(0)
                        self.segments[message["seg"]] = {**message, "fd": fd, "map": None}
                    elif message["type"] == "drop_segment":
                        segment = self.segments.pop(message["seg"])
                        os.close(segment["fd"])
                    else:
                        return message
                    continue
            data, ancillary, _, _ = self.sock.recvmsg(1 << 16, socket.CMSG_SPACE(16 * 4))
            for _, _, payload in ancillary:
                fds = array.array("i")
                fds.frombytes(payload[: len(payload) - len(payload) % fds.itemsize])
                self.fds.extend(fds)
            if not data:
                sys.exit(0)  # the host closed the channel
            self.buffer += data
