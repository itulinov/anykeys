"""Exercise the daemon against isolated Hyprland and Wayland sockets."""
import json
import os
from pathlib import Path
import select
import socket
import struct
import sys
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = os.getenv("ANYKEYS_TEST_ROOT")
BINARY = (Path(PACKAGE_ROOT) / "usr/bin/anykeys-hyprland" if PACKAGE_ROOT else
          Path(os.getenv("CARGO_TARGET_DIR", ROOT / "target")) / "debug/anykeys-hyprland")
DEFAULT = (Path(PACKAGE_ROOT) / "usr/share/anykeys/default.json" if PACKAGE_ROOT else
           ROOT / "extension/default.json")


def word(value):
    return struct.pack("=I", value)


def string(value):
    data = value.encode() + b"\0"
    return word(len(data)) + data + bytes(-len(data) % 4)


def event(obj, body):
    return word(obj) + word((8 + len(body)) << 16) + body


def read_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError("socket closed")
        data.extend(chunk)
    return bytes(data)


def sync(conn):
    # Collect requests through wl_display.sync and return its callback ID.
    requests = []
    while True:
        obj, header = struct.unpack("=II", read_exact(conn, 8))
        body = read_exact(conn, (header >> 16) - 8)
        opcode = header & 0xffff
        if (obj, opcode) == (1, 0):
            return requests, int.from_bytes(body, sys.byteorder)
        requests.append((obj, opcode, body))


class Daemon(unittest.TestCase):
    def listen(self, path):
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen()
        listener.settimeout(6)
        return listener

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        instance = root / "hypr/test"
        instance.mkdir(parents=True)
        events = self.listen(instance / ".socket2.sock")
        self.dispatch = self.listen(instance / ".socket.sock")
        self.display = self.listen(root / "wayland-test")
        ctl = root / "hyprctl"
        ctl.write_text("""#!/bin/sh
case "$*" in
  '-j plugin list') echo '[{"name":"anykeys"}]' ;;
  '-j activewindow'|'-j locked') exec /bin/cat "$HOME/$2" ;;
  *) exit 1 ;;
esac
""")
        ctl.chmod(0o700)
        self.focus("editor", True)
        self.proc = subprocess.Popen(
            [BINARY], stdout=subprocess.PIPE,
            env=dict(PATH=str(root), HOME=str(root), XDG_RUNTIME_DIR=str(root),
                     HYPRLAND_INSTANCE_SIGNATURE="test", WAYLAND_DISPLAY="wayland-test"))
        self.addCleanup(self.stop)
        self.events, _ = events.accept()
        self.events.settimeout(5)
        self.addCleanup(self.events.close)
        self.channel = root / f"anykeys-{os.getpid()}.sock"
        deadline = time.monotonic() + 5
        while not self.channel.exists():
            self.assertIsNone(self.proc.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.proc.stdout.close()

    def focus(self, app, locked):
        (self.root / "activewindow").write_text(json.dumps(
            {"address": "0xabc", "class": app, "initialClass": app}))
        (self.root / "locked").write_text(json.dumps({"locked": locked}))

    def trigger(self, text):
        config = json.loads(DEFAULT.read_text())
        config["revision"] = str(uuid.uuid4())
        config["rules"][0]["text"] = text
        ticket = "anykeys:paste:" + str(uuid.uuid4())
        with tempfile.TemporaryFile() as snapshot, socket.socket(
                socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
            snapshot.write(json.dumps(config).encode())
            snapshot.flush()
            sender.connect(str(self.channel))
            packet = ticket.encode() + struct.pack("=QQ", 0, snapshot.tell())
            socket.send_fds(sender, [packet], [snapshot.fileno()])
        self.events.sendall(f'anykeys>>"{ticket}"\n'.encode())

    def matched(self):
        self.assertTrue(select.select([self.proc.stdout], [], [], 5)[0])
        self.assertEqual(self.proc.stdout.readline(), b'"example"\n')

    def paste(self, app, mods, text):
        self.focus(app, False)
        self.trigger(text)
        conn, _ = self.display.accept()
        with conn:
            conn.settimeout(4)
            requests, callback = sync(conn)
            self.assertEqual(requests, [(1, 1, word(2))])
            for index, name in enumerate(["wl_seat", "zwlr_data_control_manager_v1"], 1):
                conn.sendall(event(2, word(index) + string(name) + word(1)))
            conn.sendall(event(callback, word(0)))
            requests, callback = sync(conn)
            # data_control_source.offer and data_control_device.set_selection
            self.assertIn((7, 0, string("text/plain")), requests)
            self.assertIn((6, 0, word(7)), requests)
            conn.sendall(event(callback, word(0)))
            _, callback = sync(conn)
            conn.sendall(event(callback, word(0)))
            dispatch, _ = self.dispatch.accept()
            with dispatch:
                dispatch.settimeout(4)
                expected = ('/dispatch hl.dsp.send_shortcut({mods="' + mods +
                            '", key="V", window="address:0xabc"})').encode()
                self.assertEqual(read_exact(dispatch, len(expected)), expected)
                dispatch.sendall(b"ok")
            with tempfile.TemporaryFile() as output:
                socket.send_fds(conn, [event(7, string("text/plain"))], [output.fileno()])
                deadline = time.monotonic() + 3
                while os.fstat(output.fileno()).st_size < len(text.encode()):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                output.seek(0)
                self.assertEqual(output.read(), text.encode())
            self.matched()

    def test_lock_unlock_and_updated_snapshot(self):
        self.trigger("blocked")
        self.matched()
        self.assertFalse(select.select([self.display, self.dispatch], [], [], 0)[0])
        self.paste("org.gnome.TextEditor", "CTRL", "Привет из AnyKeys!")
        self.paste("org.gnome.TextEditor", "CTRL", "Пример\nдва")
        self.paste("com.mitchellh.ghostty", "CTRL SHIFT", "Новая версия")
        self.events.close()
        self.assertEqual(self.proc.wait(timeout=5), 0)
        self.assertFalse(self.channel.exists())


if __name__ == "__main__":
    unittest.main()
