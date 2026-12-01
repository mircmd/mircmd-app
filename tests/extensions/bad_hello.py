"""A test extension that breaks the start of the protocol: MIRCMD_TEST_HELLO=protocol2 answers hello with another
version, MIRCMD_TEST_HELLO=late sends a log before its hello."""

import json
import os
import socket
import struct

sock = socket.socket(fileno=int(os.environ["MIRCMD_IPC_FD"]))


def send(message: dict):
    body = json.dumps(message).encode()
    sock.sendall(struct.pack("<I", len(body)) + body)


if os.environ.get("MIRCMD_TEST_HELLO") == "late":
    send({"type": "log", "level": "info", "text": "too early"})
send({"type": "hello", "protocol": 2 if os.environ.get("MIRCMD_TEST_HELLO") == "protocol2" else 1, "sdk": "test"})
while sock.recv(1 << 16):
    pass
