#!/usr/bin/env python3
"""Read Kitty's active text selection through its private Unix control socket."""

import json
import os
import socket
import struct
import sys


def main():
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        return 2
    pid = int(sys.argv[1])
    path = os.path.join(os.environ["XDG_RUNTIME_DIR"], "anykeys", f"kitty-{pid}.sock")
    request = {
        "cmd": "get-text",
        "version": [0, 26, 0],
        "no_response": False,
        "payload": {
            "match": "state:focused",
            "extent": "selection",
            "ansi": False,
            "add_cursor": False,
            "add_wrap_markers": False,
            "clear_selection": False,
            "self": False,
        },
    }
    packet = b"\x1bP@kitty-cmd" + json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\x1b\\"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(1.5)
        channel.connect(path)
        peer_pid, peer_uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if peer_pid != pid or peer_uid != os.getuid():
            return 3
        channel.sendall(packet)
        response = bytearray()
        while b"\x1b\\" not in response:
            chunk = channel.recv(65536)
            if not chunk:
                return 4
            response.extend(chunk)
            if len(response) > 16 * 1024 * 1024:
                return 5
    prefix = b"\x1bP@kitty-cmd"
    if not response.startswith(prefix) or not response.endswith(b"\x1b\\"):
        return 6
    try:
        result = json.loads(response[len(prefix):-2])
        if not result.get("ok"):
            return 7
        text = result.get("data")
        if not isinstance(text, str):
            return 8
        sys.stdout.write(text)
        return 0
    except (ValueError, TypeError, json.JSONDecodeError):
        return 9


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, TimeoutError, KeyError, struct.error):
        sys.exit(10)
