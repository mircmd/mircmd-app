"""A test extension that breaks the start of the protocol: MIRCMD_TEST_HELLO=protocol2 answers hello with another
version, MIRCMD_TEST_HELLO=late sends a log before its hello."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from client import Link, frame

link = Link()

if os.environ.get("MIRCMD_TEST_HELLO") == "late":
    link.write(frame({"type": "log", "level": "info", "text": "too early"}))
protocol = 2 if os.environ.get("MIRCMD_TEST_HELLO") == "protocol2" else 1
link.write(frame({"type": "hello", "protocol": protocol, "sdk": "test"}))
while link.read():
    pass
