"""Exercise the Arch migration without accessing the real user manager."""
import os
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[2]
arch = root / "packaging/arch"
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    config, data = home / "cfg", home / "data"
    unit = config / "systemd/user/anykeys.service"
    desktop = data / "applications/anykeys.desktop"
    auto = config / "autostart/anykeys-autostart.desktop"
    binary = home / ".local/bin/anykeys"
    unknown = binary.with_name("anykeys-hyprland")
    files = {
        unit: (arch / unit.name).read_text().replace(
            "/usr/bin/anykeys-hyprland", '"/old/target/release/anykeys-hyprland"'),
        desktop: (root / "packaging/anykeys.desktop").read_text().replace(
            "/usr/bin/anykeys", f'"{binary}"'),
        auto: (arch / auto.name).read_text().replace("/usr/bin/", ""),
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    binary.parent.mkdir(parents=True)
    unknown.write_text("custom")
    binary.symlink_to(unknown)
    (config / "anykeys").mkdir()
    for name in ("config.json", "last-good.json"):
        (config / "anykeys" / name).write_bytes((root / "extension/default.json").read_bytes())

    usr = home / "usr"
    for path in (usr / "lib/systemd/user/anykeys.service",
                 usr / "share/applications/anykeys.desktop"):
        path.parent.mkdir(parents=True)
        path.write_bytes((arch / path.name).read_bytes())
    script = usr / "lib/anykeys/migrate-user"
    script.parent.mkdir()
    script.write_bytes((arch / script.name).read_bytes())
    with patch.dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(config),
                    XDG_DATA_HOME=str(data), XDG_RUNTIME_DIR=tmp), patch("subprocess.run") as run:
        for _ in range(2):
            runpy.run_path(str(script), run_name="__main__")
        run.assert_called_once_with(["/usr/bin/systemctl", "--user", "daemon-reload"], check=True, timeout=3)
    for path, text in files.items():
        assert not path.exists()
        backup, = path.parent.glob(".anykeys-backup-*/" + path.name)
        assert backup.read_text() == text
    assert binary.is_symlink() and unknown.read_text() == "custom"
    for name in ("config.json", "last-good.json"):
        assert (config / "anykeys" / name).read_bytes() == (root / "extension/default.json").read_bytes()
