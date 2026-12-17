"""A16. Exercise migration of real 1.1.1-1 binaries, without executing them."""
from pathlib import Path
import hashlib
import subprocess as sp
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
default = root / "target/accept111/4d0effe5f9e3/anykeys-1.1.1-1-x86_64.pkg.tar.zst"
archive = Path(sys.argv[1]) if len(sys.argv) > 1 else default
if not __debug__ or not archive.is_file():
    sys.exit(77)
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
print(archive, digest, flush=True)
assert digest == "acd23206fe1febe6ae58d44de3e1d171c31ed89b5d78d1bdce71835e66d1948b"
with tempfile.TemporaryDirectory() as work:
    home = Path(work)
    env = dict(PATH="/usr/bin", HOME=work, XDG_RUNTIME_DIR=work, XDG_CONFIG_HOME=str(home / "cfg"))
    local = home / ".local/bin"
    local.mkdir(parents=True)
    original = {}
    for name in ("anykeys", "anykeys-hyprland"):
        original[name] = sp.check_output(["bsdtar", "-xOf", archive, "usr/bin/" + name])
        (local / name).write_bytes(original[name])
    config = home / "cfg/anykeys"
    config.mkdir(parents=True)
    data = (root / "extension/default.json").read_bytes()
    for name in ("config.json", "last-good.json"):
        (config / name).write_bytes(data)
    for _ in range(2):
        sp.run(["/usr/bin/python", "-I", root / "packaging/arch/migrate-user"], env=env, timeout=5, check=True)
    for name, image in original.items():
        backup, = local.glob(".anykeys-backup-*/" + name)
        assert not (local / name).exists() and backup.read_bytes() == image
        print(name, hashlib.sha256(image).hexdigest(), "backup OK")
    for name in ("config.json", "last-good.json"):
        assert (config / name).read_bytes() == data
        print(name, hashlib.sha256(data).hexdigest(), "unchanged")
