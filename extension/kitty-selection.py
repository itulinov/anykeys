#!/usr/bin/env python3
"""Read the focused selection via Kitty or AT-SPI."""

import json
import os
import socket
import struct
import subprocess
import sys


def focused_selection(pid):
    """Only query the focused text control in the active application window."""
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    def children(node):
        for index in range(node.get_child_count()):
            child = node.get_child_at_index(index)
            if child is not None:
                yield child

    state = Atspi.StateType
    for app in children(Atspi.get_desktop(0)):
        if app.get_process_id() != pid:
            continue
        for window in children(app):
            if not window.get_state_set().contains(state.ACTIVE):
                continue
            stack = [window]
            while stack:
                node = stack.pop()
                if node.get_state_set().contains(state.FOCUSED) and node.is_text():
                    if node.get_role() == Atspi.Role.PASSWORD_TEXT or not Atspi.Text.get_n_selections(node):
                        return ""
                    region = Atspi.Text.get_selection(node, 0)
                    if region and region.end_offset > region.start_offset >= 0:
                        return Atspi.Text.get_text(node, region.start_offset, region.end_offset)
                    return ""
                stack.extend(children(node))
    return ""


def window_focused(address, pid):
    def query(name):
        return json.loads(subprocess.check_output(["hyprctl", "-j", name]))

    window = query("activewindow")
    return (window.get("address") == address and window.get("pid") == pid
            and query("locked").get("locked") is False)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--atspi":
        address, pid = sys.argv[2], int(sys.argv[3])
        if not window_focused(address, pid):
            return 0
        # Even a fresh clipboard offer from the focused terminal can be an
        # OSC 52 write. Only the focused control can attest to its selection.
        try:
            text = focused_selection(pid)
        except (ImportError, ValueError, AttributeError):
            return 0
        if text and window_focused(address, pid):
            sys.stdout.write(text)
        return 0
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
