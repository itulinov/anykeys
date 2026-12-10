"""Integration runner. Only inject input into the compositor started by run.sh."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

import dbus

HOME = Path.home()
DIR = Path(os.environ["XDG_CONFIG_HOME"]) / "anykeys"
STATUS = Path(os.environ["XDG_RUNTIME_DIR"]) / "anykeys/status.json"
RUNTIME = Path(os.environ["XDG_RUNTIME_DIR"])
STOPPED = STATUS.with_name("stopped")
TEXT = HOME / "received"
EXT = "anykeys@anykeys.local"
SNIPPET = "Письмо 🙂\nВторая строка"
children = []


def wait(check, timeout=6):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            if value := check():
                return value
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        time.sleep(0.035)
    attempt = STATUS.with_name("chatgpt-attempt")
    detail = f", attempt: {attempt.read_text()!r}" if attempt.exists() else ""
    raise AssertionError(f"Timeout at {check.__code__.co_firstlineno}, observation: {obs()}{detail}")


def obs():
    return json.loads((HOME / "observation").read_text())


def status():
    return json.loads(STATUS.read_text())


def launch(*args):
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    children.append(process)
    return process


def write_config(data):
    tmp = DIR / "edited.tmp"
    tmp.write_text(data)
    tmp.chmod(0o600)
    tmp.replace(DIR / "config.json")


def apply(config):
    config["revision"] = str(uuid.uuid4())
    write_config(json.dumps(config))
    wait(lambda: status()["requested"] == config["revision"])
    return status()


def key(code, pressed):
    session.NotifyKeyboardKeycode(code, pressed)
    time.sleep(0.012)


def tap(code):
    key(code, True)
    key(code, False)


def chain(*codes):
    for code in codes:
        tap(code)
    time.sleep(0.06)


def move_in_window(x, y):
    left, top, _, _ = obs()["frame"]
    x += left
    y += top
    px, py = obs()["pointer"]
    session.NotifyPointerMotionRelative(x - px, y - py)
    wait(lambda: obs()["pointer"] == [x, y])


def click_in_window(x, y, times=1):
    move_in_window(x, y)
    time.sleep(.15)
    for _ in range(times):
        session.NotifyPointerButton(272, True)
        time.sleep(.05)
        session.NotifyPointerButton(272, False)
        time.sleep(.08)


def editor():
    process = launch(sys.executable, "tests/wayland/editor.py", str(TEXT))
    wait(lambda: obs().get("title") == f"AnyKeys GTK Editor {process.pid}")
    return process


def panel_icon():
    initial_editor = editor()
    wait(lambda: obs().get("icon") == "default.png" and obs().get("indicator"))
    key(66, True)
    wait(lambda: obs().get("icon") == "active.png")
    key(66, False)
    wait(lambda: obs().get("icon") == "active.png")
    tap(1)  # Escape cancels capture.
    wait(lambda: obs().get("icon") == "default.png" and obs()["mode"] == 1)

    tap(66)
    wait(lambda: obs().get("icon") == "active.png")
    key(30, True)  # An unmatched key cancels while its release is still pending.
    wait(lambda: obs().get("icon") == "default.png")
    key(30, False)
    wait(lambda: obs()["mode"] == 1)

    tap(66)
    wait(lambda: obs().get("icon") == "active.png")
    wait(lambda: obs().get("icon") == "default.png" and obs()["mode"] == 1)  # Step timeout.
    chain(66, 17, 50)
    wait(lambda: TEXT.read_text() == "Привет из AnyKeys!" and obs().get("icon") == "default.png")
    assert launch("gtk-launch", "anykeys").wait(timeout=5) == 0
    time.sleep(.6)
    assert obs()["editors"] == 0 and obs()["icon"] == "default.png"

    left, top, width, height = obs()["indicator"]
    x, y = int(left + width / 2), int(top + height / 2)

    def click_at(x, y, times=1, button=272):
        px, py = obs()["pointer"]
        session.NotifyPointerMotionRelative(x - px, y - py)
        wait(lambda: obs()["pointer"] == [x, y])
        for _ in range(times):
            session.NotifyPointerButton(button, True)
            time.sleep(.05)
            session.NotifyPointerButton(button, False)
            time.sleep(.06)

    click_at(x, y)
    items = wait(lambda: obs()["menu"])
    assert obs()["editors"] == 0
    assert [item["label"] for item in items] == ["Открыть Kitty для ChatGPT", "Настройки", "Выход"]
    tap(1)  # Dismiss the popup before testing the double click.
    wait(lambda: obs()["menu"] is None)
    click_at(x, y, 4)  # Two rapid requests must open only one editor.
    launched = wait(lambda: obs() if obs().get("title") == "AnyKeys" else None)["window"]
    time.sleep(.6)
    assert obs()["menu"] is None and obs()["editors"] == 1
    assert obs()["desktop"] == "anykeys.desktop" and obs()["desktopIcon"] == "anykeys"

    def title_button(offset):
        time.sleep(.6)  # Wait for the compositor window animation.
        left, top, width, _ = obs()["frame"]
        click_at(left + width - offset, top + 14, 1)

    title_button(50)
    time.sleep(.6)
    assert obs().get("window") == launched and not obs().get("maximized")
    title_button(78)
    time.sleep(.6)
    assert obs().get("window") == launched and not obs().get("maximized")

    left, top, _, _ = wait(lambda: obs()["frame"] if obs()["frame"][2] == 840 else None)
    click_at(left + 180, top + 14, 2)
    wait(lambda: obs().get("maximized") and obs()["frame"][2] > 840)
    other_editor = editor()

    def menu_action(label, button=273):
        click_at(x, y, button=button)
        wait(lambda: obs()["menu"])
        time.sleep(.25)  # Wait for the popup animation before using item coordinates.
        items = obs()["menu"]
        assert [item["label"] for item in items] == ["Открыть Kitty для ChatGPT", "Настройки", "Выход"]
        item = next(item for item in items if item["label"] == label)
        click_at(item["x"], item["y"])

    menu_action("Настройки", button=272)
    wait(lambda: obs().get("window") == launched)
    assert obs()["editors"] == 1
    title_button(22)
    wait(lambda: obs()["editors"] == 0)
    menu_action("Настройки")
    wait(lambda: obs()["editors"] == 1 and obs().get("title") == "AnyKeys")
    saved_config = (DIR / "config.json").read_bytes()
    menu_action("Выход", button=272)
    wait(lambda: STOPPED.exists() and not obs()["indicator"] and obs()["editors"] == 0
         and not status()["online"])
    assert (DIR / "config.json").read_bytes() == saved_config

    for mode, expected in (("lock", "unlock-dialog"), ("unlock", "user")):
        (HOME / "mode-request").write_text(mode)
        wait(lambda: obs()["sessionMode"] == expected)
        assert STOPPED.exists() and not obs()["indicator"]

    focused_editor = editor()
    chain(66, 17, 50)
    wait(lambda: TEXT.read_text() == "wm" and obs()["mode"] == 1)
    assert launch("gtk-launch", "anykeys").wait(timeout=5) == 0
    wait(lambda: not STOPPED.exists() and status()["online"] and obs()["icon"] == "default.png"
         and obs()["editors"] == 0)
    time.sleep(.6)
    assert obs()["editors"] == 0
    menu_action("Выход")
    wait(lambda: STOPPED.exists() and obs()["editors"] == 0 and not obs()["indicator"])
    assert launch(str(HOME / "anykeys")).wait(timeout=5) == 0
    wait(lambda: not STOPPED.exists() and obs()["icon"] == "default.png" and obs()["editors"] == 0)
    editor_after_restart = editor()
    chain(66, 17, 50)
    wait(lambda: TEXT.read_text() == "Привет из AnyKeys!")
    for process in (initial_editor, other_editor, focused_editor, editor_after_restart):
        process.terminate()
        process.wait(timeout=5)
    print("Panel editor, headless launcher, exit, lock/unlock and restored F8 capture", flush=True)


def chatgpt():
    original = json.loads((DIR / "config.json").read_text())
    cfg = json.loads(json.dumps(original))
    cfg["rules"].append(dict(id="chatgpt", name="ChatGPT", enabled=True,
                            sequence=["KEY_G", "KEY_S"], text="", action="chatgpt"))
    requests = HOME / "chatgpt-requests"
    cfg["chatgpt_script"] = f"""import json
