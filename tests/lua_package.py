"""Offline smoke test against extracted package files and a local fake Socket2."""
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile

package = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    sp.run(["bsdtar", "-xf", package, "-C", root], check=True)
    exe = root / "usr/bin/anykeys-hyprland"
    assert (root / "usr/share/anykeys/capture.lua").read_bytes() == Path("crates/anykeys-hyprland/capture.lua").read_bytes()
    env = dict(HOME=work, XDG_CONFIG_HOME=work, XDG_RUNTIME_DIR=work,
               HYPRLAND_INSTANCE_SIGNATURE="fake", PATH=work)
    sync = [exe, "--lua-sync"]
    out = sp.check_output(sync, env=env, text=True)
    generated = root / "anykeys/capture.lua"
    assert out.strip() == f'dofile("{generated}")'
    sp.run(["lua", "tests/lua_capture.lua", generated], check=True)
    before = generated.read_bytes()
    cfg = json.loads(Path("extension/default.json").read_text())
    cfg["leader"] = "Ctrl+F8"
    (root / "anykeys/config.json").write_text(json.dumps(cfg))
    assert sp.run(sync, env=env, capture_output=True).returncode != 0
    assert before == generated.read_bytes()
    ctl = root / "hyprctl"
    ctl.write_text("""#!/bin/sh
echo "$*" >> "$HOME/queries"
case "$*" in
"-j activewindow") echo '{"address":"0xab"}';;
"-j binds") echo '[{"description":"AnyKeys Lua 1.1"}]';;
*) exit 42;;
esac
""")
    ctl.chmod(0o700)
    path = root / "hypr/fake/.socket2.sock"
    path.parent.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.settimeout(4)
        server.bind(str(path))
        server.listen()
        with sp.Popen([exe], env=env) as process:
            try:
                conn, _ = server.accept()
                with conn:
                    conn.sendall(b'activewindowv2>>ab\nanykeys>>"example"\ncustom>>anykeys.lua.v1,stale,0,0xab\n')
                assert process.wait(timeout=5) == 0
            finally:
                if process.poll() is None:
                    process.kill()
    assert (root / "queries").read_text().splitlines() == ["-j activewindow", "-j binds"]
    print("Package OK. No native plugin or paste requested.")
