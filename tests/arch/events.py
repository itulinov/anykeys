"""Count actual user-unit starts, independently from pacman's output."""
import json
from pathlib import Path
import sys


def verify(lines, rows, uid, tx):
    assert tx["step"] == "committed"
    for prefix in ("activation", "confirmed"):
        matching = [line for line in lines if f"AnyKeys {prefix} uid={uid} sid=" in line]
        assert len(matching) == 1 and matching[0].endswith("sid=" + tx["login"]["session"]), matching
    starts = [row.get("USER_UNIT", row.get("UNIT")) for row in rows
              if row.get("MESSAGE_ID") == "39f53479d3a045ac8e11786248231fbf" and row.get("_UID") == str(uid)]
    for unit in ("anykeys.service", "anykeys-tray.service"):
        assert starts.count(unit) == int(unit in tx["attempts"]), (unit, starts, tx["attempts"])
    print("confirmed", tx["id"], "unit starts", starts)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit(77)
    base, uid = sys.argv[1:]
    verify(Path(base).read_text().splitlines(), [json.loads(row) for row in Path(base + ".systemd").read_text().splitlines()],
           uid, json.loads(Path(base + ".journal").read_text()))