import sys

print(json.dumps(dict(state="ready", message="Test Firefox ready")), flush=True)
for line in sys.stdin:
    with open({str(requests)!r}, "a") as log:
        log.write(line)
    print(json.dumps(dict(state="sent", message="Test request sent")), flush=True)
"""
    python = Path(os.environ["XDG_DATA_HOME"]) / "anykeys/playwright-venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    process_status = STATUS.with_name("chatgpt-status")
    attempt = STATUS.with_name("chatgpt-attempt")

    def open_firefox():
        assert not apply(cfg)["error"]
        error = bus.call_blocking("org.gnome.Shell", "/io/github/itulinov/AnyKeys",
                                  "io.github.itulinov.AnyKeys", "OpenFirefox", "s",
                                  (cfg["revision"],))
        assert not error

    assert not apply(cfg)["error"]
    settings = launch(str(Path("target/release/anykeys").resolve()), "--settings")
    wait(lambda: obs().get("title") == "AnyKeys")
    time.sleep(.5)
    click_in_window(230, 55)  # ChatGPT tab
    click_in_window(150, 240)  # Script editor
    key(29, True)
    tap(107)  # Ctrl+End
    key(29, False)
    chain(28, 25, 30, 31, 31)  # Append a line containing "pass".
    click_in_window(60, 613)  # Save
    wait(lambda: status()["active"] != cfg["revision"] and not status()["error"])
    cfg = json.loads((DIR / "config.json").read_text())
    assert cfg["chatgpt_script"].endswith("pass")
    click_in_window(86, 100)  # Open Firefox
    wait(lambda: process_status.read_text() == "Test Firefox ready")
    settings.terminate()
    settings.wait(timeout=5)

    app = editor()
    window = obs()["window"]
    chain(66, 17, 50)
    wait(lambda: TEXT.read_text() == original["rules"][0]["text"])
    key(29, True)
    tap(30)  # Ctrl+A
    key(29, False)
    chain(66, 34, 31)
    wait(lambda: process_status.read_text() == "Test request sent")
    assert obs()["window"] == window
    assert [json.loads(line)["text"] for line in requests.read_text().splitlines()] == [
        original["rules"][0]["text"]
    ]

    chain(66, 34)
    key(31, True)
    time.sleep(.65)
    assert len(requests.read_text().splitlines()) == 1
    key(31, False)
    wait(lambda: len(requests.read_text().splitlines()) == 2)

    tap(106)  # Clear the selection while the old clipboard text remains.
    chain(66, 34, 31)
    time.sleep(1.4)
    assert len(requests.read_text().splitlines()) == 2
    assert obs()["window"] == window

    terminal = launch("kitty", "--config", "NONE", "-o", "hide_window_decorations=yes",
                      "-o", "window_padding_width=0", "-o", "allow_remote_control=socket-only",
                      "--listen-on", f"unix:{RUNTIME}/anykeys/kitty-{{kitty_pid}}.sock",
                      "--title", "AnyKeys ChatGPT terminal",
                      sys.executable, "-c", "import time; print('\\n    AnyKeysTerminal', flush=True); time.sleep(30)")
    wait(lambda: obs().get("title") == "AnyKeys ChatGPT terminal")
    time.sleep(.35)
    move_in_window(24, 30)
    time.sleep(.1)
    session.NotifyPointerButton(272, True)
    time.sleep(.08)
    move_in_window(230, 30)
    time.sleep(.08)
    session.NotifyPointerButton(272, False)
    time.sleep(.1)
    tap(66)
    wait(lambda: "Распознана клавиша F8" in attempt.read_text())
    tap(34)
    wait(lambda: "Распознана клавиша G." in attempt.read_text())
    tap(31)
    wait(lambda: len(requests.read_text().splitlines()) == 3)
    assert json.loads(requests.read_text().splitlines()[-1])["text"] == " AnyKeysTerminal"
    wait(lambda: "Текст передаётся скрипту Firefox." in attempt.read_text())
    click_in_window(230, 60)
    chain(66, 34, 31)
    wait(lambda: "нет выделенного текста" in attempt.read_text())
    assert len(requests.read_text().splitlines()) == 3
    terminal.terminate()
    terminal.wait(timeout=5)

    copies = HOME / "terminal-copy-keys"
    delayed = launch(sys.executable, "tests/wayland/terminal.py", str(copies))
    wait(lambda: obs().get("title") == "AnyKeys delayed terminal")
    chain(66, 34, 31)
    wait(lambda: len(requests.read_text().splitlines()) == 4)
    assert copies.read_text() == "2"
    assert json.loads(requests.read_text().splitlines()[-1])["text"] == "Delayed terminal selection"

    chain(66, 34, 31)
    wait(lambda: obs().get("title") != "AnyKeys delayed terminal")
    wait(lambda: "исходное окно потеряло фокус" in attempt.read_text())
    time.sleep(.25)
    assert copies.read_text() == "3"
    assert len(requests.read_text().splitlines()) == 4
    delayed.wait(timeout=5)

    cfg["chatgpt_script"] = "def broken("
    open_firefox()
    wait(lambda: "строка 1" in process_status.read_text())
    assert not apply(original)["error"]
    app.terminate()
    app.wait(timeout=5)
    print("ChatGPT action, Kitty selection, terminal copy retry, focus cancellation and script restart", flush=True)


def run():
    initial_editor = editor()
    cfg = json.loads((DIR / "config.json").read_text())
    rule = cfg["rules"][0]
    rule["text"] = SNIPPET
    cfg["rules"].append(dict(rule, id="second", sequence=["KEY_W", "KEY_P"], text="!"))
    assert not apply(cfg)["error"]
    expected = ""
    for _ in range(100):
        chain(66, 17, 50)
    expected += SNIPPET * 100
    wait(lambda: TEXT.read_text() == expected)
    print("100 Unicode multiline pastes", flush=True)

    def ordinary_input():
        nonlocal expected
        wait(lambda: obs()["mode"] == 1)
        tap(30)
        expected += "a"
        wait(lambda: TEXT.read_text() == expected)

    for code in (1, 45, 42):  # Escape, wrong key, Shift
        chain(66, 17, code)
        ordinary_input()
    x, y, _, _ = obs()["frame"]
    px, py = obs()["pointer"]
    session.NotifyPointerMotionRelative(x + 50 - px, y + 50 - py)
    wait(lambda: obs()["pointer"] == [x + 50, y + 50])
    tap(66)
    wait(lambda: obs()["mode"] == 0)
    session.NotifyPointerButton(272, True)
    session.NotifyPointerButton(272, False)
    wait(lambda: obs()["mode"] == 1, timeout=1)
    # A delivered click can reposition the caret inside the text view.
    key(29, True)
    tap(107)  # Ctrl+End
    key(29, False)
    ordinary_input()
    chain(66, 17)
    wait(lambda: obs()["mode"] == 0)
    ordinary_input()
    key(66, True)
    time.sleep(0.65)
    key(66, False)
    key(17, True)
    time.sleep(0.6)
    key(50, True)
    key(17, False)
    time.sleep(0.6)
    key(50, False)
    expected += SNIPPET
    wait(lambda: TEXT.read_text() == expected)
    chain(66, 17, 25)
    expected += "!"
    wait(lambda: TEXT.read_text() == expected)
    key(66, True)
    wait(lambda: obs()["mode"] == 0)
    wait(lambda: obs()["mode"] == 1, timeout=11)
    key(66, False)
    chain(30)
    expected += "a"
    wait(lambda: TEXT.read_text() == expected)
    chain(66, 17)
    key(50, True)
    wait(lambda: obs()["mode"] == 0)
    wait(lambda: obs()["mode"] == 1, timeout=11)
    key(50, False)
    # After the hard deadline the application owns the still-held key.
    # Only ordinary repeats of that key may precede the next input.
    tap(30)
    wait(lambda: TEXT.read_text().endswith("a") and TEXT.read_text() != expected)
    actual = TEXT.read_text()
    assert actual.startswith(expected) and not actual[len(expected):-1].strip("m")
    expected = actual
    tap(58)  # Caps Lock
    chain(66, 17, 50)
    tap(58)
    expected += SNIPPET
    wait(lambda: TEXT.read_text() == expected)

    subprocess.run(["gsettings","set","org.gnome.desktop.input-sources","sources","[('xkb','ru')]"],check=True)
    time.sleep(0.8)
    tap(17)
    expected += "ц"
    wait(lambda: TEXT.read_text() == expected)
    chain(66,17,50)
    expected += SNIPPET
    wait(lambda: TEXT.read_text() == expected)
    subprocess.run(["gsettings","set","org.gnome.desktop.input-sources","sources","[('xkb','us')]"],check=True)
    time.sleep(.6)
    print("RU/EN, Caps Lock, repeats, overlap, cancellation and emergency release", flush=True)

    chain(66,17)
    cfg["leader"] = "Ctrl+F9"
    assert not apply(cfg)["error"]
    wait(lambda: obs()["mode"] == 1)
    key(29, True)
    tap(67)
    chain(17,50)
    assert TEXT.read_text() == expected
    key(29, False)
    expected += SNIPPET
    wait(lambda: TEXT.read_text() == expected)
    active = cfg["revision"]
    cfg["rules"].append(dict(rule, id="prefix", sequence=["KEY_W"]))
    rejected = apply(cfg)
    assert rejected["error"] and rejected["active"] == active
    cfg["rules"].pop()
    cfg["leader"] = "F12"
    result = apply(cfg)
    assert result["error"] and result["active"] == active
    write_config("{")
    wait(lambda: status()["requested"] is None and status()["error"])
    for op in ("disable", "enable"):
        subprocess.run(["gnome-extensions", op, EXT],check=True)
        wait(lambda: status()["online"] == (op == "enable"))
    assert status()["active"] == active and status()["error"]
    cfg["leader"] = "F8"
    assert not apply(cfg)["error"]
    for file in (DIR / "config.json", DIR / "last-good.json", STATUS):
        assert file.stat().st_mode & 0o777 == 0o600
        assert file.parent.stat().st_mode & 0o777 == 0o700
    chain(66,17)
    subprocess.run(["gnome-extensions","disable",EXT],check=True)
    wait(lambda: not status()["online"])
    tap(30)
    expected += "a"
    wait(lambda: TEXT.read_text() == expected)
    subprocess.run(["gnome-extensions","enable",EXT],check=True)
    wait(lambda: status()["online"])
    chain(66, 17)
    key(56, True)
    tap(15)
    key(56, False)
    ordinary_input()
    chain(66, 17)
    wait(lambda: obs()["mode"] == 0)
    (HOME / "mode-request").write_text("lock")
    wait(lambda: not status()["online"])
    (HOME / "mode-request").write_text("unlock")
    wait(lambda: status()["online"])
    ordinary_input()
    chain(66,17)
    wait(lambda: obs().get("icon") == "active.png")
    initial_editor.terminate()
    wait(lambda: obs()["mode"] == 1 and obs().get("icon") == "default.png")
    editor()
    chain(66,17)
    wait(lambda: obs().get("icon") == "active.png")
    editor()
    wait(lambda: obs()["mode"] == 1 and obs().get("icon") == "default.png")
    tap(30)
    wait(lambda: TEXT.read_text() == "a")
    print("Reload, conflict, last-good, focus loss and disable",flush=True)


def apps():
    cfg = json.loads((DIR / "config.json").read_text())
    cfg["rules"][0]["text"] = SNIPPET
    assert not apply(cfg)["error"]
    document = HOME / "example.txt"
    document.write_text("")
    launch("gnome-text-editor", "--standalone", str(document))
    wait(lambda: "example.txt" in (obs().get("title") or ""))
    time.sleep(.3)
    chain(66,17,50)
    key(29, True)
    tap(31)
    key(29, False)
    wait(lambda: document.read_text().rstrip("\n") == SNIPPET)
    print("GNOME Text Editor saved exact snippet",flush=True)

    page = HOME / "input.html"
    page.write_text('<meta charset="utf-8"><title>AnyKeys browser</title><textarea autofocus '
                    'oninput="document.title=JSON.stringify(this.value)"></textarea>')
    launch("google-chrome", "--ozone-platform=wayland", "--no-first-run",
           "--disable-sync", "--disable-background-networking", "--password-store=basic",
           "--user-data-dir=" + str(HOME / "chrome"), "--app=" + page.as_uri())
    wait(lambda: "AnyKeys browser" in (obs().get("title") or ""), timeout=15)
    chain(66,17,50)
    wait(lambda: json.dumps(SNIPPET,ensure_ascii=False) in (obs().get("title") or ""))
    print("Chrome textarea received exact snippet",flush=True)

    # Read the terminal's input bytes directly, with no command interpreter.
    received = HOME / "terminal-input"
    program = ("import os,tty,sys; tty.setraw(0); os.write(1,b'\\x1b[?2004h'); "
               "f=open(sys.argv[1],'wb',buffering=0)\nwhile True: f.write(os.read(0,4096))")
    launch("kitty", "--config", "NONE", "--title", "AnyKeys terminal",
           sys.executable, "-I", "-c", program, str(received))
    wait(lambda: obs().get("title") == "AnyKeys terminal" and received.exists())
    app = obs()["app"]
    chain(66,17,50)
    wait(lambda: received.read_bytes() == b"\x1b[200~" + SNIPPET.encode() + b"\x1b[201~")
    print("Terminal",app,"received bracketed paste without Enter",flush=True)

    launch("ptyxis", "--new-window")
    wait(lambda: "ptyxis" in str(obs().get("app") or "").lower())
    print("Ptyxis application ID:", obs().get("gtk"),obs().get("app"), flush=True)

    settings = launch(str(Path("target/release/anykeys").resolve()), "--settings")
    wait(lambda: obs().get("title") == "AnyKeys")
    time.sleep(.5)

    # Coordinates within the 840x638 window in the fixed test profile.
    click = click_in_window

    def save():
        before = status()["active"]
        click(60, 613)
        wait(lambda: status()["active"] != before and not status()["error"])
        return json.loads((DIR / "config.json").read_text())["rules"]

    click(50, 110)  # Establish pointer focus on the new Wayland surface.
    click(160, 55)  # Combinations
    for suffix in (50, 25):
        click(95, 169)  # Add rule
        click(270, 284)  # Record physical keys
        if suffix == 50:
            click(60, 55)  # Keep recording while the general tab is visible.
        chain(16, suffix, 28)
        if suffix == 50:
            click(160, 55)
        click(270, 368)
        tap(suffix)
        rules = save()
        letter = "M" if suffix == 50 else "P"
        assert rules[-1]["sequence"] == ["KEY_Q", "KEY_" + letter]
        assert rules[-1]["text"] == letter.lower(), repr(rules[-1])

    click(270, 284)
    chain(16, 28)  # Q alone conflicts with Q → M.
    before = (DIR / "config.json").read_bytes()
    click(60, 613)
    assert (DIR / "config.json").read_bytes() == before
    click(270, 284)
    chain(16, 25, 28)
    click(270, 368)
    key(29, True)
    tap(30)  # Select the previous snippet text
    key(29, False)
    tap(48)
    assert save()[-1]["text"] == "b"

    click(270, 284)
    chain(17, 1)  # Escape leaves the previous chain intact.
    assert save()[-1]["sequence"] == ["KEY_Q", "KEY_P"]

    click(225, 146)  # Disable the selected rule
    assert not save()[-1]["enabled"]
    click(225, 146)
    assert save()[-1]["enabled"]
    # Delete a newly added spare rule, then persist the two recorded ones.
    click(95, 169)
    click(270, 489)
    assert len(save()) == len(rules)
    click(95, 169)  # Discard an unsaved rule by loading from disk.
    click(180, 613)
    assert len(save()) == len(rules)

    time.sleep(.8)  # Allow the editor to refresh the applied revision.
    revision = status()["active"]
    click(811, 613)
    (HOME / "clipboard-request").touch()
    wait(lambda: (HOME / "clipboard").read_text() == revision)
    settings.terminate()
    settings.wait(timeout=5)
    editor()
    chain(66, 16, 50)
    chain(66, 16, 25)
    wait(lambda: TEXT.read_text() == "mb")
    print("GUI recording, cancel, save, reload, revision copy and restored rules", flush=True)


if __name__ == "__main__":
    bus = dbus.SessionBus()
    wait(lambda: bus.name_has_owner("org.gnome.Shell"))
    pid = bus.call_blocking("org.freedesktop.DBus","/org/freedesktop/DBus","org.freedesktop.DBus",
                            "GetConnectionUnixProcessID","s",("org.gnome.Shell",))
    assert int(pid) == int(sys.argv[1]) and os.environ["WAYLAND_DISPLAY"] == "wayland-anykeys-test"
    wait(lambda: STATUS.exists() and (HOME / "observation").exists())
    name = "org.gnome.Mutter.RemoteDesktop"
    remote = dbus.Interface(bus.get_object(name, "/org/gnome/Mutter/RemoteDesktop"),name)
    session = dbus.Interface(bus.get_object(name,remote.CreateSession()),name+".Session")
    session.Start()
    try:
        wait(lambda: obs().get("ready") and obs()["mode"] == 2)
        tap(1)
        wait(lambda: obs()["mode"] == 1)
        if sys.argv[2:] == ["restart"]:
            previous = json.loads((DIR / "last-good.json").read_text())
            wait(lambda: status()["online"] and status()["active"] == previous["revision"]
                 and status()["error"])
            editor()
            chain(66, 16, 50)
            wait(lambda: TEXT.read_text() == "m")
            print("Fresh Shell recovered the saved GUI rule from last-good", flush=True)
        else:
            panel_icon()
            if os.environ.get("ANYKEYS_TEST_APPS_ONLY") != "1":
                chatgpt()
                run()
            apps()
    finally:
        session.Stop()
        for child in children:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
