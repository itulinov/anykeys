"""Offline checks for process-image provenance and logind selection."""
import hashlib
import uuid
import json
import os
from pathlib import Path
import runpy
import subprocess as sp
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
ARCH = ROOT / "packaging/arch"
SESSION = runpy.run_path(str(ARCH / "session"))
ACTIVATE = runpy.run_path(str(ARCH / "activate"))
TEXT = "AnyKeys 1.1.3 установлен. Чтобы завершить обновление, выйдите из учётной записи и войдите снова или перезагрузите компьютер."


def link_destination(name, kwargs):
    parent = kwargs.get("dst_dir_fd")
    if parent is None:
        return Path(name)
    return Path(os.readlink(f"/proc/self/fd/{parent}")) / name


def recovery_files(folder):
    # Private checkpoints also retain their claims. Include every file in
    # those directories when comparing recovery resources before and after.
    return (p for p in folder.rglob("*") if not p.is_dir())


def archive_generations(path, archive):
    claim = working(path)
    if claim and claim.exists():
        # Before generations a sealed intent and saved lived at a fixed name.
        claim.rename(path.with_name("." + path.name.lstrip(".") + ".claim"))
    for entry in path.parent.glob(".anykeys-retired-gen-" + path.name + "-*"):
        # A historical writer did not leave independent generation seals either.
        seal = path.with_name(SESSION["evidence_anchor"](SESSION["pending_record"](entry)))
        seal.rename(archive / seal.name)
        entry.rename(archive / entry.name)


def historical_owner(owner, *, journal=None, version=None):
    # A previous release had no generation witnesses. Keep the modern
    # fixture separately so these cases exercise the old envelope itself.
    archive = owner.parent.parent / "modern-evidence"
    archive.mkdir()
    archive_generations(owner, archive)
    if journal:
        archive_generations(journal, archive)
    if version:
        intent = json.loads(owner.read_bytes())
        del intent["owner_id"], intent["progress"]["state_sha256"]
        if version == "legacy":
            del intent["progress"], intent["progress_version"]
        else:
            intent["progress_version"] = {"v1": 1, "v2": 2}[version]
            if version == "v1":
                del intent["progress"]["inputs_sha256"]
        owner.write_bytes(SESSION["journal_bytes"](intent))
        return intent


def working(path, *, completed=False):
    """Locate a generation independently of the session implementation."""
    prefix = ".anykeys-retired-gen-" + path.name + "-"
    opens = sorted(path.parent.glob(prefix + "*-open"), key=lambda p: int(p.name.split("-")[-2]))
    if not opens:
        return path.with_name(".pending-claim" if path.name == "pending.json" else "." + path.name.lstrip(".") + ".claim")
    opening = opens[-1]
    header = json.loads(opening.read_bytes())
    folder = path.with_name(header["directory"])
    for item, key in ((path.parent, "parent"), (folder, "folder"), (opening, "owner_id")):
        info = item.lstat()
        if header[key] != [info.st_dev, info.st_ino]:
            raise AssertionError((key, item))
    if header["name"] != path.name or header["number"] != len(opens):
        raise AssertionError(header["name"])
    result = path.with_name(prefix + str(len(opens)) + "-result")
    if result.exists():
        receipt = json.loads(result.read_bytes())
        info = opening.stat()
        if receipt["opening"] != [info.st_ino, info.st_ctime_ns, hashlib.sha256(opening.read_bytes()).hexdigest()]:
            raise AssertionError(result)
        if not completed:
            return None
    elif completed:
        raise AssertionError(opening)
    return folder


class TestActivation(unittest.TestCase):
    def setUp(self):
        # Fail before exec if a fixture misses a manager, bus or GUI mock.
        isolated = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cutoff"
        for module in (SESSION, ACTIVATE):
            self.enterContext(patch.dict(module["activate"].__globals__, CUTOFF=isolated, DEFERRED=isolated.parent / "deferred"))
        popen = sp.Popen
        def offline(argv, *args, **kwargs):
            self.assertEqual(argv[0], "bsdtar")
            return popen(argv, *args, **kwargs)
        self.enterContext(patch.object(sp, "Popen", offline))

    def test_artifacts(self):
        for version in ("1.1.2", "1.1.3"):
            package = ROOT / f"dist/anykeys-{version}-1-x86_64.pkg.tar.zst"
            def read(name):
                return sp.check_output(["bsdtar", "-xOf", package, name])
            if version == "1.1.2":
                self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(),
                                 "63a8f188fc261d96267a8fbc2e76e4210e09a99be2e896707a4578fbc76692c8")
                expected = SESSION["OLD"]
            else:
                expected = {Path(path).name: sha for sha, path in
                            (row.split() for row in read("usr/lib/anykeys/images").decode().splitlines())}
                self.assertEqual(read("usr/share/anykeys/capture.lua"), (ROOT / "crates/anykeys-hyprland/capture.lua").read_bytes())
                self.assertEqual(read(".INSTALL"), (ARCH / "anykeys.install").read_bytes())
                def check_handler(name, payload):
                    self.assertEqual(payload, (ARCH / name).read_bytes())
                for name in ("activate", "session", "migrate-user"):
                    check_handler(name, read("usr/lib/anykeys/" + name))
                # Simulate the previous session from the same package version.
                handler = read("usr/lib/anykeys/session")
                previous = handler.replace(b"retire_override(override, source, published, staged_id is None)",
                                           b"override.unlink()")
                self.assertNotEqual(handler, previous)
                with self.assertRaises(AssertionError):
                    check_handler("session", previous)
                self.assertEqual(read("usr/share/libalpm/hooks/99-anykeys.hook"), (ARCH / "99-anykeys.hook").read_bytes())
                listing = sp.check_output(["bsdtar", "-tvf", package, "usr/bin/anykeys (deleted)"], text=True)
                self.assertTrue(listing.rstrip().endswith("usr/bin/anykeys (deleted) -> anykeys"))
                metadata = read(".PKGINFO").decode().splitlines()
                self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(),
                                 Path(str(package) + ".sha256").read_text().split()[0])
                self.assertEqual(set(expected), set(SESSION["OLD"]) | {"Hyprland"})
                self.assertEqual(expected["Hyprland"], SESSION["digest"](Path("/usr/bin/Hyprland")))
                listing = sp.check_output(["bsdtar", "-tvf", package], text=True).splitlines()
                for path in ["usr/bin/anykeys", "usr/bin/anykeys-hyprland",
                             *("usr/lib/anykeys/" + name for name in ("activate", "session", "migrate-user"))]:
                    row, = [line for line in listing if line.endswith(" " + path)]
                    self.assertTrue(row.startswith("-rwxr-xr-x"))
                for unit in (*SESSION["UNITS"], "anykeys-start.service"):
                    self.assertEqual(read("usr/lib/systemd/user/" + unit), (ARCH / unit).read_bytes())
                self.assertTrue(any("graphical-session.target.wants/anykeys-start.service -> ../anykeys-start.service" in line
                                    for line in listing))
                for dep in ("hyprland=0.57.2-12.1", "systemd", "glib2", "python", "dbus", "coreutils"):
                    self.assertIn("depend = " + dep, metadata)
                self.assertIn("pkgver = 1.1.3-1", metadata)
                self.assertFalse({"depend = cargo", "depend = rust"}.intersection(metadata))
            for name in SESSION["OLD"]:
                path = ("usr/lib/anykeys/" if name.endswith(".so") else "usr/bin/") + name
                self.assertEqual(hashlib.sha256(read(path)).hexdigest(), expected[name])

    def test_package_entrypoints(self):
        install = (ARCH / "anykeys.install").read_text()
        hook = (ARCH / "99-anykeys.hook").read_text()
        self.assertIn("When = PostTransaction", hook)
        self.assertIn("/usr/lib/anykeys/activate hook", hook)
        self.assertIn(TEXT, install)
        for operation in ("Install", "Upgrade"):
            self.assertIn("Operation = " + operation, hook)
            for present in (False, True):
                with self.subTest(operation=operation, hook=present):
                    def automatic(script):
                        direct = "/usr/lib/anykeys/activate install" in script.split("post_install() {")[1]
                        if operation == "Upgrade":
                            direct &= "post_install" in script.split("post_upgrade() {")[1]
                        return direct or present
                    self.assertTrue(automatic(install))
                    self.assertEqual(automatic(install.replace("activate install", "")), present)

    def test_launch_environment(self):
        account = unittest.mock.Mock(pw_name="local", pw_gid=55, pw_dir="/home/local")
        injected = dict.fromkeys(("PATH", "SUDO_USER", "HOME", "PYTHONPATH", "DBUS_SESSION_BUS_ADDRESS"), "foreign")
        with patch.dict(os.environ, injected), patch("pwd.getpwuid", return_value=account), \
                patch("os.getgrouplist", return_value=[55]), patch.object(sp, "run") as run:
            ACTIVATE["launch"](1100, "7", False, 123, 10)
            options = run.call_args.kwargs
            self.assertEqual((options["user"], options["group"], options["extra_groups"]), (1100, 55, [55]))
            self.assertEqual(run.call_args.args[0][-3:], ["/usr/lib/anykeys/session", "package", "7"])
            self.assertNotIn("foreign", options["env"].values())
            self.assertEqual(options["env"]["HOME"], "/home/local")
            self.assertEqual(options["env"]["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1100/bus")

    def test_sessions(self):
        fn = ACTIVATE["sessions"]
        details = [
            (0, "wayland", "yes", "no", "Hyprland"),
            (1100, "wayland", "yes", "no", "Hyprland"),
            (1100, "x11", "no", "no", "GNOME"),
            (1200, "wayland", "yes", "yes", "Hyprland"),
            (1300, "wayland", "yes", "no", "GNOME"),
            (1400, "wayland", "yes", "no", "Hyprland"),
        ]
        def loginctl(_, action, sid, *args):
            if action == "list-sessions":
                return "\n".join(str(i) for i in order)
            uid, kind, active, remote, desktop = details[int(sid)]
            return f"User={uid}\nClass=user\nType={kind}\nActive={active}\nRemote={remote}\nDesktop={desktop}\nTimestampMonotonic=123"
        order = list(range(len(details)))
        with patch.dict(fn.__globals__, command=loginctl):
            self.assertEqual(list(fn()), [(1100, "1", [("1", 123)], 123), (1400, "5", False, 123)])
            details.append(details[1])
            order.append(6)
            for _ in range(2):
                self.assertIn((1100, "1", [("1", 123), ("6", 123)], 123), list(fn()))
                order.reverse()

    def test_ambiguous_survivor(self):
        fn = SESSION["dispatch"]
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        starts = {"7": 50, "8": 150}
        fn.__globals__["CUTOFF"].write_text("100")
        def login(sid, **kwargs):
            return dict(session=sid, uid=os.getuid(), boot=boot, start=starts[sid])
        calls = []
        manager = unittest.mock.Mock(side_effect=AssertionError("unexpected activation"))
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work), patch.dict(
                fn.__globals__, login_identity=login, notification_owner=lambda sid: ":1.7",
                run=lambda *a: calls.append(a), manager_environment=manager):
            runtime = Path(work)
            pending = runtime / ".local/state/anykeys/pending.json"
            for sid, expected in (("7", 10), ("8", 17)):
                os.environ["ANYKEYS_LOGIN_START"] = str(starts[sid])
                os.environ["ANYKEYS_DEFER_LOGINS"] = json.dumps(sorted(starts.items(), reverse=sid == "8"))
                self.assertEqual(fn("ambiguous", sid, runtime), expected)
                if expected == 10:
                    before = SESSION["pending_record"](pending)
                self.assertEqual(SESSION["pending_record"](pending), before)
            self.assertEqual(len(calls), 1)
            del starts["7"]
            self.assertEqual(fn("login", "8", runtime), 0)
            self.assertEqual(fn("package", "8", runtime), 17)
            manager.assert_not_called()
            self.assertEqual(SESSION["pending_record"](pending), before)
            record = json.loads(before[2])
            self.assertFalse(SESSION["new_login"](record, login("8")))
            starts["8"] += 1
            self.assertTrue(SESSION["new_login"](record, login("8")))

    def test_package_login_snapshot(self):
        account = unittest.mock.Mock(pw_name="fixture", pw_gid=1101, pw_dir="/home/fixture")
        with patch("pwd.getpwuid", return_value=account), patch("os.getgrouplist", return_value=[1101]), \
                patch("subprocess.run") as run:
            ACTIVATE["launch"](1100, "2", False, 123, 100)
            args, kwargs = run.call_args
            self.assertEqual(args[0][-2:], ["package", "2"])
            self.assertEqual((kwargs["user"], kwargs["group"]), (1100, 1101))
            self.assertEqual(kwargs["env"]["ANYKEYS_LOGIN_START"], "123")
            group = [("2", 123), ("3", 456)]
            ACTIVATE["launch"](1100, "2", group, 123, 14)
            args, kwargs = run.call_args
            self.assertEqual(args[0][-2:], ["ambiguous", "2"])
            self.assertEqual(json.loads(kwargs["env"]["ANYKEYS_DEFER_LOGINS"]), [["2", 123], ["3", 456]])
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="123"):
            runtime = Path(work)
            pending = runtime / ".local/state/anykeys/pending.json"
            SESSION["write"](pending, dict(fake_login("1"), version="1.1.3"))
            manager = unittest.mock.Mock()
            changed = fake_login("2")
            with patch.dict(SESSION["activate"].__globals__, login_identity=lambda *a, **k: changed,
                            manager_environment=manager), patch("signal.alarm"):
                self.assertEqual(SESSION["dispatch"]("package", "2", runtime), 12)
                manager.assert_not_called()
                marker = json.loads(pending.read_text())
                self.assertEqual((marker["session"], marker["start"]), ("2", 123))
                self.assertTrue(SESSION["new_login"](marker, changed))

    def test_mapped_images(self):
        fn = SESSION["mappings"]
        line = "1-2 r-xp 0000 08:02 45 /usr/lib/anykeys/anykeys.so (deleted)"
        self.assertEqual(fn([line, line]), {"anykeys.so": [os.makedev(8, 2), 45]})
        with self.assertRaises(ValueError):
            fn([line.replace("/usr/lib", "/tmp").replace("anykeys.so", "anykeys-paste.so")])
        for bad in (line.replace("45", "46"), line.replace("/usr/lib", "/tmp")):
            with self.assertRaises(ValueError):
                fn([line, bad])

    def test_capture_and_lua(self):
        fn = SESSION["modules"]
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, XDG_CONFIG_HOME=work):
            proc = Path(work)
            generated = proc / "anykeys/capture.lua"
            generated.parent.mkdir()
            generated.write_text("fixture")
            (proc / "maps").write_text("1-2 r-xp 0000 08:02 45 /usr/lib/anykeys/anykeys.so (deleted)\n")
            cache = proc / "verified"
            key = f"anykeys.so:{os.makedev(8, 2)}:45"
            state = {"list": [{"name": "anykeys", "version": "1.1.2"}], "binds": []}
            expected = dict(active=True, leader=67, codes=[38, 39], revision=str(uuid.uuid4()))
            state["--lua-expected"] = expected
            def query(*args):
                if args[-1] == "--lua-expected":
                    self.assertEqual(args[0], "/usr/bin/anykeys-hyprland")
                    if state[args[-1]] is None:
                        return "{"
                    if state[args[-1]] == "failed":
                        raise sp.CalledProcessError(1, args)
                return json.dumps(state[args[-1]])
            previous = proc / "previous"
            with patch.dict(fn.__globals__, run=query, PREVIOUS=previous), patch.object(Path, "stat", autospec=True, side_effect=mock_stat(Path.stat)):
                images = {"anykeys.so": "new"}
                valid = SESSION["OLD"]["anykeys.so"]
                cache.write_text(json.dumps({key: valid}))
                with self.assertRaises(ValueError):
                    fn(proc, images, cache)
                record = key.replace(":", " ")
                previous.write_text(f"{record} unknown\n")
                with self.assertRaises(ValueError):
                    fn(proc, images, cache)
                previous.write_text(f"{record} {valid}\n")
                for sha in ("unknown", valid):
                    cache.write_text(json.dumps({key: sha}))
                    if sha == "unknown":
                        with self.assertRaises(ValueError):
                            fn(proc, images, cache)
                    else:
                        self.assertFalse(fn(proc, images, cache))
                state["binds"] = [{"submap": "anykeys-lua"}]
                with self.assertRaises(ValueError):
                    fn(proc, images, cache)
                state["list"] = []
                state["binds"] = []
                for name in ("anykeys.so", "anykeys-paste.so"):
                    (proc / "maps").write_text(f"1-2 r-xp 0000 08:02 45 /usr/lib/anykeys/{name} (deleted)\n")
                    images[name] = "new"
                    valid = SESSION["OLD"][name]
                    key = f"{name}:{os.makedev(8, 2)}:45"
                    record = key.replace(":", " ")
                    cache.write_text(json.dumps({key: valid}))
                    for evidence in ("", f"{record} {valid}\n{record} {'0'*64}\n"):
                        previous.write_text(evidence)
                        with self.assertRaises(ValueError):
                            fn(proc, images, cache)
                    previous.write_text(f"{record} {valid}\n")
                    cache.write_text(json.dumps({key: "conflict"}))
                    with self.assertRaises(ValueError):
                        fn(proc, images, cache)
                state["binds"] = [{"submap": "anykeys-lua"}]
                (proc / "maps").write_text("")
                marker = {"description": "AnyKeys Lua 1.1 " + expected["revision"]}
                mapped = {"submap": "anykeys-lua"}
                pair = [{"keycode": 67, "modmask": 0, "release": release} for release in (False, True)]
                for binds in ([{"description": "AnyKeys Lua 0"}], [mapped], [marker], [marker, mapped], [marker, mapped, pair[0]],
                              [marker, marker, mapped, *pair], [marker, *pair], [marker, mapped, *pair]):
                    state["binds"] = binds
                    for ready in (False, True):
                        with self.assertRaises(ValueError):
                            fn(proc, images, cache, ready=ready)
                inside = [dict(b, **mapped) for b in pair]
                state["binds"] = [marker, *pair, *inside]
                for code in (9, 39, 38):
                    state["binds"].append(dict(inside[0], keycode=code))
                    for ready in (False, True):
                        with self.assertRaises(ValueError):
                            fn(proc, images, cache, ready=ready)
                    state["binds"].append(dict(inside[1], keycode=code))
                state["binds"].append(dict(mapped, keycode=0))
                self.assertTrue(fn(proc, images, cache, ready=True))
                first = fn(proc, images, cache)
                generated.write_text("new numeric rules, same codes")
                self.assertNotEqual(first, fn(proc, images, cache, ready=True))
                full = state["binds"]
                for ready in (False, True):
                    for invalid in ([{"description": "AnyKeys Lua 1.1"}, *full[1:]],
                                    [{"description": "AnyKeys Lua 1.1 " + str(uuid.uuid4())}, *full[1:]],
                                    [b for b in full if b.get("keycode") != 38],
                                    [b for b in full if b.get("keycode") not in (38, 39)],
                                    [dict(b, keycode=68) if b.get("keycode") == 67 else b for b in full],
                                    full + [dict(b, keycode=40) for b in inside],
                                    full + [dict(b, keycode=38) for b in inside]):
                        state["binds"] = invalid
                        with self.assertRaises(ValueError):
                            fn(proc, images, cache, ready=ready)
                    state["binds"] = full
                    for bad in (None, "failed", {}, dict(expected, leader=68), dict(expected, codes=[38,38,39])):
                        state["--lua-expected"] = bad
                        with self.assertRaises((ValueError, sp.CalledProcessError)):
                            fn(proc, images, cache, ready=ready)
                    state["--lua-expected"] = dict(expected, active=False, codes=[])
                    state["binds"] = [marker]
                    self.assertTrue(fn(proc, images, cache, ready=ready))
                    state["--lua-expected"] = expected
                    state["binds"] = full
                state["binds"].extend(dict(b, keycode=68) for b in pair + inside)
                with self.assertRaises(ValueError):
                    fn(proc, images, cache, ready=True)

    def test_migration_plan(self):
        with tempfile.TemporaryDirectory() as work:
            unit = Path(work) / ".config/systemd/user/anykeys.service"
            unit.parent.mkdir(parents=True)
            unit.write_bytes((ARCH / unit.name).read_bytes())
            migrate = runpy.run_path(str(ARCH / "migrate-user"))["migrate"]
            with patch.dict(os.environ, HOME=work, XDG_CONFIG_HOME="", XDG_DATA_HOME=""), \
                    patch("subprocess.run") as command, patch("builtins.print") as output:
                with tempfile.TemporaryDirectory() as tree:
                    packaged = Path(tree) / "lib/systemd/user/anykeys.service"
                    packaged.parent.mkdir(parents=True)
                    packaged.write_bytes(unit.read_bytes())
                    with patch.dict(migrate.__globals__, USR=Path(tree)):
                        migrate(plan_only=True)
                        planned = json.loads(output.call_args.args[0])
                        self.assertEqual(list(planned), [str(unit)])
                        unit.write_text("changed")
                        with self.assertRaises(ValueError):
                            migrate.__globals__["apply"](planned, None, None)
                output.assert_called_once()
                command.assert_not_called()
                self.assertEqual(list(unit.parent.iterdir()), [unit])

    def test_login(self):
        new = SESSION["new_login"]
        current = dict(boot=str(uuid.uuid4()), session="7", start=123, uid=os.getuid())
        previous = dict(current, version="1.1.3", compositor=42)
        self.assertFalse(new(dict(previous, compositor=88), current))
        with self.assertRaises(ValueError):
            new(previous, dict(current, compositor=88))
        for changes, answer in [({}, False), ({"session": "8"}, True),
                                ({"boot": str(uuid.uuid4())}, True), ({"start": 567}, True)]:
            self.assertEqual(new(previous, current | changes), answer)
        with self.assertRaises(ValueError):
            new(dict(version="1.1.3", session="7"), current)
        fn = SESSION["activate"]
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work), patch.dict(
                fn.__globals__, login_identity=lambda *a, **k: current, run=unittest.mock.Mock(side_effect=AssertionError)):
            path = Path(work) / ".local/state/anykeys/pending.json"
            SESSION["write"](path, previous)
            initial = SESSION["pending_record"](path)
            for mode, code in [("package", 17), ("login", 0), ("package", 17)]:
                self.assertEqual(fn(mode, "7", Path(work)), code)
                self.assertEqual(SESSION["pending_record"](path), initial)
            path.write_text("{")
            self.assertNotEqual(fn("login", "7", Path(work)), 0)
            self.assertEqual(path.read_text(), "{")

    def test_group(self):
        service = SESSION["service"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            group = root / "tray"
            group.mkdir()
            (group / "cgroup.procs").write_text("123")
            child = group / "nested"
            child.mkdir()
            (child / "cgroup.procs").write_text("124")
            info = ("MainPID=123\nControlGroup=/tray\nActiveState=active\nDropInPaths=\n"
                    "FragmentPath=/usr/lib/systemd/user/anykeys-tray.service")
            with patch.dict(service.__globals__, GROUPS=root, PROC=root, system=lambda *_: info):
                for comm in ("exe", "custom", "anykeys"):
                    (root / "124").mkdir(exist_ok=True)
                    (root / "124/comm").write_text(comm)
                    with self.assertRaises(ValueError):
                        service("anykeys-tray.service")
                (child / "cgroup.procs").write_text("")
                with self.assertRaises(FileNotFoundError):
                    service("anykeys-tray.service")

    def test_replaced_process_image(self):
        processes = SESSION["processes"]
        unit = "anykeys-tray.service"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            proc = root / "123"
            proc.mkdir()
            binary = root / "anykeys"
            binary.write_bytes(b"old")
            exe = proc / "exe"
            exe.hardlink_to(binary)
            replacement = root / "replacement"
            replacement.write_bytes(b"new")
            replacement.replace(binary)
            self.assertNotEqual(SESSION["file_id"](exe), SESSION["file_id"](binary))
            self.assertNotEqual(SESSION["digest"](exe), SESSION["digest"](binary))
            (proc / "cmdline").write_bytes(os.fsencode(binary) + b"\0")
            (proc / "cgroup").write_text("0::/tray")
            (proc / "environ").write_bytes(b"")
            (proc / "stat").write_text("123 (tray) " + "0 " * 19 + "42")
            info = ("MainPID=123\nControlGroup=/tray\nActiveState=active\nDropInPaths=\n"
                    "FragmentPath=/usr/lib/systemd/user/" + unit)
            with patch.dict(processes.__globals__, PROC=root, UNITS={unit: binary}, KEYS=[],
                            OLD={binary.name: hashlib.sha256(b"old").hexdigest()},
                            system=lambda *_: info, members=lambda _: {123}, tray_owner=lambda: 123), \
                    patch("os.readlink", return_value=str(binary) + " (deleted)"):
                states, actions = processes()
                self.assertEqual(actions, states)
                self.assertEqual(states[unit]["start"], 42)
                self.assertEqual(states[unit]["image"], [exe.stat().st_dev, exe.stat().st_ino])
                with self.assertRaises(ValueError):
                    processes(ready=True)
                with patch.dict(processes.__globals__, started=unittest.mock.Mock(side_effect=[42, 43])):
                    with self.assertRaises(ValueError):
                        processes()
                exe.write_bytes(b"unknown")
                with self.assertRaises(ValueError):
                    processes()

    def test_socket(self):
        owned = SESSION["channel_owned"]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(owned.__globals__, PROC=Path(tmp)), \
                patch.object(Path, "is_socket", return_value=True):
            path = Path(tmp) / "channel"
            path.touch()
            net = Path(tmp) / "net/unix"
            net.parent.mkdir()
            net.write_text(f"0 1 2 3 4 5 77 {path}")
            fd = Path(tmp) / "123/fd/5"
            fd.parent.mkdir(parents=True)
            fd.symlink_to("socket:[77]")
            self.assertTrue(owned(path, 123))
            net.write_text(f"0 1 2 3 4 5 88 {path}")
            self.assertFalse(owned(path, 123))

    def test_service_rollback(self):
        login = fake_login("7")
        switch = SESSION["switch"]
        actions = {unit: {"pid": 0} for unit in SESSION["UNITS"]}
        for fail in ("import-environment", *actions, "verification"):
            events = []
            touched = set()
            def service(unit, **kwargs):
                return {"pid": 0, "state": "failed"} if unit in touched else actions[unit]
            def system(action, *args):
                events.append((action, *args))
                if action == "start":
                    touched.add(args[0])
                if action == fail or (action == "start" and args[0] == fail):
                    raise TimeoutError()
            with tempfile.TemporaryDirectory() as work, patch.dict(
                    SESSION["activate"].__globals__, system=system, service=service,
                    read_manager_environment=lambda: {"WAYLAND_DISPLAY": "old"},
                    login_identity=lambda *_: login, processes=lambda: ({}, actions),
                    MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}), patch("signal.alarm"):
                runtime = Path(work)
                with self.assertRaises(TimeoutError), switch(runtime, login, actions, {},
                                                            {"WAYLAND_DISPLAY": "old"}, SESSION["KEYS"][:2]):
                    raise TimeoutError()
                self.assertEqual([u for op, u, *_ in events if op == "stop" and len(u)],
                                 list(reversed([u for op, u, *_ in events if op == "start"])))
                self.assertIn(("set-environment", "WAYLAND_DISPLAY=old"), events)
                self.assertIn(("unset-environment", "HYPRLAND_INSTANCE_SIGNATURE"), events)
                self.assertEqual(json.loads((runtime / "anykeys-transaction.json").read_text())["step"], "restored")

    def test_rollback_environment_failure(self):
        login = fake_login("7")
        actions = {unit: {"pid": 0} for unit in SESSION["UNITS"]}
        first = next(iter(actions))
        for failure in ("set-environment", "unset-environment"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as work:
                runtime = Path(work)
                journal = runtime / "anykeys-transaction.json"
                events = []
                restore = unittest.mock.Mock(return_value=None)

                def system(op, *args):
                    events.append(op)
                    if op == "start" or op == failure:
                        raise TimeoutError(op)

                with patch.dict(SESSION["recover"].__globals__, system=system, restore=restore,
                                read_manager_environment=lambda: {"WAYLAND_DISPLAY": "old"},
                                service=actions.get, login_identity=lambda sid: login,
                                processes=lambda: ({}, actions),
                                MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}):
                    with self.assertRaises((TimeoutError, ValueError)), SESSION["switch"](
                            runtime, login, actions, {}, {"WAYLAND_DISPLAY": "old"}, SESSION["KEYS"][:2]):
                        self.fail("unexpected second start")
                    self.assertEqual(events[-1], failure)
                    restore.assert_not_called()
                    state = json.loads(journal.read_text())
                    self.assertTrue(state["imported"])
                    self.assertEqual(state["attempts"], [first])
                    self.assertFalse(state.get("completed"))
                    self.assertNotEqual(state["step"], "restored")
                    with patch.dict(SESSION["recover"].__globals__, system=lambda op, *args: events.append(op),
                                    read_manager_environment=lambda: {"WAYLAND_DISPLAY": "new"}):
                        with self.assertRaises(ValueError):
                            SESSION["recover"](runtime, login)
                        restore.assert_not_called()
                        self.assertTrue(json.loads(journal.read_text())["imported"])
                    with patch.dict(SESSION["recover"].__globals__, system=lambda op, *args: events.append(op)):
                        SESSION["recover"](runtime, login)
                    self.assertEqual(events[-2:], ["set-environment", "unset-environment"])
                    restore.assert_called_once()
                    self.assertEqual(restore.call_args.args[1], first)
                    self.assertEqual(json.loads(journal.read_text())["step"], "restored")

    def test_rollback_login_change(self):
        switch = SESSION["switch"]
        actions = {unit: {"pid": 0} for unit in SESSION["UNITS"]}
        first = next(iter(actions))
        login = fake_login("7")
        for case in ("changed", "multiple", "offline", "same", "between"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                runtime = Path(work)
                events = []
                restore = unittest.mock.Mock(return_value=None)

                def lookup(sid):
                    if "start" in events:
                        if case == "changed" or (case == "between" and "set-environment" in events):
                            return dict(login, start=2)
                        if case == "multiple":
                            raise ValueError("two graphical sessions")
                        if case == "offline":
                            raise TimeoutError()
                    return login

                def system(op, *args):
                    events.append(op)
                    if op == "start" and case in ("same", "between"):
                        raise TimeoutError()

                with patch.dict(SESSION["recover"].__globals__, system=system, restore=restore,
                                read_manager_environment=lambda: {"WAYLAND_DISPLAY": "old"},
                                service=actions.get, login_identity=lookup, processes=lambda: ({}, actions),
                                MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}):
                    expected = TimeoutError if case == "same" else SESSION["LoginChanged"]
                    with self.assertRaises(expected), switch(runtime, login, actions, {},
                            {"WAYLAND_DISPLAY": "old"}, SESSION["KEYS"][:2]):
                        self.fail("unexpected second start")
                    journal = runtime / "anykeys-transaction.json"
                    state = json.loads(journal.read_text())
                    owner = runtime / state["id"] / ".recovery"
                    if case != "same":
                        self.assertEqual(events, ["import-environment", "start"] +
                                         (["set-environment"] if case == "between" else []))
                        restore.assert_not_called()
                        self.assertEqual(state["attempts"], [first])
                        self.assertTrue(state["imported"])
                        before = [SESSION["pending_record"](p) for p in (owner, journal)]
                        with self.assertRaises(SESSION["LoginChanged"]):
                            SESSION["recover"](runtime, login)
                        self.assertEqual(before, [SESSION["pending_record"](p) for p in (owner, journal)])
                        with patch.dict(SESSION["recover"].__globals__, login_identity=lambda sid: login):
                            SESSION["recover"](runtime, login)
                    restore.assert_called_once()
                    self.assertEqual(restore.call_args.args[1], first)
                    self.assertEqual(events[-2:], ["set-environment", "unset-environment"])
                    self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                    self.assertFalse(owner.exists())

    def test_prepared_displaced(self):
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            journal = runtime / "anykeys-transaction.json"
            login = fake_login("2")
            SESSION["write"](journal, dict(format=1, id=str(uuid.uuid4()), login=login,
                                           attempts=[], step="restored"))
            record = SESSION["pending_record"]
            original = record(journal)

            def crash(src, dst, *args):
                SESSION["move_saved"](src, dst, *args)
                if src == journal:
                    os._exit(73)

            child = os.fork()
            if not child:
                try:
                    with patch.dict(SESSION["move_saved"].__globals__, move_saved=crash), SESSION["switch"](runtime, login, {}, {}, {}, []):
                        pass
                finally:
                    os._exit(1)
            self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
            self.assertFalse(journal.exists())
            saved = working(journal) / "saved"
            self.assertEqual(record(saved)[::2], original[::2])
            for expected in ("untouched", None):
                self.assertEqual(SESSION["recover"](runtime, login), expected)
                self.assertEqual(record(journal)[::2], original[::2])
                self.assertEqual(working(journal, completed=True), saved.parent)
                self.assertIsNone(SESSION["owner_record"](runtime))

    def test_private_publication(self):
        record = SESSION["pending_record"]
        checkpoint = SESSION["checkpoint"]
        for operation in ("checkpoint", "rollback", "remove-active"):
            for race in ("before", "move", "rename", "linked", "full", "crash-moved", "crash-linked"):
                with self.subTest(operation=operation, race=race), tempfile.TemporaryDirectory() as work:
                    runtime = Path(work)
                    journal = runtime / "anykeys-transaction.json"
                    active = runtime / "anykeys-active.json"
                    login = fake_login("2")
                    unit = "anykeys.service"
                    image = runtime / "42/exe"
                    image.parent.mkdir()
                    binary = runtime / SESSION["UNITS"][unit].name
                    binary.write_bytes(b"old")
                    image.symlink_to(binary)
                    if operation == "remove-active":
                        SESSION["write"](active, {"transaction": "previous"})
                    active_before = record(active)
                    transactions = []

                    def prepared(path, tx, step):
                        checkpoint(path, tx, step)
                        self.assertEqual(step, "prepared")
                        transactions.append(tx)
                        raise KeyboardInterrupt

                    with patch.dict(checkpoint.__globals__, checkpoint=prepared, PROC=runtime, UNITS={unit: binary}), \
                            self.assertRaises(KeyboardInterrupt), \
                            SESSION["switch"](runtime, login, {unit: {"pid": 42}}, {}, {}, []):
                        self.fail()
                    tx, = transactions
                    tx.preparing = None
                    owner = tx.private
                    before = record(journal)
                    resources = {p: record(p) for p in owner.parent.iterdir() if p != owner}
                    self.assertEqual(len(resources), 2)
                    foreign = []
                    link = os.link

                    def swap():
                        owner.rename(owner.with_suffix(".original"))
                        owner.write_bytes(owner.with_suffix(".original").read_bytes())
                        foreign.append((SESSION["file_id"](owner), record(owner)[2]))
                        self.assertNotEqual(foreign[0][0], SESSION["file_id"](owner.with_suffix(".original")))

                    def move(path, saved, *args):
                        if path == owner and race == "move":
                            swap()
                        SESSION["move_saved"](path, saved, *args)
                        if path == owner and race == "crash-moved":
                            os._exit(73)

                    def rename(parent, name, dst, target=None):
                        if name == owner.name and dst == "saved" and race == "rename":
                            swap()
                        SESSION["move_exclusive"](parent, name, dst, target)

                    def publish(src, dst, **kwargs):
                        if link_destination(dst, kwargs) == owner and race == "full" and Path(os.readlink(src)).name != "saved":
                            raise OSError(28, "private full")
                        link(src, dst, **kwargs)
                        if link_destination(dst, kwargs) == owner:
                            if race == "linked":
                                swap()
                            if race == "crash-linked":
                                os._exit(73)

                    def attempt():
                        if race == "before":
                            swap()
                        with patch.dict(checkpoint.__globals__, move_saved=move, move_exclusive=rename), patch("os.link", publish):
                            if operation == "checkpoint":
                                checkpoint(journal, tx, "restored")
                            elif operation == "remove-active":
                                publication = SESSION["rollback_publication"](tx, {}, active_before)
                                SESSION["publish_record"](active, publication, None)
                            else:
                                SESSION["write"](active, SESSION["rollback_publication"](tx, {"id": tx["id"]}, None))

                    if race == "full":
                        with self.assertRaisesRegex(OSError, "private full") as error:
                            attempt()
                        self.assertEqual(error.exception.errno, 28)
                        self.assertEqual(record(owner), tx.owner)
                        self.assertEqual(record(journal), before)
                        self.assertEqual(SESSION["recover"](runtime, login), "untouched")
                        self.assertIsNone(SESSION["recover"](runtime, login))
                        continue
                    if race.startswith("crash-"):
                        child = os.fork()
                        if not child:
                            try:
                                attempt()
                            finally:
                                os._exit(74)
                        self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
                        self.assertEqual(record(journal), before)
                        self.assertEqual(SESSION["owner_record"](runtime), owner)
                        self.assertEqual(SESSION["recover"](runtime, login), "untouched")
                        self.assertIsNone(SESSION["recover"](runtime, login))
                        self.assertIsNone(SESSION["owner_record"](runtime))
                        continue
                    with self.assertRaises(ValueError):
                        attempt()
                    replacement, = foreign
                    for _ in range(2):
                        with self.assertRaises(ValueError):
                            SESSION["recover"](runtime, login)
                        self.assertEqual((SESSION["file_id"](owner), record(owner)[2]), replacement)
                        self.assertEqual({p: record(p) for p in resources}, resources)
                        self.assertEqual(record(journal), before)
                        self.assertEqual(record(active), active_before)

    def test_persistent_journal_failure(self):
        switch = SESSION["switch"]
        recover = SESSION["recover"]
        damaged = ("lost-owner", "downgrade", "lost-public", "lost-both", "published-copy", "published-stage",
                   "published-directory", "published-override", "published-owner", "owner-no-id",
                   "owner-downgrade", "owner-version", "owner-bool", "late-restored",
                   "stage-link", "unregistered-saved", "unregistered-retired",
                   "owner-previous-legacy", "owner-previous-v1", "owner-previous-v2",
                   "owner-moving-v2", "owner-moved-v2", "owner-moving-v3", "owner-open-moving-v2",
                   "owner-open-lost-moving-v2", "owner-open-pin-moving-v2", "owner-incomplete",
                   "downgrade-lost-generation")
        private_writes = ("private-fsync", "private-full", "private-intent", "private-folder",
                          "private-folder-retired", "private-opening")
        historical = ("legacy", "v1", "v2")
        published_cases = ("published", "mkdir-swap-published", "restore-write", "full-after-link",
                           *private_writes, *historical, *damaged)
        boundaries = ("before", "prior", *published_cases)
        displaced_cases = ("saved", "saved-progress", "saved-staged", "saved-copy", "saved-uuid",
                           "saved-attempts", "saved-missing", "saved-owner", "saved-sha", "saved-override")
        substitutions = ("replace-copy", "replace-stage", "same-copy", "same-stage", "link-copy",
                         "link-stage", "edit-copy", "edit-stage", "directory", "read-copy")
        crashes = ("retire-crash", "retire-foreign")
        races = (*crashes, "recover-copy", "recover-stage", "recover-private")
        disputed = (*races, *substitutions, "mkdir-swap", "late-copy", "late-stage", "isolate", "probe", "private", "temporary", "claim", "unreadable")
        for failure in (*boundaries, *disputed, "budget", *displaced_cases, "copy-inode", "foreign-first", "foreign-both", "foreign-partial", "exit", "command", "copy1", "copy2", "prepare", "prepared", "switching", "first", "both", "runtime",
                        "restoring", "environment restored", "restored", "conflict", "inode", "active"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as work:
                runtime = Path(work)
                journal = runtime / "anykeys-transaction.json"
                login = fake_login("2")
                units = {u: runtime / path.name for u, path in SESSION["UNITS"].items()}
                live, old = {}, {}
                proc_root = runtime / "proc"
                proc_root.mkdir()
                migration = SESSION["MIGRATION"]
                candidate = runtime / "autostart/anykeys.desktop"
                candidate.parent.mkdir()
                candidate.write_text((ARCH / "anykeys-autostart.desktop").read_text().replace("/usr/bin/", ""))
                image = migration["identity"](candidate)
                display = dict(zip(SESSION["KEYS"][:2], ("test-instance", "wayland-7")))

                def spawn(pid, source, scope, args=b""):
                    proc = proc_root / str(pid)
                    proc.mkdir()
                    (proc / "exe").symlink_to(source)
                    (proc / "stat").write_text(f"{pid} (arbitrary comm) " + "0 " * 19 + str(pid + 10))
                    (proc / "cmdline").write_bytes(os.fsencode(str(source).removesuffix(" (deleted)")) + b"\0" + args)
                    (proc / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in display.items()))
                    (proc / "cgroup").write_text("0::/" + scope)
                    (runtime / scope).mkdir(exist_ok=True)
                    (runtime / scope / "cgroup.procs").write_text(str(pid))
                    return proc

                for pid, (unit, binary) in enumerate(units.items(), 42):
                    binary.write_bytes(b"new")
                    source = Path(str(binary) + " (deleted)")
                    source.write_bytes(b"old")
                    old[binary.name] = SESSION["digest"](source)
                    spawn(pid, source, unit)
                    live[unit] = pid
                group = runtime / "anykeys-tray.service"
                (group / "cgroup.events").write_text("frozen 1")
                editor = spawn(84, units["anykeys-tray.service"], "editor.scope", b"--settings\0")
                (editor / "status").write_text("PPid:\t1\n")
                (editor / "draft").write_text("unsaved")
                def editor_snapshot():
                    pid, = SESSION["members"]("/editor.scope")
                    proc = proc_root / str(pid)
                    return (pid, SESSION["started"](proc), migration["identity"]((proc / "exe").resolve()),
                            (proc / "status").read_text(), (proc / "cgroup").read_text(),
                            (proc / "cmdline").read_bytes(), (proc / "draft").read_text())
                events, failed, operations = [], [], []
                environment = {"XDG_CONFIG_HOME": "old"}
                def system(op, *args):
                    operations.append(op)
                    if op == "show" and "--all" in args:
                        unit = args[0]
                        override = SESSION["override_path"](runtime, unit)
                        return (f"MainPID={live[unit]}\nFragmentPath=/usr/lib/systemd/user/{unit}\n"
                                f"DropInPaths={override if override.exists() else ''}\nActiveState=active\nControlGroup=/{unit}")
                    if op == "show":
                        return "frozen" if (group / "freeze").exists() and len(events) == 1 else "running"
                    if op == "freeze":
                        (group / "freeze").touch()
                    if op == "import-environment":
                        environment["XDG_CONFIG_HOME"] = "new"
                    if op == "set-environment":
                        environment.update(item.split("=", 1) for item in args)
                    if op != "restart":
                        return
                    unit, = args
                    if unit == "anykeys-tray.service":
                        (group / "cgroup.events").write_text("frozen 0")
                    override = SESSION["override_path"](runtime, unit)
                    if override.exists():
                        source = Path(override.read_text().split("ExecStart=")[-1].strip())
                        events.append("restore " + unit)
                    else:
                        source = units[unit]
                        events.append(unit)
                    pid = 100 + len(events)
                    self.assertEqual(SESSION["members"]("/" + unit), {live[unit]})
                    child = spawn(pid, source, unit)
                    with (child / "environ").open("ab") as out:
                        out.write(b"\0XDG_CONFIG_HOME=" + environment["XDG_CONFIG_HOME"].encode())
                    live[unit] = pid
                    if failure.startswith("foreign-") and len(events) == (1 if failure == "foreign-first" else 2):
                        foreign = json.loads(journal.read_text())
                        foreign["id"] = str(uuid.uuid4())
                        SESSION["write"](journal, foreign)
                        captured.append(SESSION["pending_record"](journal))
                    if failure == "exit" and len(events) == 2:
                        raise sp.CalledProcessError(1, ["/usr/bin/systemctl", "--user", op, unit])
                    if failure == "command" and len(events) == 2:
                        raise sp.TimeoutExpired(["/usr/bin/systemctl", "--user", op, unit], 3)
                def write(path, data):
                    if path.name == "anykeys-active.json":
                        raise OSError(28, "active full")
                    step = data["step"]
                    if step == "moved":
                        self.assertFalse(candidate.exists())
                        self.assertEqual(migration["identity"](Path(data["moves"][0][1])), image)
                    if failure == "runtime":
                        return SESSION["write"](path, data)
                    if (failure == step or (failure == "switching" and step.startswith("switching "))
                            or (failure == "restoring" and step.startswith("restoring "))
                            or (failure == "first" and events)
                            or (failure == "both" and len(events) >= 2)):
                        failed.append(step)
                        raise OSError(28, "ENOSPC")
                    SESSION["write"](path, data)
                def prepare(*args):
                    if failure == "prepare":
                        raise OSError(28, "ENOSPC")
                    return SESSION["prepare_override"](*args)
                def temporary(*args, **kwargs):
                    if len(events) >= 2:
                        failed.append("runtime full")
                        raise OSError(28, "runtime full")
                    return create(*args, **kwargs)
                create = tempfile.NamedTemporaryFile
                with patch.dict(recover.__globals__, PROC=proc_root, GROUPS=runtime, UNITS=units, OLD=old,
                                read_manager_environment=lambda: environment,
                                login_identity=lambda sid: login, system=system,
                                tray_owner=lambda: live["anykeys-tray.service"]), patch.dict(os.environ, display), \
                        patch.dict(migration["plan"].__globals__, candidates=lambda: (candidate,)):
                    plan = migration["plan"]()
                    self.assertEqual(plan, {str(candidate): image})
                    editor_before = editor_snapshot()
                    _, actions = SESSION["processes"]()
                    self.assertEqual(set(actions), set(units))
                    real_link = os.link
                    captured = []
                    if failure == "prior":
                        SESSION["write"](journal, dict(id=str(uuid.uuid4()), step="committed"))
                    previous = SESSION["pending_record"](journal)
                    protected = {}
                    def snapshot(path):
                        info = path.lstat()
                        data = (os.readlink(path) if path.is_symlink() else
                                None if path.is_dir() else path.read_bytes())
                        return info.st_dev, info.st_ino, data

                    if failure in disputed or failure in damaged:
                        active = runtime / "anykeys-active.json"
                        SESSION["write"](active, {"transaction": str(uuid.uuid4())})
                        active_before = SESSION["pending_record"](active)
                        pending = runtime / ".local/state/anykeys/pending.json"
                        SESSION["write"](pending, dict(login, version="1.1.3"))
                        pending_before = SESSION["pending_record"](pending)

                    real_mkdir = os.mkdir
                    def swap_directory(name, mode=0o777, *, dir_fd=None):
                        real_mkdir(name, mode, dir_fd=dir_fd)
                        if failure in ("mkdir-swap", "mkdir-swap-published") and dir_fd is not None and not protected:
                            folder = runtime / name
                            saved = folder.with_suffix(".original")
                            folder.rename(saved)
                            real_mkdir(name, mode, dir_fd=dir_fd)
                            for path in (folder, saved):
                                protected[path] = snapshot(path)

                    def replace_resource(path):
                        saved = path.with_name(path.name + ".saved")
                        if failure.startswith("edit-"):
                            path.chmod(0o600)
                            path.write_bytes(b"edited")
                        elif failure != "read-copy":
                            path.rename(saved)
                            if failure == "directory":
                                path.mkdir()
                                (path / "foreign").write_bytes(b"foreign")
                                protected[path / "foreign"] = snapshot(path / "foreign")
                            elif failure.startswith("link-"):
                                path.symlink_to(saved)
                            else:
                                path.write_bytes(saved.read_bytes() if failure.startswith("same-") else b"foreign")
                            protected[saved] = snapshot(saved)
                        protected[path] = snapshot(path)

                    def publish(src, dst, **kwargs):
                        if failure.startswith("owner-open-") and dst == ".anykeys-retired-gen-anykeys-transaction.json-1-result":
                            raise OSError(28, "prepared result")
                        if failure == "probe" and kwargs and dst.startswith("."):
                            real_link(src, dst, **kwargs)
                            probe = Path(os.readlink(f"/proc/self/fd/{kwargs['dst_dir_fd']}")) / dst
                            replace_resource(probe)
                            raise OSError(28, "ENOSPC")
                        if link_destination(dst, kwargs) == journal and failure in (*races, "temporary", "claim", "unreadable"):
                            if failure == "temporary":
                                replace_resource(Path(os.readlink(src)))
                            elif failure in (*races, "unreadable"):
                                failed.append("read")
                            raise OSError(28, "ENOSPC")
                        if link_destination(dst, kwargs) == journal and failure in boundaries and not captured:
                            data = json.loads(Path(src).read_text())
                            self.assertEqual(data["step"], "prepared")
                            captured.append(data)
                            if failure in published_cases:
                                real_link(src, dst, **kwargs)
                            if failure == "full-after-link":
                                raise OSError(28, "ENOSPC")
                            raise TimeoutError("publication interrupted")
                        return real_link(src, dst, **kwargs)
                    copy = SESSION["shutil"].copyfileobj
                    copied = []
                    def copy_image(src, dst):
                        copied.append(dst.name)
                        if len(copied) == 2 and failure in ("isolate", "late-copy", "late-stage"):
                            raise OSError(28, "ENOSPC")
                        if len(copied) == 2 and failure in substitutions:
                            first = Path(copied[0])
                            replace_resource(first.parent if failure == "directory" else
                                             first.parent / next(iter(units)) if failure.endswith("-stage") else first)
                            raise OSError(28, "ENOSPC")
                        if failure == "mkdir-swap" or failure == "copy" + str(len(copied)):
                            raise OSError(28, "ENOSPC")
                        copy(src, dst)
                    def interrupt_progress(path, data):
                        if (failure == "saved-progress" and data["state"]["step"] == "restored anykeys-tray.service"
                                and not failed):
                            failed.append("private checkpoint")
                            raise KeyboardInterrupt
                        if failure == "foreign-partial" and data["state"]["step"] == "restoring anykeys.service":
                            raise KeyboardInterrupt("interrupted rollback")
                        SESSION["write"](path, data)
                        if failure in ("private", "claim"):
                            if failure == "private":
                                replace_resource(path)
                            else:
                                claim = runtime / ".anykeys-transaction.json.claim"
                                claim.mkdir()
                                protected[claim] = snapshot(claim)
                            raise OSError(28, "ENOSPC")

                    def isolate(parent, name, destination, target=None):
                        if failure == "isolate" and copied and name == Path(copied[0]).name and not protected:
                            replace_resource(Path(copied[0]))
                        SESSION["move_exclusive"](parent, name, destination, target)

                    verify = SESSION["Created"].verify
                    def late_replace(item, name=None):
                        verify(item, name)
                        if name and len(copied) == 2 and not protected and failure in ("late-copy", "late-stage"):
                            first = Path(copied[0])
                            target = first if failure == "late-copy" else first.parent / next(iter(units))
                            if item.path == target:
                                # Last verified name, immediately before the former unlink.
                                replace_resource(target.with_name(name))

                    def read_record(path):
                        if failure in (*races, "unreadable") and failed and path == journal:
                            raise OSError(5, "journal read")
                        return SESSION["pending_record"](path)

                    file_digest = hashlib.file_digest
                    def read_image(stream, *args, **kwargs):
                        if failure == "read-copy" and protected:
                            raise OSError(5, "image read")
                        return file_digest(stream, *args, **kwargs)

                    def interrupted(runtime, identity, tx):
                        # Leave the private state of the last started unit intact.
                        raise OSError("interrupted before rollback")

                    recovery = interrupted if failure in displaced_cases else SESSION["bounded_recovery"]
                    apply = unittest.mock.Mock(wraps=migration["apply"])
                    with patch.object(os, "mkdir", swap_directory), patch.dict(migration, apply=apply), \
                        patch.object(os, "link", publish), patch("shutil.copyfileobj", copy_image), \
                        patch.object(hashlib, "file_digest", read_image), patch.object(SESSION["Created"], "verify", late_replace), \
                        patch.dict(recover.__globals__, write=write, pending_record=read_record,
                                    DEADLINE=0 if failure == "budget" else None, move_exclusive=isolate,
                                    prepare_override=prepare, _write_private=interrupt_progress, bounded_recovery=recovery), \
                        patch.object(tempfile, "NamedTemporaryFile",
                                    temporary if failure == "runtime" else create), \
                            self.assertRaises((ValueError, OSError, sp.TimeoutExpired, sp.CalledProcessError)) as caught:
                        with switch(runtime, login, actions, plan, environment, ["XDG_CONFIG_HOME"]) as tx:
                            if failure == "active":
                                write(runtime / "anykeys-active.json", {"transaction": tx["id"]})
                            if failure == "copy-inode":
                                override = runtime / tx["id"] / "anykeys"
                                displaced = override.with_suffix(".saved")
                                override.rename(displaced)
                                override.write_bytes(displaced.read_bytes())
                                override.chmod(0o500)
                            if failure == "inode":
                                unit = "anykeys-tray.service"
                                override = runtime / tx["id"] / unit
                                override.rename(override.with_suffix(".saved"))
                                override.write_text(SESSION["override_content"](runtime / tx["id"] / "anykeys"))
                            if failure == "conflict":
                                unit = "anykeys-tray.service"
                                override = SESSION["override_path"](runtime, unit)
                                override.write_text(SESSION["override_content"](runtime / tx["id"] / "anykeys"))
                            raise ValueError("readiness")
                    if failure in (*boundaries, *disputed, "budget", "copy1", "copy2", "prepare", "prepared"):
                        def untouched():
                            apply.assert_not_called()
                            self.assertFalse({"freeze", "restart", "import-environment"}.intersection(operations))
                            if failure in disputed or failure in damaged:
                                self.assertEqual(SESSION["pending_record"](active), active_before)
                                self.assertEqual(SESSION["pending_record"](pending), pending_before)
                            self.assertFalse(events or (group / "freeze").exists())
                            self.assertEqual(environment, {"XDG_CONFIG_HOME": "old"})
                            self.assertEqual(editor_snapshot(), editor_before)
                            self.assertEqual(migration["identity"](candidate), image)
                        untouched()
                        folder = Path(copied[0]).parent
                        if failure in disputed:
                            self.assertEqual(caught.exception.errno, 28)
                            self.assertEqual(SESSION["pending_record"](journal), previous)
                            if failure == "mkdir-swap":
                                self.assertEqual(len(copied), 1)
                                self.assertIn(folder, protected)
                                self.assertEqual({p: snapshot(p) for p in protected}, protected)
                            if failure in crashes:
                                remove = SESSION["Created"].remove
                                def stop(item):
                                    remove(item)
                                    if item.path.parent == folder and item.path.name != ".recovery":
                                        os._exit(73)

                                def child(crash):
                                    pid = os.fork()
                                    if pid == 0:
                                        try:
                                            with patch.object(SESSION["Created"], "remove", stop if crash else remove), \
                                                    patch.dict(recover.__globals__, system=lambda *a: os._exit(74)), \
                                                    patch.dict(migration, apply=lambda *a: os._exit(75)):
                                                result = recover(runtime, login)
                                        except (ValueError, OSError):
                                            os._exit(76)
                                        except BaseException:
                                            os._exit(77)
                                        os._exit(0 if result == "untouched" else 1 if result is None else 78)
                                    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

                                self.assertEqual(child(True), 73)
                                isolated, = folder.glob(".anykeys-retired-*")
                                if failure == "retire-foreign":
                                    replace_resource(isolated)
                                    expected = [76, 76]
                                else:
                                    expected = [0, 1]
                                self.assertEqual([child(False), child(False)], expected)
                                self.assertEqual((folder / ".recovery").exists(), bool(protected))
                                self.assertEqual({p: snapshot(p) for p in protected}, protected)
                                self.assertEqual(SESSION["pending_record"](journal), previous)
                                untouched()
                                continue
                            if failure in races:
                                target = {"recover-copy": Path(copied[0]),
                                          "recover-stage": folder / next(iter(units)),
                                          "recover-private": folder / ".recovery"}[failure]
                                def race(parent, name, destination):
                                    if name == target.name and not protected:
                                        replace_resource(target)
                                    SESSION["move_exclusive"](parent, name, destination)
                                with patch.dict(recover.__globals__, move_exclusive=race):
                                    for _ in range(2):
                                        with self.assertRaises((ValueError, OSError)):
                                            recover(runtime, login)
                                        self.assertIn(target, protected)
                                        self.assertEqual({p: snapshot(p) for p in protected}, protected)
                                        self.assertEqual(SESSION["pending_record"](journal), previous)
                                        self.assertEqual(SESSION["owner_record"](runtime), folder / ".recovery")
                                        untouched()
                            if failure in ("claim", "unreadable"):
                                self.assertEqual(len(list(folder.iterdir())), 5)
                            if failure != "unreadable":
                                self.assertTrue(protected)
                            for _ in range(2):
                                with patch("shutil.copyfileobj", side_effect=OSError(28, "ENOSPC")), \
                                        self.assertRaises((OSError, ValueError)), \
                                        switch(runtime, login, actions, plan, environment, ["XDG_CONFIG_HOME"]):
                                    self.fail("unexpected switch")
                                self.assertEqual({p: snapshot(p) for p in protected}, protected)
                                untouched()
                            continue
                        if failure == "budget":
                            self.assertIsInstance(caught.exception, SESSION["SwitchBudgetExpired"])
                        if failure == "full-after-link":
                            self.assertEqual(caught.exception.errno, 28)
                            self.assertEqual(len(captured), 1)
                        elif failure in boundaries:
                            self.assertIsInstance(caught.exception, SESSION["SwitchBudgetExpired"])
                            self.assertEqual(len(captured), 1)
                        if failure not in published_cases:
                            self.assertEqual(SESSION["fingerprint"](SESSION["pending_record"](journal)),
                                             SESSION["fingerprint"](previous))
                            self.assertTrue(folder.is_dir())
                            self.assertTrue(all(p.name.startswith(".anykeys-retired-")
                                                for p in folder.iterdir()))
                            continue
                        saved = json.loads(journal.read_text())
                        self.assertEqual(saved, captured[0])
                        self.assertEqual(saved["id"], folder.name)
                        self.assertEqual(saved["moves"], [])
                        for unit, binary in units.items():
                            target = folder / binary.name
                            self.assertEqual(SESSION["file_id"](target), saved["copies"][unit])
                            self.assertEqual(SESSION["digest"](target), old[binary.name])
                            self.assertTrue(SESSION["owned_override"](folder / unit, target, saved["staged"][unit]))
                        if failure in damaged:
                            owner = folder / ".recovery"
                            displaced = runtime / "displaced"
                            if failure in ("lost-owner", "downgrade", "downgrade-lost-generation"):
                                owner.rename(displaced)
                                if failure == "downgrade-lost-generation":
                                    for entry in runtime.glob(".anykeys-retired-gen-anykeys-transaction.json-*"):
                                        entry.rename(runtime / ("displaced-" + entry.name))
                                if failure.startswith("downgrade"):
                                    del saved["directory"]
                                    SESSION["write"](journal, saved)
                            elif failure in ("lost-public", "lost-both"):
                                journal.rename(displaced)
                                if failure == "lost-both":
                                    owner.rename(runtime / "displaced-owner")
                            elif failure == "published-directory":
                                folder.rename(displaced)
                                folder.mkdir(mode=0o700)
                            elif failure == "published-override":
                                SESSION["override_path"](runtime, unit).write_bytes((folder / unit).read_bytes())
                            elif failure == "stage-link":
                                (folder / ".anykeys-stage-abcdefgh").symlink_to(owner)
                            elif failure == "unregistered-saved":
                                claim = folder / (".anykeys-retired-" + uuid.uuid4().hex)
                                claim.mkdir(mode=0o700)
                                (claim / "saved").write_bytes(owner.read_bytes())
                            elif failure == "unregistered-retired":
                                other = folder / "other"
                                other.write_bytes(owner.read_bytes())
                                other.chmod(0o600)
                                other.rename(folder / SESSION["retirement_name"](SESSION["file_id"](other)))
                            elif failure.startswith("owner-"):
                                opened = failure.startswith("owner-open-")
                                claim = working(journal, completed=not opened)
                                self.assertTrue((claim / "candidate").samefile(journal))
                                self.assertEqual(SESSION["generation"](owner), (None, None))
                                self.assertEqual(saved["step"], "prepared")
                                if failure == "owner-open-lost-moving-v2":
                                    # Losing the only indexed name must not hide the sealed opening.
                                    opening, = runtime.glob(".anykeys-retired-gen-anykeys-transaction.json-*-open")
                                    opening.rename(runtime / "displaced-opening")
                                if failure == "owner-open-pin-moving-v2":
                                    (claim / "candidate").rename(runtime / "displaced-pin")
                                    (claim / "candidate").write_bytes(journal.read_bytes())
                                owner.rename(displaced)
                                envelope = json.loads(displaced.read_bytes())
                                del envelope["owner_id"]
                                if failure.endswith(("-legacy", "-v1", "-v2", "-v3")):
                                    version = failure.rsplit("-", 1)[1]
                                    state = envelope["state"]
                                    if not failure.startswith("owner-previous-"):
                                        state.update(step=failure.split("-")[-2], switch_prefix=[])
                                    envelope["previous"] = envelope["candidate"].copy()
                                    envelope["candidate"] = [envelope["previous"][0] + 1,
                                                             hashlib.sha256(SESSION["journal_bytes"](state)).hexdigest()]
                                    if version == "legacy":
                                        del envelope["progress_version"], envelope["progress"]
                                    else:
                                        envelope["progress_version"] = int(version[1])
                                        envelope["progress"] = SESSION["rollback_progress"](state, int(version[1]))
                                        if version == "v3":
                                            owner.touch(mode=0o600)
                                            envelope["owner_id"] = SESSION["file_id"](owner)
                                elif failure == "owner-incomplete":
                                    owner.touch(mode=0o600)
                                    envelope["owner_id"] = SESSION["file_id"](owner)
                                    del envelope["freeze_version"], envelope["freeze_owner"]
                                elif failure == "owner-downgrade":
                                    del envelope["progress_version"], envelope["progress"]
                                elif failure in ("owner-version", "owner-bool"):
                                    envelope["progress_version"] = True if failure == "owner-bool" else 4
                                owner.write_bytes(SESSION["journal_bytes"](envelope))
                                self.assertNotEqual(owner.stat().st_ino, displaced.stat().st_ino)
                            elif failure == "late-restored":
                                remove = SESSION["Created"].remove
                                def replace_after_retirement(item):
                                    remove(item)
                                    if item.path == owner:
                                        journal.rename(displaced)
                                        journal.write_bytes(displaced.read_bytes())
                                with patch.object(SESSION["Created"], "remove", replace_after_retirement), \
                                        self.assertRaises(SESSION["JournalConflict"]):
                                    recover(runtime, login)
                                self.assertEqual(json.loads(displaced.read_bytes())["step"], "restored")
                                self.assertTrue(owner.exists())
                                for name, copy_id in saved["copies"].items():
                                    self.assertEqual(SESSION["file_id"](folder / units[name].name), copy_id)
                                    self.assertEqual(SESSION["file_id"](folder / name), saved["staged"][name])
                            else:
                                resource = {"published-copy": target, "published-stage": folder / unit,
                                            "published-owner": owner}[failure]
                                resource.rename(displaced)
                                resource.write_bytes(displaced.read_bytes())

                            def evidence():
                                return {p: snapshot(p) for p in runtime.rglob("*")}
                            boot = proc_root / "sys/kernel/random/boot_id"
                            boot.parent.mkdir(parents=True)
                            boot.write_text(login["boot"])
                            (runtime / "anykeys-migration.lock").touch()
                            before = evidence()
                            observed = {name: unittest.mock.Mock(wraps=recover.__globals__[name]) for name in (
                                "restore", "restore_active", "thaw_original", "release_images", "retire_images",
                                "system", "read_manager_environment", "manager_environment", "switch")}
                            undo = unittest.mock.Mock(wraps=migration["undo"])
                            with patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START=str(login["start"])), \
                                    patch.dict(migration, apply=apply, undo=undo), \
                                    patch.dict(recover.__globals__, login_identity=lambda *a, **kw: login, **observed):
                                for mode in (None, None, "login", "package"):
                                    if mode:
                                        self.assertEqual(SESSION["activate"](mode, "2", runtime), 16 if mode == "login" else 19)
                                    else:
                                        with self.assertRaises((ValueError, OSError)):
                                            recover(runtime, login)
                                    undo.assert_not_called()
                                    self.assertEqual({name: fn.call_count for name, fn in observed.items() if fn.called}, {})
                                    self.assertEqual(evidence(), before)
                                    untouched()
                            continue
                        if failure in historical:
                            historical_owner(folder / ".recovery", journal=journal, version=failure)
                        if failure in private_writes:
                            owner = folder / ".recovery"
                            before = {p: snapshot(p) for p in (*folder.iterdir(), journal)}

                            def temporary_file(*args, **kwargs):
                                stream = create(*args, **kwargs)
                                if failure == "private-full" and Path(stream.name).resolve().parent == folder:
                                    def partial(payload):
                                        stream.file.write(payload[:17])
                                        stream.file.flush()
                                        raise OSError(28, "ENOSPC")
                                    stream.write = partial
                                return stream

                            def stop_before_claim(path, data, item, **kwargs):
                                if path == owner and failure == "private-fsync":
                                    self.assertEqual(data["state"]["step"], "moving")
                                    os._exit(73)
                                return SESSION["publish_record"](path, data, item, **kwargs)

                            fsync = os.fsync
                            def sync(fd):
                                path = Path(os.readlink(f"/proc/self/fd/{fd}"))
                                if failure == "private-intent" and path.name == "intent" and path.parent.parent == folder:
                                    raise OSError(28, "ENOSPC")
                                if failure.startswith("private-folder") and path.parent == folder and path.is_dir():
                                    proof = SESSION["RecordClaim"].read(owner, path)
                                    proof.verify(path, False)
                                    self.assertEqual(json.loads((path / "candidate").read_bytes())["state"]["step"], "moving")
                                    raise OSError(28, "ENOSPC")
                                fsync(fd)

                            def link(src, dst, **kwargs):
                                if failure == "private-opening" and dst == ".anykeys-retired-gen-.recovery-1-open":
                                    raise OSError(28, "ENOSPC")
                                real_link(src, dst, **kwargs)

                            def child(write_moving=False):
                                pid = os.fork()
                                if not pid:
                                    try:
                                        with patch.dict(recover.__globals__, system=lambda *a: os._exit(74)), \
                                                patch.dict(migration, apply=lambda *a: os._exit(75), undo=lambda *a: os._exit(75)):
                                            if write_moving:
                                                tx = SESSION["load_owner"](owner, SESSION["pending_record"](journal))
                                                tx["switch_prefix"] = []
                                                with patch.object(tempfile, "NamedTemporaryFile", temporary_file), \
                                                        patch.dict(recover.__globals__, publish_record=stop_before_claim), \
                                                        patch.object(os, "fsync", sync), patch.object(os, "link", link):
                                                    SESSION["checkpoint"](journal, tx, "moving")
                                                os._exit(76)
                                            result = recover(runtime, login)
                                            os._exit(0 if result == "untouched" else 1 if result is None else 77)
                                    except OSError as error:
                                        os._exit(78 if error.errno == 28 else 79)
                                    except BaseException:
                                        os._exit(80)
                                return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

                            self.assertEqual(child(True), 73 if failure == "private-fsync" else 78)
                            self.assertEqual({p: snapshot(p) for p in before}, before)
                            if failure.startswith("private-folder"):
                                stage, = folder.glob(".anykeys-stage-*")
                                claim, = (p for p in folder.iterdir() if p.is_dir())
                                self.assertTrue(stage.samefile(claim / "candidate"))
                                if failure == "private-folder-retired":
                                    # Reproduce the residue left by the older discard callback.
                                    stage.rename(folder / SESSION["retirement_name"](SESSION["file_id"](stage)))
                            residue = {p: snapshot(p) for p in folder.rglob("*") if p not in before}
                            self.assertTrue(residue)
                            self.assertIsNone(SESSION["generation"](owner)[0])
                            if failure in ("private-full", "private-fsync"):
                                leftover, = residue.values()
                                if failure == "private-full":
                                    self.assertEqual(len(leftover[2]), 17)
                                else:
                                    self.assertEqual(json.loads(leftover[2])["state"]["step"], "moving")
                            self.assertEqual([child(), child()], [0, 1])
                            self.assertEqual({p: snapshot(p) for p in residue}, residue)
                            self.assertIsNone(SESSION["owner_record"](runtime))
                            self.assertEqual(json.loads(journal.read_bytes())["step"], "restored")
                            untouched()
                            continue
                        if failure == "restore-write":
                            with patch.dict(recover.__globals__, write=unittest.mock.Mock(side_effect=OSError(28, "full"))):
                                with self.assertRaises(OSError):
                                    recover(runtime, login)
                            self.assertEqual(json.loads(journal.read_text()), saved)
                            self.assertEqual(len(list(folder.iterdir())), 5)
                            self.assertEqual(SESSION["owner_record"](runtime), folder / ".recovery")
                        self.assertEqual(recover(runtime, login), "untouched")
                        untouched()
                        if failure == "mkdir-swap-published":
                            self.assertIn(folder, protected)
                            self.assertEqual(len(copied), 2)
                            self.assertEqual({p: snapshot(p) for p in protected}, protected)
                        self.assertTrue(all(p.name.startswith(".anykeys-retired-") for p in folder.iterdir()))
                        restored = SESSION["pending_record"](journal)
                        self.assertEqual(json.loads(restored[2])["step"], "restored")
                        recover(runtime, login)
                        self.assertEqual(SESSION["pending_record"](journal), restored)
                        self.assertEqual({p: snapshot(p) for p in protected}, protected)
                        untouched()
                        continue
                    if failure in displaced_cases:
                        record = SESSION["pending_record"]
                        saved = runtime / ".anykeys-transaction.json.claim/saved"
                        saved.parent.mkdir(mode=0o700)
                        journal.rename(saved)
                        before = record(saved)
                        SESSION["write"](saved, json.loads(before[2]))
                        foreign = record(saved)
                        self.assertNotEqual(before[0], foreign[0])
                        self.assertEqual(before[2], foreign[2])
                        owner = SESSION["owner_record"](runtime)
                        intent = json.loads(owner.read_text())
                        state = intent["state"]
                        unit = "anykeys-tray.service"
                        if failure in ("saved-staged", "saved-copy"):
                            target = owner.parent / (unit if failure == "saved-staged" else "anykeys")
                            backup = target.with_suffix(".original")
                            target.rename(backup)
                            target.write_bytes(backup.read_bytes())
                            target.chmod(0o500)
                        elif failure == "saved-override":
                            SESSION["override_path"](runtime, unit).write_bytes((owner.parent / unit).read_bytes())
                        elif failure == "saved-owner":
                            duplicate = runtime / str(uuid.uuid4())
                            duplicate.mkdir(mode=0o700)
                            (duplicate / ".recovery").write_bytes(owner.read_bytes())
                        elif failure in ("saved-uuid", "saved-attempts", "saved-missing", "saved-sha"):
                            if failure == "saved-uuid":
                                state["id"] = str(uuid.uuid4())
                            elif failure == "saved-attempts":
                                state["attempts"].append(unit)
                            elif failure == "saved-missing":
                                self.assertEqual(state["step"], "started " + unit)
                                state["attempts"].remove("anykeys.service")
                            else:
                                state["original"][unit]["sha"] = "0" * 64
                            owner.write_bytes(SESSION["journal_bytes"](intent))
                        valid = failure in ("saved", "saved-progress")
                        def resources():
                            return {p: (p.stat().st_ino, p.read_bytes()) for p in recovery_files(owner.parent)}
                        retained = resources()
                        if failure == "saved-progress":
                            with patch.dict(recover.__globals__, _write_private=interrupt_progress), self.assertRaises(KeyboardInterrupt):
                                recover(runtime, login)
                            self.assertEqual(events, list(units) + ["restore " + unit])
                        for _ in range(2):
                            with self.assertRaises(SESSION["JournalConflict"] if valid else ValueError):
                                recover(runtime, login)
                            self.assertEqual(record(saved), foreign)
                            self.assertFalse(journal.exists())
                            self.assertEqual(editor_snapshot(), editor_before)
                            self.assertEqual(environment["XDG_CONFIG_HOME"], "old" if valid else "new")
                            if valid:
                                self.assertEqual(migration["identity"](candidate), image)
                                self.assertEqual(events, list(units) + ["restore " + u for u in reversed(units)])
                            else:
                                self.assertEqual(resources(), retained)
                                self.assertFalse(candidate.exists())
                                self.assertEqual(events, list(units))
                        continue
                    if failure.startswith("foreign-"):
                        switched = list(units)[:1 if failure == "foreign-first" else 2]
                        expected_events = switched + ["restore " + u for u in reversed(switched)]
                        if failure == "foreign-partial":
                            self.assertEqual(events, expected_events[:-1])
                            with self.assertRaises(SESSION["JournalConflict"]):
                                recover(runtime, login)
                        self.assertEqual(events, expected_events)
                        self.assertEqual(environment, {"XDG_CONFIG_HOME": "old"})
                        self.assertEqual(migration["identity"](candidate), image)
                        self.assertEqual(editor_snapshot(), editor_before)
                        owner = SESSION["owner_record"](runtime)
                        self.assertNotEqual(owner.parent.name, json.loads(captured[0][2])["id"])
                        for _ in range(2):
                            with self.assertRaises(SESSION["JournalConflict"]):
                                recover(runtime, login)
                            self.assertEqual(events, expected_events)
                            self.assertEqual(SESSION["pending_record"](journal), captured[0])
                        displaced = owner.parent.with_name("displaced")
                        owner.parent.rename(displaced)
                        owner.parent.mkdir(mode=0o700)
                        (displaced / owner.name).rename(owner)
                        with self.assertRaises(ValueError):
                            recover(runtime, login)
                        self.assertEqual(events, expected_events)
                        owner.rename(displaced / owner.name)
                        owner.parent.rename(runtime / "empty-replacement")
                        displaced.rename(owner.parent)
                        source = owner.parent / "anykeys"
                        source.chmod(0o700)
                        source.write_bytes(b"foreign")
                        with self.assertRaises(ValueError):
                            recover(runtime, login)
                        self.assertEqual(events, expected_events)
                        continue
                    if failure == "exit":
                        self.assertIsInstance(caught.exception, sp.CalledProcessError)
                    if failure == "command":
                        self.assertIsInstance(caught.exception, sp.TimeoutExpired)
                    self.assertTrue(journal.exists(), str(caught.exception))
                    saved = json.loads(journal.read_text())
                    if failure in ("conflict", "inode", "copy-inode"):
                        self.assertTrue(override.exists())
                        for _ in range(2):
                            with self.assertRaises(ValueError):
                                recover(runtime, login)
                            self.assertEqual(events, list(units))
                            self.assertEqual(environment, {"XDG_CONFIG_HOME": "new"})
                            self.assertFalse(candidate.exists())
                        continue
                    self.assertEqual(environment, {"XDG_CONFIG_HOME": "old"})
                    (name, destination, moved), = saved["moves"]
                    self.assertEqual((name, moved), (str(candidate), image))
                    def verify_files():
                        self.assertEqual(migration["identity"](candidate), image)
                        self.assertFalse(os.path.lexists(destination))
                        self.assertEqual(editor_snapshot(), editor_before)
                    verify_files()
                    if failure == "switching":
                        self.assertFalse(events)
                    else:
                        if failure in ("active", "command", "exit"):
                            self.assertEqual(saved["step"], "restored")
                            self.assertFalse((runtime / "anykeys-active.json").exists())
                        else:
                            self.assertNotEqual(saved["step"], "restored")
                        switched = list(units)[:1 if failure == "first" else 2]
                        self.assertEqual(events, switched + ["restore " + u for u in reversed(switched)])
                        if failure in ("first", "both", "runtime"):
                            self.assertEqual(saved["step"], "switching " + switched[-1])
                            if failure == "runtime":
                                self.assertGreaterEqual(failed.count("runtime full"), 3)
                            else:
                                self.assertIn("restoring anykeys.service", failed)
                    before = live.copy()
                    for unit, pid in live.items():
                        exe = proc_root / str(pid) / "exe"
                        self.assertEqual(SESSION["digest"](exe), old[units[unit].name])
                        self.assertFalse(SESSION["override_path"](runtime, unit).exists())
                    for _ in range(2):
                        recover(runtime, login)
                        verify_files()
                        self.assertEqual(live, before)
                        self.assertEqual(environment, {"XDG_CONFIG_HOME": "old"})
                        for unit, pid in live.items():
                            self.assertEqual(SESSION["digest"](proc_root / str(pid) / "exe"), old[units[unit].name])
                    self.assertEqual(json.loads(journal.read_text())["step"], "restored")

    def test_login_retry(self):
        dispatch = SESSION["dispatch"]
        for change in ("none", "session", "pending", "journal"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
                runtime = Path(work)
                pending = runtime / ".local/state/anykeys/pending.json"
                SESSION["write"](pending, dict(fake_login("1"), version="1.1.3"))
                original = SESSION["pending_record"](pending)
                current = fake_login("2")
                clock = [0]
                manager = unittest.mock.Mock(side_effect=TimeoutError("bus"))
                def sleep(delay):
                    clock[0] += delay
                    if change == "session":
                        current.update(session="3")
                    if change == "pending":
                        SESSION["write"](pending, dict(current, version="1.1.3"))
                    if change == "journal":
                        SESSION["write"](runtime / "anykeys-transaction.json", {"step": "moving"})
                with patch.dict(dispatch.__globals__, DEADLINE=17, manager_environment=manager,
                                login_identity=lambda *a, **k: current.copy()), patch("time.sleep", sleep), \
                        patch("time.monotonic", lambda: clock[0]), patch("signal.alarm"):
                    self.assertEqual(dispatch("login", "2", runtime), 18 if change == "none" else 12)
                    self.assertEqual(manager.call_count, 18 if change == "none" else 1)
                    if change != "pending":
                        self.assertEqual(SESSION["pending_record"](pending), original)

    def test_logind_retry_conflict(self):
        for change in ("session", "pending", "journal"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
                runtime = Path(work)
                pending = runtime / ".local/state/anykeys/pending.json"
                journal = runtime / "anykeys-transaction.json"
                SESSION["write"](pending, dict(fake_login("1"), version="1.1.3"))
                current = fake_login("3" if change == "session" else "2")
                lookup = unittest.mock.Mock(side_effect=[sp.TimeoutExpired("loginctl", 3), current])
                manager = unittest.mock.Mock()
                saved = []
                def pause(delay):
                    if change == "pending":
                        SESSION["write"](pending, dict(current, version="1.1.3"))
                    if change == "journal":
                        SESSION["write"](journal, {"step": "moving"})
                    saved.extend(SESSION["pending_record"](path) for path in (pending, journal))
                with patch.dict(SESSION["activate"].__globals__, DEADLINE=17, login_identity=lookup,
                                manager_environment=manager), patch("time.monotonic", return_value=3), \
                        patch("time.sleep", pause), patch("signal.alarm"):
                    self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 12)
                self.assertEqual(saved, [SESSION["pending_record"](path) for path in (pending, journal)])
                manager.assert_not_called()
                self.assertFalse((runtime / "anykeys-active.json").exists())

    def test_legacy_prepared(self):
        for step in ("committed", "restored"):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as work:
                runtime = Path(work)
                journal = runtime / "anykeys-transaction.json"
                login = fake_login("2")
                tx = dict(format=1, id=str(uuid.uuid4()), login=login, attempts=[], step=step)
                SESSION["write"](journal, tx)
                original = SESSION["pending_record"](journal)
                folder = runtime / tx["id"]
                for present in (False, True):
                    if present:
                        folder.mkdir(mode=0o700)
                    self.assertIsNone(SESSION["recover"](runtime, login))
                    self.assertEqual(SESSION["pending_record"](journal), original)
                # Removing directory cannot hide an owner retained under this id.
                retired = folder / ".anykeys-retired-1-2-owner"
                retired.write_bytes(b"contradiction")
                before = SESSION["pending_record"](retired)
                for _ in range(2):
                    with self.assertRaises(SESSION["JournalConflict"]):
                        SESSION["recover"](runtime, login)
                    self.assertEqual(SESSION["pending_record"](journal), original)
                    self.assertEqual(SESSION["pending_record"](retired), before)
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            journal = runtime / "anykeys-transaction.json"
            login = fake_login("2")
            tx = dict(format=1, id=str(uuid.uuid4()), login=login, original={}, copies={}, staged={},
                      moves=[], attempts=[], environment={}, imported=False, previous_active=None, step="prepared")
            for change in ({"attempts": ["anykeys.service"]}, {"moves": [["a", "b", {}]]},
                           {"imported": True}, {"frozen": "anykeys-tray.service"}, {"running": {}},
                           {"original": []}, {"directory": [0, 0]}):
                SESSION["write"](journal, tx | change)
                with self.assertRaises(ValueError):
                    SESSION["recover"](runtime, login)
                self.assertEqual(json.loads(journal.read_text()), tx | change)
            SESSION["write"](journal, tx)
            self.assertIsNone(SESSION["owner_record"](runtime))
            self.assertEqual(SESSION["recover"](runtime, login), "untouched")
            self.assertEqual(json.loads(journal.read_text())["step"], "restored")
            saved = SESSION["pending_record"](journal)
            SESSION["recover"](runtime, login)
            self.assertEqual(SESSION["pending_record"](journal), saved)
            folder = runtime / tx["id"]
            folder.symlink_to(runtime)
            SESSION["write"](journal, tx)
            with self.assertRaises(ValueError):
                SESSION["recover"](runtime, login)
            self.assertTrue(folder.is_symlink())
            self.assertEqual(json.loads(journal.read_text()), tx)

    def test_saved_claim_replacement(self):
        for kind, published in (("transaction", False), ("active", False),
                                ("transaction", True), ("active", True)):
            with self.subTest(kind=kind, published=published), tempfile.TemporaryDirectory() as work:
                path = Path(work) / f"anykeys-{kind}.json"
                claim = path.with_name("." + path.name + ".claim")
                claim.mkdir(mode=0o700)
                saved = claim / "saved"
                saved.write_bytes(b'{"old": true}')
                record = SESSION["pending_record"]
                previous = SESSION["fingerprint"](record(saved))
                if published:
                    path.write_bytes(b'{"new": true}')
                candidate = SESSION["fingerprint"](record(path))
                protected = []
                def snapshot():
                    return SESSION["file_id"](saved), saved.read_bytes()
                link = os.link
                def inject(src, dst, **kwargs):
                    if dst.endswith("-result") and not protected:
                        saved.rename(path.with_suffix(".original"))
                        saved.write_bytes(b'{"old": true}')
                        protected.append(snapshot())
                    link(src, dst, **kwargs)

                def replace(parent, name, destination):
                    if name == claim.name and not protected:
                        saved.rename(path.with_suffix(".original"))
                        saved.write_bytes(b'{"old": true}')
                        protected.append(snapshot())
                    SESSION["move_exclusive"](parent, name, destination)
                resume = SESSION["resume_claim"]
                with patch.dict(resume.__globals__, move_exclusive=replace), patch("os.link", inject):
                    for _ in range(3):
                        with self.assertRaises((ValueError, OSError)):
                            resume(path, record(path), previous, candidate)
                        self.assertEqual(protected, [snapshot()])
                        self.assertEqual(SESSION["fingerprint"](record(path)), candidate or previous)

    def test_foreign_saved_before_move(self):
        record = SESSION["pending_record"]
        for name in ("anykeys-transaction.json", "anykeys-active.json", "pending.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as work:
                path = Path(work) / name
                pending = name == "pending.json"
                claim = ".pending-claim" if pending else f".{name}.claim"
                saved = path.parent / claim / "saved"
                SESSION["write"](path, fake_login("1"))
                original = record(path)
                candidates = []
                data = SESSION["Publication"](fake_login("2"), original, candidates.append)
                foreign = []

                def identity(file):
                    info = file.lstat()
                    return info.st_dev, info.st_ino, file.read_bytes()

                def collide(parent, src, dst, target=None):
                    nonlocal saved
                    if dst == "saved":
                        saved = working(path) / "saved"
                        with saved.open("xb") as stream:
                            stream.write(original[2])
                        foreign.append(identity(saved))
                    SESSION["move_exclusive"](parent, src, dst, target)

                with patch.dict(SESSION["move_saved"].__globals__, move_exclusive=collide), self.assertRaises(ValueError):
                    if pending:
                        SESSION["write"](path, fake_login("2"), expected=original)
                    else:
                        SESSION["write"](path, data)
                self.assertEqual(len(foreign), 1)
                self.assertNotEqual(foreign[0][1], original[0])
                self.assertIsNone(data.result)
                for _ in range(2):
                    self.assertEqual(record(path), original)
                    self.assertEqual(identity(saved), foreign[0])
                    with self.assertRaises(ValueError):
                        if pending:
                            SESSION["recover_pending"](path)
                        else:
                            SESSION["resume_claim"](path, original, SESSION["fingerprint"](original), candidates[0])
                    self.assertEqual(record(path), original)
                    self.assertEqual(identity(saved), foreign[0])

    def check_displaced_source(self, name, *, removal=False, checked=False):
        record = SESSION["pending_record"]
        cases = ("before", "atomic", "after", "occupied", "link-swap", "link-full", "isolate-swap")
        for race, equal in ((race, equal) for race in cases for equal in (True, False)):
            with self.subTest(name=name, race=race, equal=equal, removal=removal, checked=checked), tempfile.TemporaryDirectory() as work:
                path = Path(work) / name
                pending = name == "pending.json"
                claim = working(path)
                journal = path.with_name("commit")
                if name == ".recovery":
                    path.write_bytes(b'{"private":true}')
                else:
                    SESSION["write"](path, fake_login("1"))
                if checked:
                    claim.mkdir(mode=0o700)
                    os.link(path, claim / "saved")
                    SESSION["pending_proof"](claim, record(path), create=True)
                if race == "atomic":
                    os.link(path, path.with_name("displaced"))
                original = record(path)
                if pending and removal:
                    SESSION["write"](journal, dict(step="committed", id=str(uuid.uuid4()),
                                                    pending=SESSION["pending_token"](original)))
                candidates, foreign = [], []
                data = SESSION["Publication"](fake_login("2"), original, candidates.append)

                if name == ".recovery":
                    data["state"] = dict(directory=SESSION["object_id"](path.parent.stat()))
                dest = claim / ("checked" if checked else "saved")
                protected, hits = {}, []
                link = os.link

                def identity(target):
                    return SESSION["file_id"](target), target.read_bytes()

                def substitute(target):
                    target.rename(path.with_name("displaced"))
                    target.write_bytes(original[2] if equal else b'{"other":true}')
                    foreign.append(identity(target))

                def swap(parent, src, dst, target=None):
                    nonlocal claim, dest
                    capture = src == path.name and dst == dest.name
                    if capture:
                        claim = working(path)
                        dest = claim / dst
                    if race == "isolate-swap" and src == dest.name and dst.startswith(".anykeys-retired-"):
                        hits.append("isolate")
                        dest.rename(path.with_name("second"))
                        dest.write_bytes(b"late")
                        protected[dest] = identity(dest)
                    if capture and race == "atomic":
                        candidate = path.with_name("incoming")
                        candidate.write_bytes(original[2] if equal else b'{"other":true}')
                        foreign.append(identity(candidate))
                        candidate.replace(path)
                    elif capture and race != "after":
                        substitute(path)
                    SESSION["move_exclusive"](parent, src, dst, target)
                    if capture:
                        hits.append("move")
                        if race == "after":
                            self.assertEqual(identity(dest)[0][1], original[0])
                            substitute(dest)
                        if race == "occupied":
                            path.write_bytes(b"occupied")
                            protected[path] = identity(path)

                def restore(src, dst, **kwargs):
                    if link_destination(dst, kwargs) == path and race in ("link-full", "link-swap"):
                        hits.append("link")
                        if race == "link-full":
                            raise OSError(28, "return failed")
                        other = path.with_name("second")
                        dest.rename(other)
                        protected[other] = identity(other)
                        dest.write_bytes(b"late")
                        protected[dest] = identity(dest)
                    link(src, dst, **kwargs)

                with patch.dict(SESSION["move_saved"].__globals__, move_exclusive=swap), patch("os.link", restore), self.assertRaises(ValueError):
                    if checked:
                        SESSION["finish_recovered_pending"](path, original, journal, None)
                    elif removal and pending:
                        SESSION["change_pending"](path, original, journal=journal)
                    elif removal:
                        SESSION["publish_record"](path, data, None)
                    elif pending:
                        SESSION["write"](path, dict(fake_login("2"), logins=[["1", 1], ["2", 2]]), expected=original)
                    else:
                        SESSION["write"](path, data)
                expected_hits = ["move"]
                if race.startswith("link-"):
                    expected_hits.append("link")
                if race == "isolate-swap":
                    expected_hits.append("isolate")
                self.assertEqual(hits, expected_hits)
                replacement, = foreign
                self.assertNotEqual(replacement[0][1], original[0])
                protected[path if race in ("before", "atomic", "link-swap", "isolate-swap") else dest] = replacement
                if not pending:
                    self.assertIsNone(data.result)
                if not removal:
                    self.assertTrue((claim / "candidate").exists())
                    if race in ("before", "atomic"):
                        self.assertFalse(dest.exists())
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        if pending:
                            SESSION["recover_pending"](path, journal)
                        else:
                            SESSION["resume_claim"](path, record(path), SESSION["fingerprint"](original), candidates[0])
                    self.assertEqual({p: identity(p) for p in protected}, protected)
                    if race in ("after", "link-full"):
                        self.assertFalse(path.exists())
                    self.assertEqual(record(path.with_name("displaced"))[::2], original[::2])
                    self.assertTrue(claim.exists() or list(path.parent.glob(".pending-conflict-*")))

    def test_generation_boundaries(self):
        record = SESSION["pending_record"]
        for name in ("anykeys-active.json", "pending.json", "anykeys-transaction.json", ".recovery"):
            pending = name == "pending.json"
            for remove in ((True, False) if name in ("anykeys-active.json", "pending.json") else (False,)):
                for edge in ("open", "result", *(("prepared", "origin") if pending and remove else ())):
                    with self.subTest(name=name, remove=remove, edge=edge), tempfile.TemporaryDirectory() as work:
                        path = Path(work) / name
                        legacy = working(path)
                        path.write_bytes(b'{"old":true}')
                        original = record(path)
                        data = SESSION["Publication"](dict(state=dict(directory=SESSION["object_id"](path.parent.stat()))), original)
                        hits, moves, folders = [], [], {}
                        link = os.link

                        def swap(folder):
                            displaced = path.with_name("displaced")
                            folder.rename(displaced)
                            folder.mkdir(mode=0o700)
                            for p in (folder, displaced):
                                folders[p] = SESSION["object_id"](p.stat())
                            hits.append(folder)

                        def inject(src, dst, **kwargs):
                            if dst.endswith("-open") and edge == "open":
                                swap(path.with_name(json.loads(Path(src).read_bytes())["directory"]))
                            if dst.startswith("origin-") and edge == "origin":
                                swap(link_destination(dst, kwargs).parent)
                            link(src, dst, **kwargs)
                            if dst.endswith("-result") and edge == "result":
                                swap(path.with_name(json.loads(Path(src).read_bytes())["directory"]))

                        def move(parent, src, dst, target=None):
                            # Exact legacy injection points, including the reverse rename.
                            if (Path(os.readlink(f"/proc/self/fd/{parent}")) / src).is_dir():
                                moves.append((src, dst))
                                if dst == legacy.name and (edge == "open" or len(moves) == 3):
                                    swap(path.with_name(src))
                                SESSION["move_exclusive"](parent, src, dst, target)
                                if src == legacy.name and edge == "result":
                                    raise_after.append(dst)
                                return
                            SESSION["move_exclusive"](parent, src, dst, target)

                        raise_after = []
                        verify = SESSION["Created"].verify
                        def fail(item, dest=None):
                            verify(item, dest)
                            if raise_after and dest == raise_after[0]:
                                raise ValueError("legacy post-move verification")

                        def prepare(*args, **kwargs):
                            result = SESSION["prepare_removal"](*args, **kwargs)
                            if edge == "prepared":
                                swap(legacy if result is None else result.path)
                            return result

                        with patch.dict(SESSION["write"].__globals__, move_exclusive=move, prepare_removal=prepare), \
                                patch.object(SESSION["Created"], "verify", fail), patch("os.link", inject), \
                                self.assertRaises((ValueError, OSError)):
                            if remove and pending:
                                SESSION["change_pending"](path, original)
                            elif remove:
                                SESSION["publish_record"](path, data, None)
                            elif pending:
                                SESSION["write"](path, fake_login("2"), expected=original)
                            else:
                                SESSION["write"](path, data)
                        self.assertEqual(len(hits), 1)
                        self.assertEqual(moves, [])
                        folder, = hits
                        self.assertNotEqual(*folders.values())
                        self.assertIsNone(data.result)
                        self.assertFalse(legacy.exists())
                        for _ in range(2):
                            pid = os.fork()
                            if not pid:
                                try:
                                    if pending:
                                        SESSION["recover_pending"](path)
                                    else:
                                        SESSION["resume_claim"](path, record(path), SESSION["fingerprint"](original),
                                                                SESSION["fingerprint"](record(folder.with_name("displaced") / "candidate")))
                                except (ValueError, OSError):
                                    os._exit(73)
                                finally:
                                    os._exit(74)
                            self.assertEqual(os.waitpid(pid, 0)[1], 73 << 8)
                            self.assertEqual(os.listdir(folder), [])
                            self.assertEqual({p: SESSION["object_id"](p.stat()) for p in folders}, folders)
                            if edge != "result":
                                self.assertEqual(record(path)[::2], original[::2])

    def test_deferred_notification_rechecks_record(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            path = SESSION["deferred_path"]()
            login = dict(real_boot_login("7"), version="1.1.3")
            verified = SESSION["write_deferred"](path, login, None)
            send = unittest.mock.Mock()
            def owner(sid):
                if path.exists():
                    path.rename(path.with_suffix(".old"))
                return ":1.42"
            notify = SESSION["notify_deferred"]
            with patch.dict(notify.__globals__, run=send, notification_owner=owner), self.assertRaises(SESSION["JournalConflict"]):
                notify("7", verified)
            send.assert_not_called()
            self.assertEqual(json.loads(path.with_suffix(".old").read_bytes()), login)

    def test_pending_consumer(self):
        dispatch = SESSION["dispatch"]
        for mode in ("package", "ambiguous", "login"):
            for edge in ("return", "identity", "bytes", "proof", "marker", "absence"):
                with self.subTest(mode=mode, edge=edge), tempfile.TemporaryDirectory() as work, patch.dict(
                        os.environ, HOME=work, ANYKEYS_LOGIN_START="1", ANYKEYS_DEFER_LOGINS='[["7",1]]'):
                    path = SESSION["deferred_path"]()
                    login = real_boot_login("7")
                    initial = dict(login, version="1.1.3", logins=[["7", 1]])
                    if edge != "absence":
                        SESSION["write_deferred"](path, initial, None)
                    else:
                        path.parent.mkdir(parents=True)
                    hits = []
                    def replace():
                        if hits:
                            return
                        target = path
                        if edge == "proof":
                            target = path.with_name(".pending-proof")
                        elif edge == "marker":
                            target, = path.parent.glob(".pending-confirmed-*")
                        if edge == "bytes":
                            path.write_bytes(path.read_bytes() + b" ")
                        elif edge == "absence":
                            path.write_bytes(SESSION["journal_bytes"](initial))
                        else:
                            original = target.with_suffix(".original")
                            target.rename(original)
                            if edge != "proof":
                                target.write_bytes(original.read_bytes())
                                self.assertNotEqual(target.stat().st_ino, original.stat().st_ino)
                        hits.append(SESSION["pending_record"](path))
                    def recover(*args):
                        result = SESSION["recover_pending"](*args)
                        if edge != "identity":
                            replace()
                        return result
                    def identity(sid, **kwargs):
                        if edge == "identity":
                            replace()
                        return dict(login, session=sid)
                    blocked = {name: unittest.mock.Mock(side_effect=AssertionError(name))
                               for name in ("manager_environment", "switch", "notify_deferred",
                                            "change_pending", "finish_recovered_pending")}
                    with patch.dict(dispatch.__globals__, **blocked, login_identity=identity, recover_pending=recover):
                        sid = "8" if mode == "login" else "7"
                        code = dispatch(mode, sid, Path(work))
                        self.assertEqual(hits, [SESSION["pending_record"](path)])
                        self.assertEqual(code, 16 if mode == "login" else SESSION["UNSAVED"])
                        if edge != "absence":
                            for _ in range(2):
                                self.assertNotEqual(dispatch(mode, sid, Path(work)), 0)
                                self.assertEqual(hits, [SESSION["pending_record"](path)])
                        for mock in blocked.values():
                            mock.assert_not_called()

    def test_observed_claim_creation(self):
        record = SESSION["pending_record"]
        observation = SESSION["Observation"]
        for name in ("anykeys-active.json", "pending.json", "anykeys-transaction.json", ".recovery"):
            for remove in ((True, False) if name in ("anykeys-active.json", "pending.json") else (False,)):
                for fault in ("swap", "recreate", "overflow", "lost", "init", "read"):
                    with self.subTest(name=name, remove=remove, fault=fault), tempfile.TemporaryDirectory() as work:
                        path = Path(work) / name
                        pending = name == "pending.json"
                        claim = working(path)
                        path.write_bytes(b'{"old":true}')
                        original = record(path)
                        data = SESSION["Publication"](dict(state=dict(directory=SESSION["object_id"](path.parent.stat()))), original)
                        injected, folders = [], {}
                        mkdir, read = os.mkdir, os.read
                        def create(src, *args, **kwargs):
                            mkdir(src, *args, **kwargs)
                            if not Path(src).name.startswith(".anykeys-retired-"):
                                return
                            target = path.with_name(src)
                            if fault in ("swap", "recreate"):
                                injected.append(fault)
                                original_dir = target.with_name("original")
                                target.rename(original_dir)
                                folders[original_dir] = SESSION["object_id"](original_dir.stat())
                                if fault == "swap":
                                    mkdir(src, *args, **kwargs)
                                else:
                                    original_dir.rename(target)
                                    folders.clear()
                            folders[target] = SESSION["object_id"](target.stat())
                        def events(fd, size):
                            if folders and fault in ("overflow", "lost", "read") and not injected:
                                injected.append(fault)
                                if fault == "read":
                                    raise OSError(5, "inotify read")
                                return observation.HEADER.pack(-1, 0x4000 if fault == "overflow" else 0x8000, 0, 0)
                            return read(fd, size)
                        def watch(*args):
                            if fault == "init":
                                injected.append(fault)
                                raise OSError(28, "watch unavailable")
                            return observation(*args)
                        with patch.dict(SESSION["write"].__globals__, Observation=watch), patch("os.mkdir", create), patch("os.read", events), self.assertRaises((ValueError, OSError)):
                            if remove:
                                if pending:
                                    SESSION["change_pending"](path, original)
                                else:
                                    SESSION["publish_record"](path, data, None)
                            elif pending:
                                SESSION["write"](path, fake_login("2"), expected=original)
                            else:
                                SESSION["write"](path, data)
                        self.assertTrue(injected)
                        self.assertEqual(set(injected), {fault})
                        self.assertIsNone(data.result)
                        self.assertEqual(bool(folders), fault != "init")
                        for _ in range(2):
                            if pending:
                                SESSION["recover_pending"](path)
                            else:
                                SESSION["resume_claim"](path, original, SESSION["fingerprint"](original), None)
                            self.assertFalse(claim.exists())
                            self.assertEqual(original, record(path))
                            for folder, identity in folders.items():
                                self.assertEqual(SESSION["object_id"](folder.stat()), identity)
                                self.assertEqual(os.listdir(folder), [])

    def test_empty_claim_replacement(self):
        for pending in (False, True):
            for case in ("legacy", "swapped", "before-move", "prepared"):
                with self.subTest(pending=pending, case=case), tempfile.TemporaryDirectory() as work:
                    path = Path(work) / ("pending.json" if pending else "anykeys-active.json")
                    claim = working(path)
                    SESSION["write"](path, fake_login("1"))
                    record = SESSION["pending_record"]
                    original = record(path)
                    foreign = []

                    def resume():
                        if pending:
                            return SESSION["recover_pending"](path)
                        return SESSION["resume_claim"](path, original, SESSION["fingerprint"](original), None)

                    def swap():
                        nonlocal claim
                        claim = working(path)
                        claim.rename(path.with_name("displaced"))
                        claim.mkdir(mode=0o700)
                        foreign.append(SESSION["object_id"](claim.stat()))

                    def move(parent, src, dst, target=None):
                        if src == claim.name and case == "swapped":
                            swap()
                        SESSION["move_exclusive"](parent, src, dst, target)

                    def retire(*args, **kwargs):
                        if case == "legacy":
                            swap()
                        return SESSION["retire_claim"](*args, **kwargs)

                    def capture(*args):
                        swap()
                        SESSION["move_saved"](*args)

                    if case == "before-move":
                        with patch.dict(SESSION["move_saved"].__globals__, move_saved=capture), self.assertRaises(ValueError):
                            if pending:
                                SESSION["change_pending"](path, original)
                            else:
                                SESSION["publish_record"](path, SESSION["Publication"]({}, original), None)
                        initial = SESSION["object_id"](path.with_name("displaced").stat())
                        self.assertEqual(record(path)[::2], original[::2])
                        # The origin link legitimately changed ctime.
                        original = record(path)
                    elif case == "legacy":
                        claim.mkdir(mode=0o700)
                        initial = SESSION["object_id"](claim.stat())
                    else:
                        with SESSION["ExitStack"]() as stack:
                            SESSION["prepare_removal"](path, original, stack)
                        claim = working(path)
                        initial = SESSION["object_id"](claim.stat())

                    link = os.link
                    def opening(src, dst, **kwargs):
                        if dst.endswith("-result") and case == "swapped":
                            swap()
                        link(src, dst, **kwargs)
                    with patch.dict(SESSION["resume_claim"].__globals__, move_exclusive=move, retire_claim=retire), patch("os.link", opening):
                        if case == "prepared":
                            resume()
                            resume()
                            self.assertEqual(working(path, completed=True), claim)
                            self.assertEqual(record(path), original)
                            continue
                        with self.assertRaises(ValueError):
                            resume()
                    self.assertEqual(len(foreign), 1)
                    self.assertNotEqual(initial, foreign[0])
                    for _ in range(2):
                        with self.assertRaises(ValueError):
                            resume()
                        self.assertEqual(SESSION["object_id"](claim.stat()), foreign[0])
                        self.assertEqual(os.listdir(claim), [])
                        self.assertEqual(record(path), original)

    def test_journal_claim(self):
        self.check_displaced_source("anykeys-transaction.json")
        self.check_displaced_source(".recovery")
        record = SESSION["pending_record"]
        for race in ("before", "after", "interrupt", "link", "symlink", "missing"):
            with self.subTest(race=race), tempfile.TemporaryDirectory() as work:
                path = Path(work) / "anykeys-transaction.json"
                tx = SESSION["Transaction"](id=str(uuid.uuid4()), step="imported")
                SESSION["write"](path, tx)
                tx.snapshot = record(path)
                foreign = path.with_name("foreign")
                foreign.write_bytes(tx.snapshot[2])
                other = record(foreign)
                link = os.link

                injected = []
                def capture(src, dst, *args):
                    if src == path and race in ("before", "after", "interrupt"):
                        injected.append(race)
                    if src == path and race == "before":
                        os.replace(foreign, path)
                    SESSION["move_saved"](src, dst, *args)
                    if src == path and race == "after":
                        os.replace(foreign, path)
                    if src == path and race == "interrupt":
                        raise KeyboardInterrupt

                def publish(src, dst, **kwargs):
                    link(src, dst, **kwargs)
                    if link_destination(dst, kwargs) == path and race == "link":
                        injected.append(race)
                        raise KeyboardInterrupt

                if race in ("symlink", "missing"):
                    path.rename(path.with_suffix(".original"))
                    if race == "symlink":
                        path.symlink_to(foreign)
                failure = KeyboardInterrupt if race in ("interrupt", "link") else SESSION["JournalConflict"]
                with patch.dict(SESSION["move_saved"].__globals__, move_saved=capture), patch("os.link", publish), self.assertRaises(failure):
                    SESSION["checkpoint"](path, tx, "committed")
                if race not in ("symlink", "missing"):
                    self.assertEqual(injected, [race])
                if race in ("before", "after"):
                    self.assertTrue(tx.conflict)
                    saved = working(path) / "saved"
                    if race == "after":
                        self.assertEqual(record(path)[::2], other[::2])
                        self.assertEqual(record(saved)[::2], tx.snapshot[::2])
                    else:
                        self.assertEqual(record(path)[::2], other[::2])
                        self.assertIsNone(record(saved))
                elif race == "link":
                    self.assertEqual(record(path), tx.snapshot)
                    self.assertEqual(json.loads(tx.snapshot[2])["step"], "committed")
                elif race == "interrupt":
                    self.assertEqual(record(path)[::2], tx.snapshot[::2])
                else:
                    self.assertTrue(tx.conflict)
                    self.assertEqual(record(foreign), other)

    def test_pending_staged_replacement(self):
        for existing in (False, True):
            for race in ("early", "same", "other", "symlink", "public", "intent", "anchor", "claim", "retire"):
                self.check_staged_replacement("pending.json", existing, race)

    def test_journal_and_active_staged_replacement(self):
        for name in ("anykeys-transaction.json", "anykeys-active.json"):
            for existing in (False, True):
                for race in ("early", "same", "other", "symlink", "public", "retire"):
                    self.check_staged_replacement(name, existing, race)

    def check_staged_replacement(self, name, existing, race):
        record = SESSION["pending_record"]
        pending = name == "pending.json"
        with self.subTest(name=name, existing=existing, race=race), tempfile.TemporaryDirectory() as work, \
                patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="1"):
            runtime = Path(work)
            path = runtime / ".local/state/anykeys" / name if pending else runtime / name
            claim = path.with_name(".pending-claim" if pending else "." + name + ".claim")
            login = real_boot_login("7")
            if existing:
                SESSION["write"](path, dict(login, version="1.1.3"))
            old = record(path)
            value = dict(login, version="1.1.3", logins=[["7", 1], ["8", 2]])
            candidate, changed, original = [], {}, []
            data = SESSION["Publication"](value, old, candidate.append)
            link = os.link

            def identity(target):
                info = target.lstat()
                return info.st_dev, info.st_ino, os.readlink(target) if target.is_symlink() else target.read_bytes()

            def swap(target):
                self.assertFalse(changed)
                previous = target.with_name("displaced")
                target.rename(previous)
                if race == "symlink":
                    target.symlink_to(previous)
                elif race == "claim":
                    target.mkdir(mode=0o700)
                    changed[previous / "candidate"] = identity(previous / "candidate")
                    return
                else:
                    target.write_bytes(b"other" if race == "other" else previous.read_bytes())
                changed[target] = identity(target)
                changed[previous] = identity(previous)
                self.assertNotEqual(changed[target][:2], changed[previous][:2])

            def publish(target, publication, item, **kwargs):
                fd = os.dup(item.fd)
                self.addCleanup(os.close, fd)
                original.append((fd, item.path, identity(item.path)))
                if race == "early":
                    swap(item.path)
                return SESSION["publish_record"](target, publication, item, **kwargs)

            def inject(src, dst, **kwargs):
                nonlocal claim
                if dst.endswith("-open"):
                    link(src, dst, **kwargs)
                    claim = working(path)
                    return
                if dst.endswith("-result") and race == "retire" and not changed:
                    swap(path)
                if link_destination(dst, kwargs) != path:
                    return link(src, dst, **kwargs)
                fd, stage, pinned = original[0]
                self.assertEqual(os.fstat(fd).st_ino, pinned[1])
                self.assertEqual(identity(Path(src).resolve()), pinned)
                self.assertEqual(identity(claim / "candidate"), pinned)
                if race in ("same", "other", "symlink"):
                    swap(stage)
                link(src, dst, **kwargs)
                self.assertEqual(identity(path), pinned)
                if race in ("public", "intent", "anchor", "claim"):
                    swap({"public": path, "intent": claim / "intent",
                          "anchor": claim / "candidate", "claim": claim}[race])

            def move(parent, src, dst, target=None):
                if race == "retire" and src == claim.name and not changed:
                    swap(path)
                SESSION["move_exclusive"](parent, src, dst, target)

            write = SESSION["write"]
            with patch.dict(write.__globals__, publish_record=publish, move_exclusive=move), \
                    patch("os.link", inject), self.assertRaises((ValueError, OSError)):
                if pending:
                    write(path, value, expected=old)
                else:
                    write(path, data)
            self.assertTrue(changed)
            self.assertIsNone(data.result)
            fd, stage, pinned = original[0]
            self.assertEqual(pinned[2], SESSION["journal_bytes"](value))
            self.assertEqual((os.fstat(fd).st_dev, os.fstat(fd).st_ino), pinned[:2])
            self.assertEqual(Path(f"/proc/self/fd/{fd}").read_bytes(), pinned[2])
            if not pending:
                self.assertEqual(candidate, [[pinned[1], hashlib.sha256(pinned[2]).hexdigest()]])
            for _ in range(2):
                if pending:
                    with self.assertRaises((ValueError, OSError)):
                        SESSION["recover_pending"](path)
                    notify, manager = unittest.mock.Mock(), unittest.mock.Mock()
                    with patch.dict(write.__globals__, login_identity=lambda *a, **k: login,
                                    notify_deferred=notify, manager_environment=manager):
                        for mode in ("package", "ambiguous", "login"):
                            result = SESSION["dispatch"](mode, "7", runtime)
                            self.assertNotEqual(result, 0)
                            if mode != "login":
                                self.assertEqual(result, SESSION["UNSAVED"])
                        notify.assert_not_called()
                        manager.assert_not_called()
                else:
                    if race == "early":
                        self.assertEqual(record(path), old)
                    with self.assertRaises((ValueError, OSError)):
                        SESSION["resume_claim"](path, record(path), SESSION["fingerprint"](old), candidate[0])
                self.assertEqual({file: identity(file) for file in changed}, changed)
                if existing and race not in ("early", "claim"):
                    self.assertEqual(record(claim / "saved")[::2], old[::2])

    def test_pending_publication_recovery(self):
        write, record = SESSION["write"], SESSION["pending_record"]
        for existing in (False, True):
            for fault in ("ok", "intent-full", "link-full", "before", "after", "read", "raise",
                          "retire", "retired", "lost-intent"):
                with self.subTest(existing=existing, fault=fault), tempfile.TemporaryDirectory() as work, \
                        patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="1"):
                    runtime = Path(work)
                    path = runtime / ".local/state/anykeys/pending.json"
                    claim = path.with_name(".pending-claim")
                    login = real_boot_login("7")
                    if existing:
                        write(path, dict(login, version="1.1.3"))
                    old = record(path)
                    value = dict(login, version="1.1.3", logins=[["7", 1], ["8", 2]])
                    link, fsync = os.link, os.fsync
                    linked = []

                    def publish(src, dst, **kwargs):
                        if dst.endswith("-result"):
                            if fault == "retire":
                                os._exit(73)
                            link(src, dst, **kwargs)
                            if fault in ("retired", "lost-intent"):
                                os._exit(73)
                            return
                        if link_destination(dst, kwargs) != path:
                            return link(src, dst, **kwargs)
                        if Path(os.readlink(src)).name == "saved":
                            return link(src, dst, **kwargs)
                        if fault == "before":
                            os._exit(73)
                        if fault == "link-full":
                            raise OSError(28, "link full")
                        link(src, dst, **kwargs)
                        linked.append(True)
                        if fault == "after":
                            os._exit(73)
                        if fault == "raise":
                            raise OSError(28, "after link")

                    def read(target):
                        if target == path and linked and fault == "read":
                            raise OSError(5, "unreadable result")
                        return record(target)

                    def sync(fd):
                        if fault == "intent-full" and Path(os.readlink(f"/proc/self/fd/{fd}")).name == "intent":
                            raise OSError(28, "intent full")
                        fsync(fd)

                    def move(parent, src, dst, target=None):
                        if src == claim.name and fault == "retire":
                            os._exit(73)
                        SESSION["move_exclusive"](parent, src, dst, target)
                        if src == claim.name and fault in ("retired", "lost-intent"):
                            os._exit(73)

                    def child(action):
                        pid = os.fork()
                        if not pid:
                            try:
                                action()
                            except BaseException:
                                os._exit(74)
                            os._exit(0)
                        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])

                    def attempt():
                        with patch.dict(write.__globals__, pending_record=read, move_exclusive=move), \
                                patch("os.link", publish), patch("os.fsync", sync):
                            try:
                                result = write(path, value, expected=old)
                            except OSError as error:
                                expected = {"intent-full": "intent full", "link-full": "link full",
                                            "read": "unreadable result", "raise": "after link"}
                                self.assertEqual(error.strerror, expected[fault])
                                self.assertEqual(error.errno, 5 if fault == "read" else 28)
                                os._exit(73)
                            self.assertEqual(result, record(path))

                    self.assertEqual(child(attempt), 0 if fault == "ok" else 73)
                    published = fault not in ("before", "intent-full", "link-full")
                    if published:
                        saved = record(path)
                        self.assertEqual(saved[2], SESSION["journal_bytes"](value))
                    if fault in ("before", "after", "read", "retire", "retired"):
                        self.assertTrue((path.parent / ".pending-intent").exists())
                    if fault == "lost-intent":
                        path.with_name(".pending-intent").rename(path.with_name("lost"))
                        for _ in range(2):
                            with self.assertRaises(ValueError):
                                SESSION["recover_pending"](path)
                            self.assertEqual(record(path), saved)
                        continue
                    for _ in range(2):
                        self.assertEqual(child(lambda: SESSION["recover_pending"](path)), 0)
                        self.assertFalse(claim.exists() or path.with_name(".pending-intent").exists())
                        if published:
                            self.assertEqual(record(path)[::2], saved[::2])
                        else:
                            self.assertEqual(SESSION["fingerprint"](record(path)), SESSION["fingerprint"](old))
                    if not published:
                        self.assertEqual(write(path, value, expected=record(path)), record(path))
                    notify = unittest.mock.Mock()
                    with patch.dict(write.__globals__, login_identity=lambda *a, **k: login, notify_deferred=notify):
                        for mode, code in (("package", 17), ("login", 0), ("package", 17)):
                            self.assertEqual(SESSION["dispatch"](mode, "7", runtime), code)
                        notify.assert_not_called()

    def test_pending_dispatch_publication(self):
        dispatch, record = SESSION["dispatch"], SESSION["pending_record"]
        for mode in ("package", "ambiguous"):
            for existing in (False, "legacy", "confirmed"):
                for race in ("none", "stage", "public", "marker", "retired-marker", "retired-marker-full", "returned", "returned-full"):
                    with self.subTest(mode=mode, existing=existing, race=race), tempfile.TemporaryDirectory() as work, \
                            patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="1",
                                       ANYKEYS_DEFER_LOGINS='[["8", 2], ["7", 1], ["9", 3]]'):
                        runtime = Path(work)
                        path = runtime / ".local/state/anykeys/pending.json"
                        login = real_boot_login("7")
                        if existing:
                            prior = real_boot_login("4") if mode == "package" else dict(login, logins=[["7", 1], ["8", 2]])
                            prior = dict(prior, version="1.1.3")
                            if existing == "confirmed":
                                SESSION["write_deferred"](path, prior, None)
                            else:
                                SESSION["write"](path, prior)
                        old = record(path)
                        notify, manager = unittest.mock.Mock(), unittest.mock.Mock()
                        foreign = []
                        link = os.link

                        def swap(file):
                            saved = file.with_name("displaced")
                            file.rename(saved)
                            file.write_bytes(saved.read_bytes())
                            self.assertNotEqual(file.stat().st_ino, saved.stat().st_ino)
                            foreign.append((file, SESSION["file_id"](file), record(file)))

                        def intercept(src, dst, **kwargs):
                            if link_destination(dst, kwargs) != path:
                                return link(src, dst, **kwargs)
                            if race == "stage":
                                swap(Path(os.readlink(src)))
                            link(src, dst, **kwargs)
                            if race == "public":
                                swap(path)

                        full = []
                        mkdir = os.mkdir

                        def create(name, *args, **kwargs):
                            if race == "returned-full" and Path(name).name.startswith(".pending-conflict-"):
                                full.append(name)
                                raise OSError(28, "conflict marker full")
                            return mkdir(name, *args, **kwargs)

                        def write(target, data, **kwargs):
                            result = SESSION["write"](target, data, **kwargs)
                            if race.startswith("returned") and target == path:
                                self.assertTrue(path.with_name(".pending-intent").exists())
                                swap(target)
                            return result

                        finish_marker = SESSION["RecordClaim"].finish_marker
                        remove = SESSION["Created"].remove

                        def finish(witness, snapshot, **kwargs):
                            finish_marker(witness, snapshot, **kwargs)
                            if race == "marker" and witness.marker.name == ".pending-intent":
                                swap(path)

                        def retire(item):
                            remove(item)
                            if race.startswith("retired-marker") and item.path.name == ".pending-intent":
                                swap(path)

                        def move(parent, src, dst, target=None):
                            if race == "retired-marker-full" and dst == ".pending-intent":
                                full.append(src)
                                raise OSError(28, "marker return full")
                            SESSION["move_exclusive"](parent, src, dst, target)

                        with patch.dict(dispatch.__globals__, login_identity=lambda *a, **k: login,
                                        notify_deferred=notify, manager_environment=manager, write=write,
                                        switch=unittest.mock.Mock(side_effect=AssertionError)):
                            with patch.dict(dispatch.__globals__, move_exclusive=move), patch("os.mkdir", create), patch("os.link", intercept), \
                                    patch.object(SESSION["RecordClaim"], "finish_marker", finish), \
                                    patch.object(SESSION["Created"], "remove", retire):
                                result = dispatch(mode, "7", runtime)
                            self.assertEqual(len(full), int(race.endswith("-full")))
                            if race == "none":
                                self.assertEqual(result, 10 if mode == "ambiguous" else 11)
                                notify.assert_called_once_with("7", unittest.mock.ANY)
                                saved = record(path)
                                self.assertEqual(notify.call_args.args[1].check(path), saved)
                                self.assertNotEqual(old, saved)
                                if mode == "ambiguous":
                                    self.assertEqual(json.loads(saved[2])["logins"], [["7", 1], ["8", 2], ["9", 3]])
                                for _ in range(2):
                                    self.assertEqual(dispatch(mode, "7", runtime), 17)
                                    self.assertEqual(record(path), saved)
                                    notify.assert_called_once()
                            else:
                                self.assertEqual(result, SESSION["UNSAVED"])
                                (target, identity, snapshot), = foreign
                                for _ in range(2):
                                    with self.assertRaises(ValueError):
                                        SESSION["recover_pending"](path)
                                    repeat = dispatch(mode, "7", runtime)
                                    self.assertEqual(repeat, SESSION["UNSAVED"])
                                    self.assertEqual(record(target), snapshot)
                                    self.assertEqual(SESSION["file_id"](target), identity)
                                    if race in ("marker", "retired-marker", "retired-marker-full", "returned", "returned-full"):
                                        marker = path.with_name(".pending-intent")
                                        if race == "retired-marker-full":
                                            self.assertFalse(marker.exists())
                                            marker, = path.parent.glob(".pending-confirmed-*")
                                            self.assertEqual(full, [marker.name])
                                            pid = os.fork()
                                            if not pid:
                                                try:
                                                    with self.assertRaises(ValueError):
                                                        SESSION["recover_pending"](path)
                                                    for again in ("package", "ambiguous", "login"):
                                                        result = dispatch(again, "7", runtime)
                                                        self.assertNotEqual(result, 0)
                                                        if again != "login":
                                                            self.assertEqual(result, SESSION["UNSAVED"])
                                                    notify.assert_not_called()
                                                    manager.assert_not_called()
                                                    dispatch.__globals__["switch"].assert_not_called()
                                                except BaseException:
                                                    os._exit(74)
                                                os._exit(0)
                                            self.assertEqual(os.waitpid(pid, 0)[1], 0)
                                        witness = SESSION["RecordClaim"].read(path, path.with_name(".pending-claim"), marker)
                                        self.assertTrue(witness)
                                        if race == "returned-full":
                                            self.assertFalse(list(path.parent.glob(".pending-conflict-*")))
                                            self.assertNotEqual(witness.candidate[0], snapshot[0])
                                            self.assertEqual(record(witness.retired / "candidate")[2], snapshot[2])
                                            self.assertNotEqual(dispatch("login", "7", runtime), 0)
                                        if old:
                                            self.assertEqual(record(witness.retired / "saved")[::2], old[::2])
                                    elif old:
                                        self.assertEqual(record(working(path) / "saved")[::2], old[::2])
                                notify.assert_not_called()
                            manager.assert_not_called()

    def test_pending_marker_crash(self):
        record = SESSION["pending_record"]
        dispatch = SESSION["dispatch"]
        for boundary in ("first", ".pending-proof", "handover", "confirmed", "foreign", "missing"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as work, patch.dict(
                    os.environ, HOME=work, ANYKEYS_LOGIN_START="1", ANYKEYS_DEFER_LOGINS='[["7",1],["8",2]]'):
                path = Path(work) / ".local/state/anykeys/pending.json"
                login = real_boot_login("7")
                forbidden = {name: unittest.mock.Mock(side_effect=AssertionError(name))
                             for name in ("manager_environment", "switch", "notify_deferred")}
                with patch.dict(dispatch.__globals__, **forbidden, login_identity=lambda *a, **k: login):
                    initial = dict(login, version="1.1.3", logins=[["7", 1]])
                    if boundary != "first":
                        SESSION["write_deferred"](path, initial, None)
                    previous = record(path)
                    def move(parent, src, dst, target=None):
                        SESSION["move_exclusive"](parent, src, dst, target)
                        if ((src == ".pending-intent" and boundary in ("first", "confirmed"))
                                or (boundary == "handover" and src.startswith(".pending-confirmed-"))
                                or src == boundary):
                            os._exit(73)
                    if boundary in ("foreign", "missing"):
                        if boundary == "foreign":
                            path.rename(path.with_suffix(".original"))
                            path.write_bytes(previous[2])
                        else:
                            marker, = path.parent.glob(".pending-confirmed-*")
                            marker.rename(path.with_suffix(".original"))
                        changed = record(path)
                        for _ in range(2):
                            for mode in ("package", "ambiguous", "login"):
                                self.assertNotEqual(dispatch(mode, "7", Path(work)), 0)
                            self.assertEqual(record(path), changed)
                    else:
                        pid = os.fork()
                        if not pid:
                            try:
                                with patch.dict(dispatch.__globals__, move_exclusive=move):
                                    dispatch("ambiguous", "7", Path(work))
                            finally:
                                os._exit(74)
                        self.assertEqual(os.waitpid(pid, 0)[1], 73 << 8)
                        for _ in range(2):
                            SESSION["recover_pending"](path)
                            self.assertEqual(dispatch("package", "7", Path(work)), 17)
                            self.assertEqual(dispatch("login", "7", Path(work)), 0)
                            pairs = json.loads(path.read_text())["logins"]
                            self.assertEqual(len(pairs), 2 if boundary in ("first", "confirmed") else 1)
                        SESSION["change_pending"](path, record(path))
                        SESSION["recover_pending"](path)
                        self.assertFalse(path.exists() or list(path.parent.glob(".pending-confirmed-*")))
                    for mock in forbidden.values():
                        mock.assert_not_called()

    def test_pending_legacy_conflict(self):
        with tempfile.TemporaryDirectory() as work:
            pending = Path(work) / "pending.json"
            claim = pending.with_name(".pending-claim")
            claim.mkdir(mode=0o700)
            SESSION["write"](claim / "saved", fake_login("1"))
            record = SESSION["pending_record"]
            SESSION["pending_proof"](claim, record(claim / "saved"), create=True)
            saved = record(claim / "saved")
            pending.write_bytes(saved[2])
            foreign = record(pending)
            for _ in range(3):
                with self.assertRaises(ValueError):
                    SESSION["recover_pending"](pending)
                conflict = claim / "saved"
                self.assertEqual(record(conflict), saved)
                self.assertEqual(record(pending), foreign)

    def test_pending_checked_replacement(self):
        for race in ("destination", "finish", "recover"):
            with self.subTest(race=race), tempfile.TemporaryDirectory() as work:
                pending = Path(work) / "pending.json"
                journal = Path(work) / "journal"
                claim = pending.with_name(".pending-claim")
                claim.mkdir(mode=0o700)
                saved, checked = claim / "saved", claim / "checked"
                SESSION["write"](pending, fake_login("1"))
                os.link(pending, saved)
                expected = SESSION["pending_record"](pending)
                SESSION["write"](journal, dict(step="committed", id=str(uuid.uuid4()),
                                                pending=SESSION["pending_token"](expected)))
                if race == "recover":
                    pending.rename(checked)

                def identity():
                    info = checked.lstat()
                    return info.st_dev, info.st_ino, checked.read_bytes()

                replacement = []
                def substitute(parent, src, dst, target=None):
                    if (dst == "checked" and race == "destination") or src == "checked":
                        if src == "checked":
                            checked.rename(pending.with_name("original"))
                        with checked.open("xb") as stream:
                            stream.write(expected[2])
                        replacement.append(identity())
                    SESSION["move_exclusive"](parent, src, dst, target)

                recover = SESSION["recover_pending"]
                with patch.dict(recover.__globals__, move_exclusive=substitute), self.assertRaises(ValueError):
                    if race == "recover":
                        recover(pending, journal)
                    else:
                        SESSION["finish_recovered_pending"](pending, expected, journal, None)
                self.assertEqual(replacement, [identity()])
                self.assertNotEqual(replacement[0][1], expected[0])
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        recover(pending, journal)
                    self.assertEqual(identity(), replacement[0])
                    self.assertEqual(saved.stat().st_ino, expected[0])
                    self.assertEqual(pending.exists(), race == "destination")

    def test_pending_saved_replacement(self):
        for recovered in (False, True):
            with self.subTest(recovered=recovered), tempfile.TemporaryDirectory() as work:
                pending = Path(work) / "pending.json"
                journal = Path(work) / "journal"
                saved = pending.parent / ".pending-claim/saved"
                SESSION["write"](pending, fake_login("1"))
                if recovered:
                    saved.parent.mkdir(mode=0o700)
                    os.link(pending, saved)
                expected = SESSION["pending_record"](pending)
                SESSION["write"](journal, dict(step="committed", id=str(uuid.uuid4()),
                                                pending=SESSION["pending_token"](expected)))

                def identity():
                    info = saved.lstat()
                    return info.st_dev, info.st_ino, saved.read_bytes()

                replacement = []
                def guard():
                    nonlocal saved
                    saved = working(pending) / "saved"
                    saved.rename(pending.parent / "original")
                    saved.write_bytes(expected[2])
                    replacement.append(identity())

                with self.assertRaises(ValueError):
                    if recovered:
                        SESSION["finish_recovered_pending"](pending, expected, journal, guard)
                    else:
                        SESSION["change_pending"](pending, expected, journal=journal, guard=guard)
                self.assertNotEqual(replacement[0][1], expected[0])
                self.assertEqual(identity(), replacement[0])
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        SESSION["recover_pending"](pending, journal)
                    self.assertEqual(identity(), replacement[0])
                    self.assertFalse(pending.exists())

    def test_pending_removal_crash(self):
        record = SESSION["pending_record"]
        for race in ("before", "after", "foreign", "legacy", "legacy-foreign"):
            with self.subTest(race=race), tempfile.TemporaryDirectory() as work:
                pending = Path(work) / "pending.json"
                claim = pending.with_name(".pending-claim")
                saved = claim / "saved"
                journal = Path(work) / "journal"
                SESSION["write"](pending, fake_login("1"))
                original = record(pending)
                transaction = str(uuid.uuid4())
                SESSION["write"](journal, dict(step="committed", id=transaction,
                                                pending=SESSION["pending_token"](original)))

                def crash(path, target, *args):
                    if race != "before":
                        SESSION["move_saved"](path, target, *args)
                    os._exit(73)

                if race.startswith("legacy"):
                    claim.mkdir(mode=0o700)
                    pending.rename(saved)
                else:
                    child = os.fork()
                    if not child:
                        try:
                            with patch.dict(SESSION["change_pending"].__globals__, move_saved=crash):
                                SESSION["change_pending"](pending, original, journal=journal)
                        finally:
                            os._exit(74)
                    self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
                    claim = working(pending)
                    saved = claim / "saved"
                    proof, = claim.glob("origin-*")
                    self.assertEqual(record(proof)[::2], original[::2])
                    self.assertEqual(saved.exists(), race != "before")
                if race.endswith("foreign"):
                    displaced = pending.with_name("displaced")
                    saved.rename(displaced)
                    saved.write_bytes(original[2])
                    other = SESSION["file_id"](saved), record(saved)
                    self.assertNotEqual(other[1][0], original[0])
                    for _ in range(2):
                        with self.assertRaises(ValueError):
                            SESSION["recover_pending"](pending, journal)
                        self.assertFalse(pending.exists())
                        self.assertEqual((SESSION["file_id"](saved), record(saved)), other)
                        self.assertEqual(record(displaced)[::2], original[::2])
                    continue
                for _ in range(2):
                    observed = SESSION["recover_pending"](pending, journal)
                    self.assertEqual((observed.transaction, observed.record), (transaction, record(pending)))
                    self.assertEqual(observed.state, "removing")
                    self.assertEqual(record(pending)[::2], original[::2])
                SESSION["finish_recovered_pending"](pending, record(pending), journal, None)
                self.assertFalse(pending.exists())
                self.assertEqual(working(pending, completed=True), claim)

    def test_journal_reentry(self):
        fn = SESSION["recover"]
        with tempfile.TemporaryDirectory() as work:
            pending = Path(work) / "pending.json"
            foreign = pending.with_name("foreign")
            record = SESSION["pending_record"]
            SESSION["write"](pending, fake_login("1"))
            expected = record(pending)
            foreign.write_bytes(expected[2])
            other = record(foreign)

            def substitute(src, dst, *args):
                if src == pending:
                    os.replace(foreign, pending)
                SESSION["move_saved"](src, dst, *args)

            with patch.dict(SESSION["move_saved"].__globals__, move_saved=substitute), self.assertRaises(ValueError):
                SESSION["write"](pending, fake_login("2"), expected=expected)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    SESSION["recover_pending"](pending)
                with self.assertRaises(ValueError):
                    SESSION["change_pending"](pending, expected)
                self.assertEqual(record(pending)[::2], other[::2])
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            journal = runtime / "anykeys-transaction.json"
            login = fake_login("2")
            tx = dict(format=1, id=str(uuid.uuid4()), login=login, original={k: {"pid": 42, "sha": "old"} for k in SESSION["UNITS"]},
                      attempts=list(SESSION["UNITS"]), imported=False, moves=[], environment={}, step="switching anykeys-tray.service")
            (runtime / tx["id"]).mkdir(mode=0o700)
            SESSION["write"](journal, tx)
            events = []
            def restore(runtime, unit, original, source, staged_id, identity, environment):
                events.append(unit)
                if len(events) == 1:
                    raise TimeoutError("interrupted")
            with patch.dict(fn.__globals__, restore=restore, login_identity=lambda sid: login,
                            service=lambda unit: {"pid": 42}, digest=lambda path: "old"):
                with self.assertRaises(ValueError):
                    fn(runtime, login)
                self.assertEqual(json.loads(journal.read_text())["attempts"], ["anykeys-tray.service"])
                fn(runtime, login)
                fn(runtime, login)
                self.assertEqual(events, ["anykeys-tray.service", "anykeys.service", "anykeys-tray.service"])
                SESSION["write"](journal, tx | {"format": 99})
                with self.assertRaises(ValueError):
                    fn(runtime, login)

    def test_frozen_previous_login(self):
        fn = SESSION["recover"]
        unit = "anykeys-tray.service"
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            journal = runtime / "anykeys-transaction.json"
            original = dict(pid=42, start=1, group="/tray", image=[1, 2])
            tx = dict(format=1, id=str(uuid.uuid4()), login=fake_login("1"), frozen=unit,
                      original={unit: dict(original, sha="old")}, attempts=[], imported=False,
                      moves=[], environment={}, step="freezing")
            (runtime / tx["id"]).mkdir(mode=0o700)
            SESSION["write"](journal, tx)
            current = fake_login("2")
            calls = []
            def system(op, *args):
                calls.append(op)
                if op == "thaw":
                    (runtime / "tray/cgroup.events").write_text("frozen 0")
                return "running" if "thaw" in calls else "frozen"
            (runtime / "tray").mkdir()
            (runtime / "tray/cgroup.events").write_text("frozen 1")
            live = dict(original, start=2)
            with patch.dict(fn.__globals__, login_identity=lambda sid: current, GROUPS=runtime, service=lambda *a, **k: live, system=system,
                            OLD={"anykeys": "old"}, digest=lambda p: "old"):
                with self.assertRaises(ValueError):
                    fn(runtime, current)
                self.assertNotIn("thaw", calls)
                self.assertEqual(json.loads(journal.read_text()), tx)
                live.update(original)
                with patch.dict(fn.__globals__, write=unittest.mock.Mock(side_effect=OSError(28, "ENOSPC"))):
                    with self.assertRaisesRegex(ValueError, "thawed"):
                        fn(runtime, current)
                self.assertEqual(json.loads(journal.read_text()), tx)
                self.assertEqual(calls.count("thaw"), 1)
                fn(runtime, current)
                fn(runtime, current)
                self.assertEqual(calls.count("thaw"), 1)
                self.assertIsNone(json.loads(journal.read_text())["frozen"])

    def test_image_lifetime(self):
        unit = "anykeys-tray.service"
        login = fake_login("7")
        actions = {unit: {"pid": 42}}
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            binary = runtime / "anykeys"
            binary.write_bytes(b"fixture")
            exe = runtime / "42/exe"
            exe.parent.mkdir()
            exe.symlink_to(binary)
            with patch.dict(SESSION["activate"].__globals__, PROC=runtime, UNITS={unit: binary},
                            login_identity=lambda sid: login, processes=lambda: ({}, actions),
                            service=lambda unit: actions[unit], system=lambda *a: None,
                            MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}):
                for _ in range(3):
                    with SESSION["switch"](runtime, login, actions, {}, {}, []) as tx:
                        folder = runtime / tx["id"]
                        self.assertTrue((folder / binary.name).is_file())
                    self.assertTrue(all(p.name.startswith(".anykeys-retired-") for p in folder.iterdir()))
                with patch("shutil.copyfileobj", side_effect=OSError), self.assertRaises(OSError):
                    with SESSION["switch"](runtime, login, actions, {}, {}, []):
                        self.fail()
                directories = list(runtime.glob("????????-????-????-????-????????????/"))
                self.assertEqual(len(directories), 4)
                retired = [p for p in directories if any(p.iterdir())]
                self.assertEqual(len(retired), 4)
                self.assertTrue(all(p.name.startswith(".anykeys-retired-") for d in retired for p in d.iterdir()))
                self.assertEqual(sum(p.stat().st_size == 0 for d in retired for p in d.iterdir()), 1)
                extra = {p for p in runtime.iterdir() if p.is_dir() and p not in directories}
                claims = {p for p in extra if p.name.startswith(".anykeys-retired-")}
                for claim in claims:
                    witness = SESSION["RecordClaim"].read(runtime / "anykeys-transaction.json", claim)
                    saved = claim / "saved"
                    witness.verify(claim, bool(witness.previous))
                    self.assertEqual(SESSION["fingerprint"](SESSION["pending_record"](saved)), witness.previous)
                self.assertEqual({p.name for p in extra - claims}, {"42", "systemd"})
                restored = runtime / "43/exe"
                restored.parent.mkdir()
                def restore(runtime, unit, original, source, staged_id, identity, environment):
                    restored.symlink_to(source)
                    (restored.parent / "stat").write_text("43 (test) " + "0 " * 19 + "53")
                    (restored.parent / "environ").write_bytes(b"")
                    actions[unit] = dict(pid=43, start=53, image=SESSION["file_id"](source))
                    return 43
                with patch.dict(SESSION["activate"].__globals__, restore=restore), patch("signal.alarm"):
                    with self.assertRaises(TimeoutError), SESSION["switch"](runtime, login, actions, {}, {}, []) as tx:
                        raise TimeoutError()
                self.assertTrue(restored.exists())
                restored.unlink()
                SESSION["recover"](runtime, login)
                self.assertTrue(all(p.name.startswith(".anykeys-retired-") for p in (runtime / tx["id"]).iterdir()))

    def test_restored_environment(self):
        verify = SESSION["verify_restored_process"]
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            proc = folder / "123"
            proc.mkdir()
            unit = "anykeys-tray.service"
            source = folder / "anykeys"
            source.write_bytes(b"old")
            (proc / "exe").symlink_to(source)
            (proc / "stat").write_text("123 (test) " + "0 " * 19 + "45")
            live = dict(pid=123, start=45, image=SESSION["file_id"](source))
            sha = SESSION["digest"](source)
            expected = dict(XDG_CONFIG_HOME="old", XDG_DATA_HOME=None)
            tx = dict(original={unit: dict(pid=42, sha=sha)}, running={unit: 123},
                      running_starts={unit: 45}, environment=expected, completed=[unit])
            env = proc / "environ"
            with patch.dict(verify.__globals__, PROC=folder, service=lambda name: live):
                with self.assertRaises(OSError):
                    verify(live, source, sha, expected)
                for data in (b"XDG_CONFIG_HOME=new", b"XDG_CONFIG_HOME=old\0XDG_DATA_HOME=",
                             b"XDG_CONFIG_HOME=old\0XDG_CONFIG_HOME=new"):
                    env.write_bytes(data)
                    with self.assertRaises(ValueError):
                        verify(live, source, sha, expected)
                    with self.assertRaises(ValueError):
                        SESSION["verify_completed"](folder, tx)
                env.write_bytes(b"XDG_CONFIG_HOME=old\0OTHER=1\0")
                SESSION["verify_completed"](folder, tx)
                with patch.dict(verify.__globals__, started=unittest.mock.Mock(side_effect=[45, 46])):
                    with self.assertRaises(ValueError):
                        verify(live, source, sha, expected)
                live["start"] = 46
                with self.assertRaises(ValueError):
                    SESSION["verify_completed"](folder, tx)

    def test_restore_image(self):
        restore = SESSION["restore"]
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            source = runtime / "anykeys"
            source.write_bytes(b"old")
            source.chmod(0o500)
            proc = runtime / "123"
            proc.mkdir()
            (proc / "exe").symlink_to(source)
            sha = SESSION["digest"](source)
            calls = []
            def system(*args):
                calls.append(args)
            def service(*args, **kwargs):
                return {"pid": 123 if ("restart", "anykeys-tray.service") in calls else 0}
            login = fake_login("2")
            with patch.dict(restore.__globals__, login_identity=lambda sid: login, PROC=runtime, service=service, system=system,
                            OLD={"anykeys": sha}, UNITS={"anykeys-tray.service": source}):
                unit = "anykeys-tray.service"
                original = {"pid": 99, "sha": sha}
                override = SESSION["override_path"](runtime, unit)
                override.parent.mkdir(parents=True)
                override.write_text(SESSION["override_content"](source))
                # logind changes while the manager reads the old ExecStart.
                def changed(sid):
                    return dict(login, start=2) if ("daemon-reload",) in calls else login

                with patch.dict(restore.__globals__, login_identity=changed):
                    with self.assertRaises(SESSION["LoginChanged"]):
                        restore(runtime, unit, original, source, None, login)
                self.assertEqual(calls, [("daemon-reload",)] * 2)
                self.assertFalse(override.exists())
                override.write_text(SESSION["override_content"](source))
                restore(runtime, unit, original, source, None, login)
                restore(runtime, unit, original, source, None, login)
                self.assertFalse(override.exists())
                self.assertEqual(calls.count(("restart", unit)), 1)
                source.chmod(0o700)
                source.write_bytes(b"other")
                with self.assertRaises(ValueError):
                    restore(runtime, unit, original, source, None, login)

    def test_published_override_replacement(self):
        recover = SESSION["recover"]
        for same in (True, False):
            for equal, legacy in ((True, False), (False, False), (True, True), (False, True)):
                with self.subTest(same=same, equal=equal, legacy=legacy), tempfile.TemporaryDirectory() as work:
                    runtime = Path(work)
                    journal = runtime / "anykeys-transaction.json"
                    login = fake_login("2")
                    current = login if same else dict(login, start=2)
                    unit = "anykeys.service"
                    folder = runtime / str(uuid.uuid4())
                    folder.mkdir(mode=0o700)
                    source = folder / SESSION["UNITS"][unit].name
                    source.write_bytes(b"old")
                    proc = runtime / "42"
                    proc.mkdir()
                    (proc / "exe").symlink_to(source)
                    staged = folder / unit
                    staged.write_text(SESSION["override_content"](source))
                    override = SESSION["override_path"](runtime, unit)
                    override.parent.mkdir(parents=True)
                    os.link(staged, override)
                    SESSION["write"](journal, dict(format=1, id=folder.name, login=login, attempts=[unit],
                                      original={unit: dict(pid=42, sha=SESSION["digest"](source))},
                                      staged={} if legacy else {unit: SESSION["file_id"](staged)}, imported=False, moves=[],
                                      environment={}, step="restoring " + unit))
                    foreign = []

                    def snapshot():
                        return SESSION["file_id"](override), override.read_bytes()

                    def replace(parent, name, dst, target=None):
                        if name == override.name:
                            override.rename(folder / "published")
                            override.write_bytes(staged.read_bytes() if equal else b"other")
                            foreign.append(snapshot())
                        SESSION["move_exclusive"](parent, name, dst, target)

                    system = unittest.mock.Mock()
                    with patch.dict(recover.__globals__, PROC=runtime, system=system,
                                    read_manager_environment=dict, login_identity=lambda sid: current,
                                    service=lambda *a, **k: {"pid": 42}, move_exclusive=replace):
                        for _ in range(3):
                            with self.assertRaises(ValueError):
                                recover(runtime, current)
                            self.assertEqual(foreign, [snapshot()])
                            self.assertNotEqual(snapshot()[0], SESSION["file_id"](staged))
                            state = json.loads(journal.read_text())
                            self.assertEqual(state["attempts"], [unit])
                            self.assertNotEqual(state["step"], "restored")
                            system.assert_not_called()

    def test_interrupted_reload(self):
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            login = fake_login("2")
            unit = "anykeys.service"
            folder = runtime / str(uuid.uuid4())
            folder.mkdir(mode=0o700)
            source = folder / "anykeys-hyprland"
            source.write_bytes(b"old")
            source.chmod(0o500)
            installed = runtime / source.name
            installed.write_bytes(b"new")
            sha = SESSION["digest"](source)
            override = SESSION["override_path"](runtime, unit)
            journal = runtime / "anykeys-transaction.json"
            SESSION["write"](journal, dict(format=1, id=folder.name, login=login, attempts=[unit],
                             original={unit: dict(pid=42, sha=sha)}, imported=False, moves=[],
                             environment={"XDG_CONFIG_HOME": "old", "XDG_DATA_HOME": None}, step="restoring " + unit))
            for pid, binary in ((50, installed), (51, source)):
                (runtime / str(pid)).mkdir()
                (runtime / str(pid) / "exe").symlink_to(binary)
            (runtime / "51/stat").write_text("51 (test) " + "0 " * 19 + "61")
            (runtime / "51/environ").write_bytes(b"")
            cached = None
            restarts = []
            outcomes = iter(("fail", "stale", "ok", "ok"))
            def system(op, *args):
                nonlocal cached
                if op == "restart":
                    self.assertEqual(cached, source)
                    restarts.append(args)
                elif op == "daemon-reload":
                    if override.exists():
                        cached = source
                    else:
                        result = next(outcomes)
                        if result == "fail":
                            raise OSError("manager unavailable")
                        if result == "ok":
                            cached = None
                else:
                    self.fail(op)
            def service(name, override=""):
                if cached and not override:
                    raise ValueError("stale DropInPaths")
                return dict(pid=51, start=61, image=SESSION["file_id"](source)) if restarts else dict(pid=50)
            recover = SESSION["recover"]
            with patch.dict(recover.__globals__, login_identity=lambda sid: login, PROC=runtime, service=service, system=system,
                            read_manager_environment=lambda: {"XDG_CONFIG_HOME": "old"},
                            OLD={source.name: sha}, UNITS={unit: installed}):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        recover(runtime, login)
                    self.assertFalse(override.exists())
                    self.assertEqual(cached, source)
                    self.assertEqual(json.loads(journal.read_text())["attempts"], [unit])
                with self.assertRaises(ValueError):
                    recover(runtime, login)
                incomplete = json.loads(journal.read_text())
                self.assertEqual(incomplete["attempts"], [unit])
                self.assertFalse(incomplete.get("completed"))
                (runtime / "51/environ").write_bytes(b"XDG_CONFIG_HOME=old\0")
                recover(runtime, login)
                recover(runtime, login)
                self.assertIsNone(cached)
                self.assertEqual(restarts, [(unit,)])
                self.assertEqual(json.loads(journal.read_text())["step"], "restored")

    def test_migration_undo(self):
        migration = SESSION["MIGRATION"]
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            path = Path(work) / ".local/bin/anykeys"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"old")
            image = migration["identity"](path)
            backup = path.parent / ".anykeys-backup-test" / path.name
            backup.parent.mkdir()
            path.rename(backup)
            path.write_bytes(b"new")
            moves = [[str(path), str(backup), image]]
            with self.assertRaises(ValueError):
                migration["undo"](moves, None)
            self.assertEqual(path.read_bytes(), b"new")
            path.rename(path.with_suffix(".local"))
            for _ in range(2):
                migration["undo"](moves, None)
            self.assertEqual(path.read_bytes(), b"old")

    def test_events(self):
        verify = runpy.run_path(str(ROOT / "tests/arch/events.py"))["verify"]
        tx = dict(id="1", step="committed", attempts=list(SESSION["UNITS"]), login={"session": "7"})
        lines = [f"AnyKeys {key} uid=42 sid=7" for key in ("activation", "confirmed")]
        rows = [dict(USER_UNIT=u, MESSAGE_ID="39f53479d3a045ac8e11786248231fbf", _UID="42") for u in tx["attempts"]]
        verify(lines, rows, 42, tx)
        for log, starts in [(lines[:1], rows), (lines + lines, rows), (lines, rows * 2), (lines, rows[1:])]:
            with self.assertRaises(AssertionError):
                verify(log, starts, 42, tx)

    def test_owner_handover(self):
        fn = SESSION["activate"]
        calls = []
        owners = iter([":1.7", ":1.8"])
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="1",
                ANYKEYS_DEFER_LOGINS='[["7",1],["8",2]]'), patch.dict(
                fn.__globals__, login_identity=real_boot_login, notification_owner=lambda sid: next(owners),
                run=lambda *a: calls.append(a)):
            self.assertEqual(fn("ambiguous", "7", Path(work)), 10)
            self.assertFalse(calls)

    def test_editor_after_planning(self):
        fn = SESSION["switch"]
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            unit = "anykeys-tray.service"
            login = fake_login("2")
            actions = {unit: {"pid": 42, "group": "/tray"}}
            proc = runtime / "42"
            proc.mkdir()
            binary = runtime / "anykeys"
            binary.write_bytes(b"fixture")
            (proc / "exe").symlink_to(binary)
            calls = []
            def service(*args, **kwargs):
                raise ValueError("editor joined after planning")
            with patch.dict(SESSION["activate"].__globals__, PROC=runtime, service=service,
                            UNITS={unit: binary}, login_identity=lambda sid: login, processes=lambda: ({}, actions),
                            system=lambda *a: calls.append(a), MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}), \
                    patch("signal.alarm"):
                with self.assertRaisesRegex(ValueError, "editor joined"), fn(runtime, login, actions, {}, {}, []):
                    self.fail("service switch must not complete")
            self.assertFalse(any(op in ("restart", "stop") for op, *_ in calls))

    def test_editor_joins_at_freeze(self):
        switch = SESSION["switch"]
        unit = "anykeys-tray.service"
        login = fake_login("2")
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            group, proc = runtime / "tray", runtime / "42"
            group.mkdir()
            proc.mkdir()
            binary = runtime / "anykeys"
            binary.write_bytes(b"old")
            (proc / "exe").symlink_to(binary)
            (proc / "cmdline").write_bytes(os.fsencode(binary) + bytes(1))
            (proc / "stat").write_text("42 (tray)" + " 1" * 20)
            (proc / "cgroup").write_text("0::/tray")
            (proc / "environ").write_bytes(bytes(1).join(f"{key}=test".encode() for key in SESSION["KEYS"][:2]))
            (group / "cgroup.procs").write_text("42")
            calls = []
            def system(op, *args):
                calls.append(op)
                if op == "thaw":
                    (group / "cgroup.events").write_text("frozen 0")
                if op == "freeze":
                    (runtime / "43").mkdir()
                    (runtime / "43/comm").write_text("exe")
                    (group / "cgroup.procs").write_text("42 43")
                    (group / "cgroup.events").write_text("frozen 1")
                if op == "show":
                    if "FreezerState" in args:
                        return "frozen" if "freeze" in calls and "thaw" not in calls else "running"
                    return ("MainPID=42\nControlGroup=/tray\nActiveState=active\nDropInPaths=\n"
                            "FragmentPath=/usr/lib/systemd/user/anykeys-tray.service")
            with patch.dict(SESSION["service"].__globals__, PROC=runtime, GROUPS=runtime, system=system,
                            OLD={"anykeys": SESSION["digest"](binary)}, UNITS={unit: binary},
                            login_identity=lambda sid: login, processes=lambda: ({}, actions),
                            MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}), \
                    patch.dict(os.environ, {k: "test" for k in SESSION["KEYS"][:2]}), patch("signal.alarm"):
                actions = {unit: SESSION["service"](unit)}
                with self.assertRaises(ValueError), switch(runtime, login, actions, {}, {}, []):
                    self.fail("editor in frozen group")
                SESSION["recover"](runtime, login)
            self.assertEqual([op for op in calls if op != "show"], ["import-environment", "freeze", "thaw"])
            self.assertEqual(json.loads((runtime / "anykeys-transaction.json").read_text())["step"], "restored")

    def test_interrupted_active_record(self):
        recover = SESSION["recover"]
        with tempfile.TemporaryDirectory() as work:
            runtime = Path(work)
            active = runtime / "anykeys-active.json"
            info = runtime.stat()
            tx = SESSION["Transaction"](id=str(uuid.uuid4()), login=fake_login("2"),
                                        directory=[info.st_dev, info.st_ino], step="prepared",
                                        imported=False, attempts=[], moves=[], environment={})
            tx.private = runtime / ".recovery"
            tx.snapshot = None
            SESSION["checkpoint"](runtime / "anykeys-transaction.json", tx, "prepared")
            value = dict(transaction=tx["id"])
            publication = SESSION["rollback_publication"](tx, value, None)
            record = SESSION["pending_record"]
            foreign = runtime / "foreign"
            SESSION["write"](foreign, value)
            other = record(foreign)

            def replace_after_intent(path, intent):
                SESSION["write"](path, intent)
                foreign.rename(active)

            with patch.dict(recover.__globals__, _write_private=replace_after_intent), self.assertRaises(SESSION["JournalConflict"]):
                SESSION["write"](active, publication)
            self.assertIsNone(publication.result)
            self.assertEqual(record(active)[::2], other[::2])
            self.assertNotEqual(json.loads(tx.private.read_text())["active"], SESSION["fingerprint"](other))
        for prior in ("none", "same", "restarted", "stale", "broken"):
            with self.subTest(prior=prior), tempfile.TemporaryDirectory() as work:
                runtime = Path(work)
                active = runtime / "anykeys-active.json"
                journal = runtime / "anykeys-transaction.json"
                login = fake_login("2")
                unit = "anykeys.service"
                saved = {"pid": 42, "start": 10}
                previous = dict(transaction="before", login=login, services={unit: 42}, snapshots={unit: saved})
                if prior == "none":
                    previous = None
                tx = dict(format=1, id=str(uuid.uuid4()), login=login, previous_active=previous,
                          original={unit: dict(saved, sha="old")}, attempts=[unit], imported=False,
                          moves=[], environment={}, step="started " + unit)
                folder = runtime / tx["id"]
                folder.mkdir(mode=0o700)
                live = saved if prior != "stale" else dict(saved, start=11)
                if prior == "restarted":
                    live = dict(pid=77, start=15)
                    (runtime / "77").mkdir()
                    source = folder / "anykeys-hyprland"
                    source.write_bytes(b"old")
                    (runtime / "77/exe").symlink_to(source)
                    live["image"] = SESSION["file_id"](source)
                    (runtime / "77/stat").write_text("77 (test) " + "0 " * 19 + "15")
                    (runtime / "77/environ").write_bytes(b"")
                SESSION["write"](journal, tx)
                SESSION["write"](active, dict(transaction=tx["id"], services={unit: 99}))
                restore = unittest.mock.Mock(return_value=77 if prior == "restarted" else None)
                with patch.dict(recover.__globals__, login_identity=lambda sid: login, restore=restore, service=lambda *a, **k: live,
                                PROC=runtime, digest=lambda p: "old", UNITS={unit: Path("anykeys-hyprland")},
                                MIGRATION={"undo": lambda *a: None}):
                    if prior == "broken":
                        active.write_text("{")
                        with self.assertRaisesRegex(ValueError, "active record"):
                            recover(runtime, login)
                        restore.assert_called_once()
                        self.assertEqual(active.read_text(), "{")
                        self.assertEqual(json.loads(journal.read_text())["attempts"], [])
                        SESSION["write"](active, dict(transaction=tx["id"]))
                    if prior == "stale":
                        with self.assertRaises(ValueError):
                            recover(runtime, login)
                        self.assertNotEqual(json.loads(journal.read_text())["step"], "restored")
                        self.assertTrue(folder.exists())
                        continue
                    recover(runtime, login)
                    result = SESSION["active_record"](runtime)
                    recover(runtime, login)
                    restore.assert_called_once()
                    self.assertEqual(SESSION["active_record"](runtime), result)
                    if prior in ("none", "stale"):
                        self.assertIsNone(result)
                    else:
                        self.assertEqual(result, dict(previous, services={unit: live["pid"]}, snapshots={unit: live}))
                    self.assertEqual(json.loads(journal.read_text())["step"], "restored")

    def test_interrupted_freeze(self):
        switch = SESSION["switch"]
        main, tray = SESSION["UNITS"]
        login = fake_login("2")
        phases = ("environment restored", "restoring " + main, "restored " + main)
        cases = [(None, case) for case in ("missing", "ok", "multiple", "offline", "wrong-pid")]
        for phase in phases:
            cases.extend((phase, case) for case in ("missing", "null", "unit", "owner", "absent",
                                                    "version", "legacy-bad", "legacy", "ok"))
        cases.extend((phases[-1], case) for case in ("foreign-missing", "foreign-owner", "foreign-ok",
                                                      "foreign-legacy", "lie", "crash", "full"))
        for phase, case in cases:
            with self.subTest(phase=phase, case=case), tempfile.TemporaryDirectory() as work, patch.dict(
                    os.environ, HOME=work, ANYKEYS_LOGIN_START=str(login["start"])):
                runtime = Path(work)
                journal = runtime / "anykeys-transaction.json"
                pending = runtime / ".local/state/anykeys/pending.json"
                SESSION["write"](pending, dict(fake_login("1"), version="1.1.3"))
                boot = runtime / "sys/kernel/random/boot_id"
                boot.parent.mkdir(parents=True)
                boot.write_text(login["boot"])
                events = runtime / "tray/cgroup.events"
                events.parent.mkdir()
                events.write_text("frozen 0")
                actions = {main: dict(pid=42), tray: dict(pid=43, group="/tray", start=12)}
                units = {u: runtime / path.name for u, path in SESSION["UNITS"].items()}
                for unit, binary in units.items():
                    binary.write_text(unit)
                    exe = runtime / str(actions[unit]["pid"]) / "exe"
                    exe.parent.mkdir()
                    exe.symlink_to(binary)
                actions[tray]["image"] = SESSION["file_id"](units[tray])
                calls, restored = [], []
                def system(op, *args):
                    calls.append((op, *args))
                    if op == "show":
                        return "frozen" if events.read_text() == "frozen 1" else "running"
                    if op in ("freeze", "thaw"):
                        self.assertEqual(args, (tray,))
                        events.write_text("frozen 1" if op == "freeze" else "frozen 0")

                def interrupt(path, tx, step):
                    if step == "switching " + tray:
                        os._exit(73)
                    SESSION["checkpoint"](path, tx, step)

                undo = unittest.mock.Mock()
                with patch.dict(SESSION["recover"].__globals__, PROC=runtime, GROUPS=runtime, UNITS=units,
                                OLD={path.name: SESSION["digest"](path) for path in units.values()},
                                system=system, service=lambda unit, **kw: actions[unit],
                                login_identity=lambda *a, **kw: login, processes=lambda: ({}, actions),
                                restore=lambda runtime, unit, *a: restored.append(unit),
                                MIGRATION={"apply": lambda *a: None, "undo": undo}):
                    if case in ("multiple", "offline", "wrong-pid"):
                        def lookup(sid):
                            if ("freeze", tray) in calls:
                                if case == "offline":
                                    raise TimeoutError()
                                raise ValueError("two graphical sessions")
                            return login

                        def service(unit, **kw):
                            if kw.get("thaw") and case == "wrong-pid":
                                return dict(actions[unit], pid=44)
                            return actions[unit]

                        with patch.dict(SESSION["recover"].__globals__, login_identity=lookup, service=service):
                            with self.assertRaises(SESSION["LoginChanged"]), switch(runtime, login, actions, {}, {}, []):
                                self.fail()
                        self.assertIn(("freeze", tray), calls)
                        self.assertNotIn(("restart", tray), calls)
                        self.assertEqual(calls.count(("thaw", tray)), int(case != "wrong-pid"))
                        self.assertEqual(events.read_text(), "frozen 1" if case == "wrong-pid" else "frozen 0")
                        state = json.loads(SESSION["owner_record"](runtime).read_text())["state"]
                        self.assertEqual(state["frozen"], tray if case == "wrong-pid" else None)
                        self.assertEqual(state["attempts"], [main, tray])
                        self.assertFalse(restored)
                        undo.assert_not_called()
                        continue
                    child = os.fork()
                    if not child:
                        try:
                            with patch.dict(SESSION["recover"].__globals__, checkpoint=interrupt), \
                                    switch(runtime, login, actions, {}, {}, []):
                                pass
                        finally:
                            os._exit(1)
                    self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
                    owner = SESSION["owner_record"](runtime)
                    intent = json.loads(owner.read_text())
                    state = intent["state"]
                    self.assertEqual(state["step"], "freezing")
                    self.assertEqual(state["attempts"], [main])
                    self.assertEqual(state["switch_prefix"], [main])
                    self.assertEqual(state["frozen"], tray)
                    self.assertEqual(events.read_text(), "frozen 1")
                    recover = SESSION["recover"]
                    foreign = case.startswith("foreign-")
                    if phase:
                        if foreign:
                            SESSION["write"](journal, dict(id=str(uuid.uuid4())))
                            other = SESSION["pending_record"](journal)

                        def stop(path, tx, step):
                            failed.assert_called_once_with(tx, login)
                            SESSION["checkpoint"](path, tx, step)
                            if step == phase:
                                os._exit(74)

                        failed = unittest.mock.Mock(side_effect=OSError("thaw failed"))
                        child = os.fork()
                        if not child:
                            try:
                                with patch.dict(recover.__globals__, checkpoint=stop, thaw_original=failed):
                                    recover(runtime, login)
                            finally:
                                os._exit(1)
                        self.assertEqual(os.waitpid(child, 0)[1], 74 << 8)
                        intent = json.loads(owner.read_text())
                        state = intent["state"]
                        self.assertEqual(state["step"], phase)
                        self.assertEqual(state["switch_prefix"], [main])
                        self.assertEqual(state["attempts"], [] if phase == phases[-1] else [main])
                        self.assertEqual(state.get("completed", []), [main] if phase == phases[-1] else [])
                        self.assertEqual(state["frozen"], tray)
                        self.assertEqual(events.read_text(), "frozen 1")
                        self.assertEqual(intent["conflict"], foreign)
                        if not foreign:
                            self.assertEqual(json.loads(journal.read_text()), state)
                    self.assertEqual(intent["freeze_owner"], dict(unit=tray, **state["original"][tray]))
                    if case == "legacy-bad":
                        public = SESSION["Transaction"](state)
                        del public["directory"], public["frozen"]
                        with self.assertRaises(ValueError):
                            SESSION["validate_transaction"](public)
                    if "legacy" in case:
                        historical_owner(owner, journal=journal)
                        del intent["freeze_owner"], intent["freeze_version"]
                    if case in ("missing", "foreign-missing", "legacy-bad"):
                        del state["frozen"]
                    elif case == "null":
                        state["frozen"] = None
                    elif case == "unit":
                        state["frozen"] = main
                    elif case in ("owner", "foreign-owner"):
                        intent["freeze_owner"]["start"] += 1
                    elif case == "absent":
                        del intent["freeze_owner"]
                    elif case == "version":
                        del intent["freeze_version"]
                    if case in ("missing", "null", "unit", "foreign-missing"):
                        intent["progress"] = SESSION["rollback_progress"](state)
                        if intent["candidate"]:
                            intent["candidate"][1] = hashlib.sha256(SESSION["journal_bytes"](state)).hexdigest()
                        with self.assertRaises(ValueError):
                            SESSION["verify_freeze"](intent, None)
                    owner.write_bytes(SESSION["journal_bytes"](intent))
                    if case in ("crash", "full", "lie"):
                        def fault(path, tx, step):
                            self.assertEqual(step, "thawed")
                            if case == "crash":
                                os._exit(75)
                            raise OSError(28, "ENOSPC")

                        if case == "crash":
                            child = os.fork()
                            if not child:
                                try:
                                    with patch.dict(recover.__globals__, checkpoint=fault):
                                        recover(runtime, login)
                                finally:
                                    os._exit(1)
                            self.assertEqual(os.waitpid(child, 0)[1], 75 << 8)
                        elif case == "full":
                            with patch.dict(recover.__globals__, checkpoint=fault), self.assertRaisesRegex(ValueError, "ENOSPC"):
                                recover(runtime, login)
                        else:
                            with patch.dict(recover.__globals__, system=unittest.mock.Mock(
                                    side_effect=["frozen", None, "running"])), self.assertRaisesRegex(ValueError, "thaw"):
                                recover(runtime, login)
                        self.assertEqual(events.read_text(), "frozen 1" if case == "lie" else "frozen 0")
                        self.assertEqual(json.loads(owner.read_text()), intent)
                        if case == "lie":
                            with patch.dict(recover.__globals__, system=unittest.mock.Mock(return_value="running")):
                                with self.assertRaisesRegex(ValueError, "thaw"):
                                    recover(runtime, login)
                            self.assertEqual(json.loads(owner.read_text()), intent)
                    if case == "foreign-ok":
                        with self.assertRaises(SESSION["JournalConflict"]):
                            recover(runtime, login)
                        self.assertEqual(SESSION["pending_record"](journal), other)
                        self.assertEqual(events.read_text(), "frozen 0")
                        self.assertEqual([c for c in calls if c[0] != "show"], [("thaw", tray)])
                        self.assertIsNone(json.loads(owner.read_text())["freeze_owner"])
                    elif case not in ("ok", "legacy", "full", "crash", "lie"):
                        def snapshot():
                            return {path: SESSION["pending_record"](path) for path in (
                                journal, pending, events, runtime / "anykeys-active.json", *recovery_files(owner.parent),
                                *(SESSION["override_path"](runtime, unit) for unit in actions))}
                        before = snapshot()
                        for mode in (None, None, "login", "package"):
                            if mode:
                                self.assertEqual(SESSION["activate"](mode, "2", runtime),
                                                 16 if mode == "login" else 19)
                            else:
                                with self.assertRaises(ValueError):
                                    SESSION["recover"](runtime, login)
                            self.assertEqual(snapshot(), before)
                            self.assertFalse(calls or restored)
                            undo.assert_not_called()
                    else:
                        for _ in range(2):
                            SESSION["recover"](runtime, login)
                            self.assertEqual(events.read_text(), "frozen 0")
                            self.assertEqual(system("show", tray), "running")
                            self.assertEqual(SESSION["file_id"]((runtime / "43/exe").resolve()),
                                             state["original"][tray]["image"])
                            expected = [] if case == "crash" else [("thaw", tray)]
                            self.assertEqual([c for c in calls if c[0] != "show"], expected)
                            self.assertEqual(restored, [] if phase == phases[-1] else [main])
                            self.assertEqual(json.loads(journal.read_text())["step"], "restored")

    def test_manager_snapshot(self):
        verify = SESSION["verify_manager_environment"]
        expected = dict(XDG_CONFIG_HOME="old", XDG_DATA_HOME=None, WAYLAND_DISPLAY="")
        data = ["XDG_CONFIG_HOME=old", "WAYLAND_DISPLAY=", "OTHER=x=y"]
        before = dict(os.environ)
        with patch.dict(verify.__globals__, run=lambda *a: json.dumps(block)):
            block = dict(type="as", data=data)
            verify(expected)
            for block in (dict(type="s", data=data), dict(type="as", data={}),
                          *(dict(type="as", data=items) for items in (
                              data[1:], data[:1], data + ["XDG_DATA_HOME="],
                              data + ["XDG_CONFIG_HOME=new"], ["XDG_CONFIG_HOME=new", *data[1:]]))):
                with self.assertRaises(ValueError):
                    verify(expected)
        with patch.dict(verify.__globals__, run=unittest.mock.Mock(side_effect=TimeoutError)):
            with self.assertRaises(TimeoutError):
                verify(expected)
        self.assertEqual(before, dict(os.environ))

    def test_recovery_progress(self):
        self.check_progress((("moved", 75), ("importing", 73), ("environment restored", 74)))

    def test_publication_formats(self):
        verify = SESSION["verify_progress"]
        login = fake_login("2")
        prepared = dict(id=str(uuid.uuid4()), login=login, step="prepared", imported=False,
                        environment={}, moves=[], attempts=[])
        candidate = (123, 1, SESSION["journal_bytes"](prepared))
        for version in (None, 1, 2, 3):
            with self.subTest(prepared=version):
                saved = dict(state=prepared, candidate=SESSION["fingerprint"](candidate), conflict=False)
                if version:
                    saved.update(progress_version=version, progress=SESSION["rollback_progress"](prepared, version))
                self.assertTrue(verify(saved, candidate))
                self.assertFalse(verify(saved, None))
                for step in ("restored", "committed", "prepared"):
                    prior = dict(prepared, step=step, id=str(uuid.uuid4()))
                    public = (122, 1, SESSION["journal_bytes"](prior))
                    saved["previous"] = SESSION["fingerprint"](public)
                    if step == "prepared":
                        with self.assertRaises(ValueError):
                            verify(saved, public)
                    else:
                        self.assertFalse(verify(saved, public))
                    prior["id"] = prepared["id"]
                    public = (122, 1, SESSION["journal_bytes"](prior))
                    saved["previous"] = SESSION["fingerprint"](public)
                    with self.assertRaises(ValueError):
                        verify(saved, public)
        state = dict(login=login, step="imported", imported=True, environment={}, moves=[],
                     attempts=[], original={}, switch_prefix=[])
        snapshot = (123, 1, SESSION["journal_bytes"](state))
        for version in (None, 1, 2, 3):
            with self.subTest(version=version):
                saved = dict(state=state, candidate=SESSION["fingerprint"](snapshot), conflict=False)
                if version:
                    saved.update(progress_version=version, progress=SESSION["rollback_progress"](state, version))
                self.assertTrue(verify(saved, snapshot))
                for changed in (dict(login=dict(login, start=2)), dict(step="committed"),
                                dict(original={"extra": {}}), dict(switch_prefix=["unknown"])):
                    with self.assertRaises(ValueError):
                        verify(dict(saved, state=dict(state, **changed)), snapshot)
                conflict = dict(saved, conflict=True, candidate=None)
                if version in (2, 3):
                    self.assertFalse(verify(saved, (122, 1, b"previous")))
                    self.assertFalse(verify(saved, (122, 1, snapshot[2])))
                    self.assertFalse(verify(saved, (123, 1, snapshot[2] + b" ")))
                else:
                    for public in (None, (122, 1, snapshot[2]), (123, 1, snapshot[2] + b" ")):
                        with self.assertRaises(ValueError):
                            verify(saved, public)
                for invalid in (False, True, 1.0, 2.0, 3.0, "3", 0, 4):
                    with self.assertRaises(ValueError):
                        verify(dict(saved, progress_version=invalid), snapshot)
                if version == 3:
                    self.assertFalse(verify(conflict, snapshot))
                    for intent in (saved, conflict):
                        for public in (snapshot, (122, 1, b"previous"), (122, 1, snapshot[2])):
                            for invalid in (3.0, True, 4):
                                with self.assertRaises(ValueError):
                                    verify(dict(intent, progress_version=invalid), public)
                            for key, wrong in (("uid", True), ("uid", login["uid"] + 1),
                                               ("session", "3"), ("boot", str(uuid.uuid4())),
                                               ("start", True), ("start", 2)):
                                changed = dict(state, login=dict(login, **{key: wrong}))
                                with self.assertRaises(ValueError):
                                    verify(dict(intent, state=changed), public)
                            with self.assertRaises(ValueError):
                                verify(dict(intent, state=dict(state, step="committed")), public)
                    for changed in (dict(step="committed"), dict(login=dict(login, start=2)),
                                    dict(original={"extra": {}}), dict(switch_prefix=["unknown"])):
                        with self.assertRaises(ValueError):
                            verify(dict(conflict, state=dict(state, **changed)), snapshot)
                else:
                    with self.assertRaises(ValueError):
                        verify(conflict, snapshot)

    def check_progress(self, phases):
        switch, recover = SESSION["switch"], SESSION["recover"]
        login = fake_login("2")
        key = SESSION["KEYS"][0]
        migration = SESSION["MIGRATION"]
        for phase, exit_code in phases:
            cases = ("ok", "v2", "v2-login", "legacy", "v1", "v1-corrupt", "missing-input", "legacy-corrupt", "missing", "version", "mismatch")
            if phase == "moved":
                cases += ("lost-move", "changed-image", "changed-backup")
            else:
                cases += ("corrupt", "lost-env", "changed-value", "absent-value")
            if phase == "environment restored":
                cases += ("login", "bool-start", "bool-uid", "boot", "sid", "new-login", "stopped", "partial-ok", "late-stop")
            if phase == "committed":
                cases = ("late-inode", "public-bytes", "public-inode", "owner-lost", "public-lost",
                         "intent", "before-link", "after-link")
                cases += tuple(version + "/" + boundary for version in ("legacy", "v1", "v2")
                               for boundary in ("published", "public-inode", "intent", "before-link", "after-link",
                                                "intent-inode", "before-link-inode", "after-link-inode"))
            if phase.startswith("started "):
                cases = ("commit", "commit-rehashed", "candidate", "inode")
            for scenario in cases:
                version, _, case = scenario.rpartition("/")
                boundary = case.removesuffix("-inode")
                with self.subTest(phase=phase, case=scenario), tempfile.TemporaryDirectory() as work, patch.dict(
                        os.environ, HOME=work, XDG_CONFIG_HOME="", XDG_DATA_HOME="", ANYKEYS_LOGIN_START=str(login["start"])):
                    runtime = Path(work)
                    journal = runtime / "anykeys-transaction.json"
                    pending = runtime / ".local/state/anykeys/pending.json"
                    SESSION["write"](pending, dict(fake_login("1"), version="1.1.3"))
                    boot = runtime / "sys/kernel/random/boot_id"
                    boot.parent.mkdir(parents=True)
                    boot.write_text(login["boot"])
                    manager = runtime / "manager"
                    manager.write_text("old")
                    units = {u: runtime / path.name for u, path in SESSION["UNITS"].items()}
                    actions = {}
                    for pid, (unit, binary) in enumerate(units.items(), 42):
                        binary.write_text(unit)
                        exe = runtime / str(pid) / "exe"
                        exe.parent.mkdir()
                        exe.symlink_to(binary)
                        actions[unit] = dict(pid=pid)
                    calls, restored = [], []
                    undo = unittest.mock.Mock(wraps=migration["undo"])
                    launcher = runtime / ".config/autostart/anykeys.desktop"
                    plan = {}
                    if phase == "moved":
                        launcher.parent.mkdir(parents=True)
                        launcher.write_text("[Desktop Entry]\nType=Application\nName=AnyKeys for Hyprland\n"
                                            "TryExec=anykeys-hyprland\nExec=anykeys-hyprland --start\nTerminal=false\n")
                        plan = migration["plan"]()
                        self.assertEqual(plan, {str(launcher): migration["identity"](launcher)})

                    def system(op, *args):
                        calls.append((op, *args))
                        if op == "import-environment":
                            self.assertEqual(args, (key,))
                            manager.write_text("new")
                        if op == "set-environment":
                            self.assertEqual(args, (key + "=old",))
                            manager.write_text("old")

                    def stop(path, tx, step):
                        if phase == "importing" and step == "imported":
                            os._exit(73)
                        if step == "committed" and (version or boundary in ("intent", "before-link", "after-link")):
                            link = os.link
                            def interrupt(code):
                                if version:
                                    archive_generations(journal, runtime / "modern-evidence")
                                os._exit(code)

                            def private(*args):
                                SESSION["save_owner"](*args)
                                if version:
                                    # Install the old envelope before the public link.
                                    historical_owner(tx.private, version=version)
                                    tx.owner = SESSION["pending_record"](tx.private)
                                if boundary == "intent":
                                    interrupt(78)

                            def publish(src, dst, **kwargs):
                                public = link_destination(dst, kwargs) == journal
                                if public and boundary == "before-link":
                                    interrupt(79)
                                link(src, dst, **kwargs)
                                if public and boundary == "after-link":
                                    interrupt(80)

                            with patch.dict(recover.__globals__, save_owner=private), patch("os.link", publish):
                                SESSION["checkpoint"](path, tx, step)
                            interrupt(exit_code)
                        SESSION["checkpoint"](path, tx, step)
                        if step == phase and phase != "importing":
                            os._exit(exit_code)

                    with patch.dict(recover.__globals__, PROC=runtime, UNITS=units, system=system,
                                    read_manager_environment=lambda: {key: manager.read_text()},
                                    service=actions.__getitem__, processes=lambda: ({}, actions),
                                    login_identity=lambda *a, **kw: login,
                                    restore=lambda runtime, unit, *a: restored.append(unit),
                                    MIGRATION=dict(migration, undo=undo)):
                        child = os.fork()
                        if not child:
                            try:
                                with patch.dict(recover.__globals__, checkpoint=stop), switch(
                                        runtime, login, actions, plan, {key: "old"}, [key]):
                                    self.assertEqual(manager.read_text(), "new")
                                    if phase != "committed":
                                        raise ValueError("force rollback")
                            finally:
                                os._exit(1)
                        switched = phase == "committed" or phase.startswith("started ")
                        importing = phase == "importing" or switched
                        code = {"intent": 78, "before-link": 79, "after-link": 80}.get(boundary, exit_code)
                        self.assertEqual(os.waitpid(child, 0)[1], code << 8)
                        owner = SESSION["owner_record"](runtime)
                        intent = json.loads(owner.read_text())
                        state = intent["state"]
                        legacy = version or case.split("-")[0]
                        if not version:
                            self.assertEqual(intent["progress_version"], 3)
                        if legacy in ("legacy", "v1", "v2"):
                            if not version:
                                intent = historical_owner(owner, journal=journal, version=legacy)
                                state = intent["state"]
                            self.assertEqual(intent.get("progress_version"), {"legacy": None, "v1": 1, "v2": 2}[legacy])
                            self.assertNotIn("owner_id", intent)
                            for path in (owner, journal):
                                self.assertIsNone(SESSION["generation"](path)[0])

                        def replace_public(record):
                            SESSION["write"](journal, json.loads(record[2]))
                            self.assertNotEqual(record[0], journal.stat().st_ino)
                            self.assertEqual(record[2], journal.read_bytes())

                        def rejected(paths=()):
                            def snapshot():
                                return {path: SESSION["pending_record"](path) for path in (
                                    journal, pending, manager, *paths, runtime / "anykeys-active.json", *recovery_files(owner.parent),
                                    *(SESSION["override_path"](runtime, unit) for unit in units))}
                            before = snapshot()
                            for mode in (None, None, "login", "package"):
                                if mode:
                                    self.assertEqual(SESSION["activate"](mode, "2", runtime),
                                                     16 if mode == "login" else 19)
                                else:
                                    with self.assertRaises(ValueError):
                                        recover(runtime, login)
                                self.assertEqual(snapshot(), before)
                                self.assertFalse(calls or restored)
                                undo.assert_not_called()

                        if boundary in ("intent", "before-link", "after-link", "published"):
                            self.assertEqual(state["step"], "committed")
                            public = SESSION["pending_record"](journal)
                            linked = boundary in ("after-link", "published")
                            claim = working(journal)
                            if boundary == "before-link":
                                self.assertIsNone(public)
                                public = SESSION["pending_record"](claim / "saved")
                            self.assertEqual(SESSION["fingerprint"](public),
                                             intent["candidate" if linked else "previous"])
                            self.assertEqual(json.loads(public[2])["step"],
                                             "committed" if linked else "started anykeys-tray.service")
                            if case.endswith("-inode"):
                                replace_public(public)
                            if case.endswith("-inode") or (not linked and version in ("legacy", "v1")):
                                # These older envelopes cannot prove rollback inputs across a gap.
                                rejected(tuple(recovery_files(claim)) if claim and claim.exists() else ())
                                continue
                            for _ in range(2):
                                recover(runtime, login)
                                self.assertEqual(json.loads(journal.read_text())["step"],
                                                 "committed" if linked else "restored")
                                self.assertEqual(manager.read_text(), "new" if linked else "old")
                                self.assertEqual(restored, [] if linked else list(reversed(units)))
                                self.assertEqual(calls, [] if linked else [("set-environment", key + "=old")])
                                self.assertEqual(undo.call_count, 0 if linked else 1)
                                self.assertIsNone(SESSION["owner_record"](runtime))
                            if linked:
                                retired, = owner.parent.glob(".anykeys-retired-*-owner")
                                self.assertEqual(json.loads(retired.read_bytes()), intent)
                                original = SESSION["pending_record"](journal)
                                journal.rename(runtime / "original-public")
                                stripped = dict(state)
                                del stripped["directory"]
                                SESSION["write"](journal, stripped)
                                rejected((runtime / "original-public",))
                                replace_public(original)
                                rejected()
                            continue
                        self.assertEqual(state, json.loads(journal.read_text()))
                        self.assertEqual(state["step"], phase)
                        self.assertIs(state["imported"], importing)
                        self.assertEqual(state["attempts"], list(units) if phase == "environment restored" or switched else [])
                        self.assertEqual(set(state["copies"]), set(units))
                        self.assertEqual(set(state["staged"]), set(units))
                        self.assertEqual(manager.read_text(), "new" if importing else "old")
                        paths = []
                        if phase == "moved":
                            [(name, destination, image)] = state["moves"]
                            backup = Path(destination)
                            paths = [launcher, backup]
                            self.assertFalse(launcher.exists())
                            self.assertEqual({name: image}, plan)
                            self.assertEqual(migration["identity"](backup), image)
                        if case in ("login", "v2-login"):
                            state["login"]["start"] += 1
                        elif case in ("bool-start", "bool-uid", "sid", "boot"):
                            field, value = {"bool-start": ("start", True), "bool-uid": ("uid", True),
                                            "sid": ("session", ""), "boot": ("boot", "broken")}[case]
                            state["login"][field] = value
                            with self.assertRaises(ValueError):
                                SESSION["validate_login"](state["login"])
                        elif case.startswith("commit"):
                            state["step"] = "committed"
                            if case == "commit-rehashed":
                                intent["progress"] = SESSION["rollback_progress"](state)
                        elif case == "candidate":
                            intent["candidate"][1] = "0" * 64
                        elif case == "inode":
                            intent["candidate"][0] = True
                        if case == "missing":
                            del intent["progress"]
                        elif case == "version":
                            del intent["progress_version"]
                        elif case == "mismatch":
                            intent["progress"]["imported"] = int(importing)
                        elif case == "missing-input":
                            del state["moves" if phase == "moved" else "environment"]
                        elif case == "changed-image":
                            state["moves"][0][2][1] += 1
                        elif case == "changed-backup":
                            state["moves"][0][1] += ".other"
                        elif case == "lost-env" or case == "v1-corrupt" and importing:
                            state["environment"] = {}
                        elif case in ("changed-value", "absent-value"):
                            state["environment"][key] = None if case == "absent-value" else "other"
                        elif phase == "moved" and (case == "lost-move" or case.endswith("corrupt")):
                            state["moves"].clear()
                        elif case.endswith("corrupt"):
                            if importing:
                                state["imported"] = False
                            else:
                                state["completed"] = [state["attempts"].pop()]
                                self.assertEqual(state["completed"], ["anykeys-tray.service"])
                        owner.write_bytes(SESSION["journal_bytes"](intent))
                        if case == "public-bytes":
                            journal.write_bytes(journal.read_bytes() + b" ")
                        elif case == "public-inode":
                            replace_public(SESSION["pending_record"](journal))
                        elif case in ("owner-lost", "public-lost"):
                            displaced = runtime / "displaced"
                            (owner if case == "owner-lost" else journal).rename(displaced)
                            paths.append(displaced)
                        if case == "late-inode":
                            release = SESSION["release_images"]
                            before = {p: SESSION["pending_record"](p) for p in (*recovery_files(owner.parent), pending)}
                            def replace_public(directory, tx):
                                SESSION["write"](journal, state)
                                release(directory, tx)
                            with patch.dict(recover.__globals__, release_images=replace_public):
                                with self.assertRaises(SESSION["JournalConflict"]):
                                    recover(runtime, login)
                            self.assertEqual(before, {p: SESSION["pending_record"](p) for p in before})
                            self.assertFalse(calls or restored)
                            undo.assert_not_called()
                            continue
                        if case in ("stopped", "partial-ok", "late-stop"):
                            main, tray = units
                            def interrupt_restore(runtime, unit, *args):
                                if unit == main:
                                    raise OSError("second restore interrupted")
                                restored.append(unit)
                            with patch.dict(recover.__globals__, restore=interrupt_restore), self.assertRaises(ValueError):
                                recover(runtime, login)
                            self.assertEqual(json.loads(journal.read_text())["completed"], [tray])
                            if case != "partial-ok":
                                def stop_tray(*args):
                                    actions[tray] = dict(pid=0)
                                if case == "stopped":
                                    stop_tray()
                                with patch.dict(recover.__globals__, restore_active=stop_tray), self.assertRaises(ValueError):
                                    recover(runtime, login)
                                self.assertNotEqual(json.loads(journal.read_text())["step"], "restored")
                                self.assertTrue(owner.exists())
                                for path in units.values():
                                    self.assertTrue((owner.parent / path.name).exists())
                                self.assertEqual(restored, [tray] if case == "stopped" else [tray, main])
                            else:
                                recover(runtime, login)
                                recover(runtime, login)
                                self.assertEqual(restored, [tray, main])
                                self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                            continue
                        if case == "new-login":
                            for _ in range(2):
                                current = dict(login, start=login["start"] + 1)
                                with patch.dict(recover.__globals__, login_identity=lambda sid: current):
                                    recover(runtime, current)
                                self.assertFalse(restored)
                                self.assertEqual(calls, [("daemon-reload",)] * len(units))
                                self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                            continue
                        if case in ("ok", "legacy", "v1", "v2"):
                            for _ in range(2):
                                recover(runtime, login)
                                self.assertEqual(manager.read_text(), "old")
                                self.assertEqual(calls, [("set-environment", key + "=old")] if importing else [])
                                self.assertEqual(restored, list(reversed(units)) if phase == "environment restored" else [])
                                if phase == "moved":
                                    self.assertEqual(migration["identity"](launcher), plan[str(launcher)])
                                    self.assertFalse(backup.exists())
                                    undo.assert_called_once()
                                self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                            continue

                        rejected(paths)

    def test_switch_prefix(self):
        units = list(SESSION["UNITS"])
        validate = SESSION["validate_transaction"]
        phases = [("imported", 0), ("freezing", 1), ("committed", 2)]
        phases.extend((action + " " + unit, count)
                      for count, unit in enumerate(units, 1) for action in ("switching", "started"))
        for step, count in phases:
            with self.subTest(step=step):
                tx = SESSION["Transaction"](format=1, id=str(uuid.uuid4()), login=fake_login("2"),
                                            original={u: {"pid": 0} for u in units}, environment={}, imported=True,
                                            attempts=units[:count], step=step)
                tx.private = True
                if step in ("freezing", "switching anykeys-tray.service"):
                    tray = "anykeys-tray.service"
                    tx["original"][tray] = dict(pid=43, sha=SESSION["OLD"]["anykeys"])
                    for marker in (None, units[0], False):
                        tx["frozen"] = marker
                        with self.assertRaises(ValueError):
                            validate(tx)
                    tx["frozen"] = tray
                self.assertEqual(validate(tx), units[:count])
                tx["switch_prefix"] = units[:count]
                validate(tx)
                tx["switch_prefix"] = units[:(count + 1) % 3]
                with self.assertRaises(ValueError):
                    validate(tx)

        main, tray = units
        partial = SESSION["Transaction"](format=1, id=str(uuid.uuid4()), login=fake_login("2"),
                                         original={u: {"pid": 0} for u in units}, environment={}, imported=False,
                                         switch_prefix=units, step="restoring " + main,
                                         attempts=[main], completed=[tray])
        partial.private = True
        validate(partial)
        for attempts, completed in ((units, [tray]), ([main], []), ([main, main], [tray]),
                                    ([main], [tray, tray]), (units[::-1], [])):
            with self.subTest(attempts=attempts, completed=completed):
                partial.update(attempts=attempts, completed=completed)
                with self.assertRaises(ValueError):
                    validate(partial)

    def check_cleanup_transfer(self, runtime, current, states, boundary, fault):
        """Start with real claims, a staged override and one old process image."""
        dispatch, record = SESSION["dispatch"], SESSION["pending_record"]
        pending = SESSION["deferred_path"]()
        SESSION["write_deferred"](pending, json.loads(pending.read_bytes()), record(pending))
        initial = record(pending)
        journal = runtime / "anykeys-transaction.json"
        active = runtime / "anykeys-active.json"
        receipt = runtime / ".anykeys-cleanup"
        claim = pending.with_name(".pending-claim")
        unit = "anykeys.service"
        binary = runtime / "anykeys-hyprland"
        binary.write_bytes(b"image")
        exe = runtime / "42/exe"
        exe.parent.mkdir()
        exe.hardlink_to(binary)
        actions = {unit: states[unit]}
        calls = []

        def write(path, data, **kwargs):
            if path == receipt:
                calls.append("receipt")
                if boundary == "full":
                    raise OSError(28, "receipt full")
                if boundary == "before":
                    os._exit(73)
            result = SESSION["write"](path, data, **kwargs)
            if path == receipt and boundary == "published":
                os._exit(73)
            return result

        def move(parent, src, dst, target=None):
            SESSION["move_exclusive"](parent, src, dst, target)
            if boundary == "final" and dst.startswith(".anykeys-cleaned-"):
                if fault == "active":
                    active.rename(runtime / "original-active")
                    active.write_bytes((runtime / "original-active").read_bytes())
                else:
                    displace()
            if ((boundary == "released" and src == ".recovery" and dst.endswith("-owner"))
                    or (boundary == "moved" and src == pending.name and dst == "saved")
                    or (boundary == "removed" and dst.startswith(".pending-removed-"))
                    or (boundary == "finished" and dst.startswith(".anykeys-cleaned-"))):
                os._exit(73)

        def displace():
            calls.append("displace")
            before = record(journal)
            if fault == "bytes":
                journal.write_bytes(before[2] + b" ")
                self.assertEqual(record(journal)[0], before[0])
            else:
                journal.rename(runtime / "original-commit")
                if fault == "inode":
                    journal.write_bytes(before[2])
                    self.assertNotEqual(record(journal)[0], before[0])
                    self.assertEqual(record(journal)[2], before[2])
                else:
                    self.assertEqual(fault, "absent")
                    self.assertFalse(journal.exists())

        remove = SESSION["Created"].remove
        def release(item):
            remove(item)
            if receipt.exists() and ((boundary == "release" and item.path.name == ".recovery")
                                     or (boundary == "image" and item.path.name == binary.name)):
                displace()

        def change(*args, **kwargs):
            if boundary in ("original", "identity", "proof", "ready"):
                os._exit(73)
            return SESSION["change_pending"](*args, **kwargs)

        link = os.link
        def result_link(src, dst, **kwargs):
            link(src, dst, **kwargs)
            if boundary == "removed" and dst.endswith("-result") and json.loads(Path(src).read_bytes()).get("transaction"):
                os._exit(73)

        with patch("os.link", result_link), patch.dict(dispatch.__globals__, PROC=runtime, UNITS={unit: binary},
                        processes=lambda **kw: (states, {} if kw.get("ready") else actions),
                        write=write, move_exclusive=move, change_pending=change), \
                patch.object(SESSION["Created"], "remove", release):
            if boundary in ("full", "release", "image", "final"):
                self.assertNotEqual(dispatch("login", "2", runtime), 0)
                self.assertEqual(calls, ["receipt"] if boundary == "full" or fault == "active" else ["receipt", "displace"])
            else:
                pid = os.fork()
                if not pid:
                    try:
                        dispatch("login", "2", runtime)
                    finally:
                        os._exit(74)
                self.assertEqual(os.waitpid(pid, 0)[1], 73 << 8)

        tx = json.loads((journal if journal.exists() else runtime / "original-commit").read_bytes())
        self.assertEqual(tx["step"], "committed")
        folder = runtime / tx["id"]
        owner = folder / ".recovery"
        retained = boundary in ("full", "before", "published", "release", "image")
        self.assertEqual(owner.exists(), retained)
        self.assertEqual(receipt.exists(), boundary not in ("full", "before", "finished", "final"))
        if retained:
            self.assertEqual(SESSION["file_id"](folder / binary.name), tx["copies"][unit])
            self.assertEqual(SESSION["file_id"](folder / unit), tx["staged"][unit])
        if boundary == "moved":
            claim = working(pending)
            self.assertFalse(pending.exists())
            self.assertEqual(record(claim / "saved")[::2], initial[::2])
        elif boundary in ("removed", "finished", "final"):
            SESSION["check_removal"](pending, tx)
        else:
            self.assertEqual(record(pending), initial)
        if boundary == "moved" and fault.startswith("linked-"):
            fault = fault.removeprefix("linked-")
            SESSION["recover_pending"](pending, journal)
            self.assertTrue(pending.samefile(claim / "saved"))
        if fault.startswith("io/") or fault in ("next", "reuse", "bound", "restart", "resume", "full-transfer",
                     "same-start", "failed-manager", "different-boot", "ready-retry", "bad-record"):
            other = dict(current, session="2" if fault == "reuse" else "3", start=current["start"] + 1)
            proc = runtime / "456"
            proc.mkdir()
            live = {"anykeys.service": {"pid": 82}, "anykeys-tray.service": {"pid": 83}}
            notify = unittest.mock.Mock()
            switches = unittest.mock.Mock(wraps=SESSION["switch"])
            with patch.dict(dispatch.__globals__, login_identity=lambda *a, **k: other,
                            compositor=lambda *a: proc, started=lambda p: 222,
                            manager_environment=lambda *_: {"WAYLAND_DISPLAY": "wayland-3"},
                            read_manager_environment=lambda: {"WAYLAND_DISPLAY": "wayland-3"},
                            processes=lambda **kw: (live, {}), tray_owner=lambda: 83,
                            channel_owned=lambda channel, pid: "456" in channel.name and pid == 82,
                            notify_deferred=notify, switch=switches):
                intent = runtime / (".anykeys-handoff-" + tx["id"])
                archive = runtime / (".anykeys-prior-" + tx["id"])
                if fault.startswith("io/"):
                    _, edge, timing, interruption = fault.split("/")
                    fired = runtime / "interrupted"
                    def stop(name, when):
                        if (name, when) == (edge, timing) and not fired.exists():
                            fired.touch()
                            if interruption == "exit":
                                os._exit(73)
                            raise OSError(28, "test disk full")

                    def checkpoint_write(path, data, **kwargs):
                        name = None
                        if path.name == ".recovery" and isinstance(data, SESSION["InitialOwner"]):
                            name = "owner"
                        elif path == journal:
                            name = data["step"]
                        elif path == active:
                            name = "active"
                        elif path == receipt:
                            name = "receipt"
                        stop(name, "before")
                        result = SESSION["write"](path, data, **kwargs)
                        stop(name, "after")
                        return result

                    def complete(*args):
                        stop("cleanup", "before")
                        result = SESSION["finish_cleanup"](*args)
                        stop("cleanup", "after")
                        return result

                    def transfer(path, *args):
                        if path == intent:
                            stop("handoff", "before")
                        result = SESSION["publish_evidence"](path, *args)
                        if path == intent:
                            stop("handoff", "after")
                        return result

                    pid = os.fork()
                    if not pid:
                        try:
                            with patch.dict(dispatch.__globals__, write=checkpoint_write, _write_private=checkpoint_write,
                                            finish_cleanup=complete, publish_evidence=transfer):
                                rc = dispatch("login", other["session"], runtime)
                                os._exit(73 if rc != 0 and fired.exists() else 74)
                        finally:
                            os._exit(75)
                    self.assertEqual(os.waitpid(pid, 0)[1], 73 << 8)
                    self.assertTrue(fired.exists())
                    if not pending.exists():
                        SESSION["check_removal"](pending, json.loads(journal.read_bytes()))
                    else:
                        self.assertEqual(record(pending)[::2], initial[::2])
                    self.assertTrue(archive.exists() or receipt.exists())
                    results = [dispatch("login", other["session"], runtime) for _ in range(2)]
                    self.assertEqual(results[-1], 0, (fault, results))
                    updated = json.loads(journal.read_bytes())
                    self.assertEqual((updated["login"], updated["step"]), (other, "committed"))
                    self.assertNotEqual(tx["id"], updated["id"])
                    self.assertEqual(json.loads(active.read_bytes())["transaction"], updated["id"])
                    self.assertEqual(json.loads(active.read_bytes())["snapshots"], live)
                    self.assertFalse(pending.exists() or receipt.exists() or SESSION["owner_record"](runtime))
                    count = switches.call_count
                    self.assertEqual(dispatch("login", other["session"], runtime), 0)
                    self.assertEqual(switches.call_count, count)
                    self.assertEqual(json.loads(journal.read_bytes()), updated)
                    notify.assert_not_called()
                    return
                if fault == "ready-retry":
                    with patch.dict(dispatch.__globals__, channel_owned=lambda *_: False):
                        self.assertNotEqual(dispatch("login", other["session"], runtime), 0)
                    self.assertEqual(record(pending)[::2], initial[::2])
                    self.assertNotEqual(json.loads(journal.read_bytes())["step"], "committed")
                    notify.assert_not_called()
                    for _ in range(2):
                        self.assertEqual(dispatch("login", other["session"], runtime), 0)
                        committed = json.loads(journal.read_bytes())
                        self.assertEqual((committed["login"], committed["step"]), (other, "committed"))
                        self.assertEqual(json.loads(active.read_bytes())["snapshots"], live)
                        self.assertEqual(switches.call_count, 2)
                        self.assertFalse(pending.exists() or receipt.exists())
                        notify.assert_not_called()
                    return
                if fault in ("same-start", "different-boot", "failed-manager"):
                    before = [record(f) for f in (pending, journal, active, receipt)]
                    if fault == "failed-manager":
                        with patch.dict(dispatch.__globals__, manager_environment=unittest.mock.Mock(side_effect=OSError)):
                            self.assertEqual(SESSION["activate"]("login", other["session"], runtime), SESSION["RETRY"])
                    else:
                        invalid = dict(other, start=current["start"]) if fault == "same-start" else dict(other, boot=str(uuid.uuid4()))
                        with patch.dict(dispatch.__globals__, login_identity=lambda *a, **k: invalid):
                            self.assertNotEqual(dispatch("login", other["session"], runtime), 0)
                    self.assertEqual([record(f) for f in (pending, journal, active, receipt)], before)
                    self.assertFalse(intent.exists() or archive.exists())
                    switches.assert_not_called()
                if fault in ("restart", "resume", "full-transfer", "bound"):
                    def publish(path, *args):
                        if path == intent and fault == "full-transfer":
                            raise OSError(28, "no space")
                        result = SESSION["publish_evidence"](path, *args)
                        if path == intent and fault == "restart":
                            os._exit(73)
                        if path == intent and fault == "bound":
                            dispatch.__globals__["login_identity"] = lambda *a, **k: current
                        return result

                    def handoff(*args):
                        result = SESSION["prepare_handoff"](*args)
                        if fault == "resume":
                            os._exit(73)
                        return result

                    with patch.dict(dispatch.__globals__, prepare_handoff=handoff, publish_evidence=publish):
                        if fault in ("restart", "resume"):
                            pid = os.fork()
                            if not pid:
                                try:
                                    dispatch("login", other["session"], runtime)
                                finally:
                                    os._exit(74)
                            self.assertEqual(os.waitpid(pid, 0)[1], 73 << 8)
                        else:
                            self.assertNotEqual(dispatch("login", other["session"], runtime), 0)
                    self.assertEqual(json.loads(journal.read_bytes()), tx)
                    self.assertEqual(intent.exists(), fault != "full-transfer")
                    self.assertEqual(archive.exists(), fault == "resume")
                    self.assertEqual(receipt.exists(), fault != "resume")
                    switches.assert_not_called()
                for _ in range(2):
                    self.assertEqual(dispatch("login", other["session"], runtime), 0)
                    updated = json.loads(journal.read_bytes())
                    self.assertNotEqual(tx["id"], updated["id"])
                    self.assertEqual(updated["predecessor"], tx["id"])
                    proof = json.loads(intent.read_bytes())
                    self.assertEqual(proof["successor"], updated["id"])
                    self.assertEqual(proof["previous"], current)
                    self.assertEqual(proof["target"], other)
                    self.assertEqual(proof["original"], tx["pending"])
                    self.assertEqual(json.loads(archive.read_bytes())["transaction"], tx["id"])
                    self.assertEqual(updated["login"], other)
                    self.assertEqual(updated["step"], "committed")
                    self.assertEqual(json.loads(active.read_bytes())["transaction"], updated["id"])
                    self.assertEqual(json.loads(active.read_bytes())["snapshots"], live)
                    self.assertFalse(pending.exists() or receipt.exists() or owner.exists())
                    self.assertEqual(switches.call_count, 1)
                    notify.assert_not_called()
                if fault == "bad-record":
                    # The exact evidence inode is part of the receipt.
                    original = intent.with_suffix(".original")
                    intent.rename(original)
                    intent.write_bytes(original.read_bytes())
                    intent.chmod(0o400)
                    self.assertFalse(intent.samefile(original))
                    saved = [record(f) for f in (journal, active, original, intent)]
                    for _ in range(2):
                        self.assertNotEqual(dispatch("login", other["session"], runtime), 0)
                        self.assertEqual([record(f) for f in (journal, active, original, intent)], saved)
                        self.assertEqual(switches.call_count, 1)
                        notify.assert_not_called()
            return
        if boundary in ("original", "moved") and fault != "ok":
            displace()
        if boundary == "proof":
            proof = record(receipt)
            if fault in ("missing", "foreign"):
                receipt.rename(runtime / "original-receipt")
                if fault == "foreign":
                    receipt.write_bytes(proof[2])
                    self.assertNotEqual(record(receipt)[0], proof[0])
            elif fault == "lost-pending":
                pending.rename(pending.with_name("displaced"))
            else:
                data = json.loads(proof[2])
                key, _, part = fault.partition(".")
                if key == "login":
                    data[key][part] = dict(uid=True, session="other", start=True, boot=str(uuid.uuid4()))[part]
                elif part:
                    index = int(part)
                    data[key][index] = "0" * 64 if index == 3 else data[key][index] + 1
                elif key == "transaction":
                    data[key] = str(uuid.uuid4())
                else:
                    data["version"] = True if key == "bool" else 1.0
                receipt.write_bytes(SESSION["journal_bytes"](data))
        blocked = {name: unittest.mock.Mock(side_effect=AssertionError(name))
                   for name in ("switch", "notify_deferred", "system")}
        with patch.dict(dispatch.__globals__, **blocked):
            if fault == "ok":
                for _ in range(2):
                    self.assertEqual(dispatch("login", "2", runtime), 0)
                    self.assertFalse(pending.exists() or receipt.exists() or owner.exists())
                    self.assertTrue((runtime / (".anykeys-cleaned-" + tx["id"])).exists())
                return
            blocked.update({name: unittest.mock.Mock(side_effect=AssertionError(name))
                            for name in ("change_pending", "finish_recovered_pending")})
            if boundary != "ready":
                blocked["manager_environment"] = unittest.mock.Mock(side_effect=AssertionError)
            with patch.dict(dispatch.__globals__, **blocked):
                if boundary == "identity":
                    def identity(*args, **kwargs):
                        displace()
                        return current
                    with patch.dict(dispatch.__globals__, login_identity=identity):
                        self.assertNotEqual(dispatch("login", "2", runtime), 0)
                    self.assertEqual(calls, ["displace"])
                if boundary == "ready":
                    if fault == "process":
                        states[unit] = dict(pid=77)
                    elif fault == "channel":
                        dispatch.__globals__["channel_owned"] = lambda *a: False
                    else:
                        dispatch.__globals__["modules"] = lambda *a, **k: True
                paths = [journal, active, receipt, owner, folder / binary.name, folder / unit]
                if boundary != "moved" or pending.exists():
                    paths.append(claim / "saved")
                protected = [record(p) for p in paths]
                for _ in range(2):
                    self.assertNotEqual(dispatch("login", "2", runtime), 0)
                    self.assertEqual([record(p) for p in paths], protected)
                    if boundary == "moved":
                        self.assertTrue(pending.samefile(claim / "saved"))
                        self.assertEqual(record(pending)[::2], initial[::2])
                        # Only relinking the original inode may advance ctime.
                        if claim / "saved" not in paths:
                            paths.append(claim / "saved")
                            protected.append(record(pending))
                    elif fault != "lost-pending" and boundary != "final":
                        self.assertEqual(record(pending), initial)
                    else:
                        self.assertFalse(pending.exists())
                for mock in blocked.values():
                    mock.assert_not_called()

    def test_new_login_commit(self):
        self.check_displaced_source("anykeys-active.json")
        self.check_displaced_source("anykeys-active.json", removal=True)
        self.check_displaced_source("pending.json", removal=True)
        self.check_displaced_source("pending.json", removal=True, checked=True)
        self.check_progress((("started anykeys-tray.service", 76), ("committed", 77)))
        fn = SESSION["activate"]
        timeouts = ("once", "permanent", "session", "pending", "journal")
        faults = [(op, case) for op in ("daemon-reload", "show") for case in timeouts]
        logind_errors = ("show-user", "show-session", "show-user-down", "show-session-down")
        crashes = ("active-moved", "active-linked", "started anykeys.service", "committed",
                   "foreign-started", "foreign-committed", "foreign-active", "foreign-linked")
        races = ("ready-inode", "ready-uuid", "ready-bytes", "active-foreign",
                 "after-active", "before-commit", "after-commit", "retire-commit", "during-cleanup")
        rollback_faults = ("false-completion", "rollback-tail-missing", "prefix-absent", "prefix-type", "prefix-order",
                           "prefix-duplicate", "prefix-unknown", "overlap", "duplicate-completed")
        public_faults = ("owner-lost", "public-tail", "public-ambiguous")
        foreign_active = {"array": [1], "string": "other", "null": None,
                          "other-id": {"transaction": str(uuid.uuid4())}}
        conflicts = (*((case, "committed") for case in public_faults),
                     *((case, "foreign-committed") for case in rollback_faults),
                     ("prefix-started", "foreign-started"), *((case, "foreign-committed") for case in foreign_active), ("missing", "foreign-started"),
                     ("missing-first", "foreign-committed"), ("rollback-missing", "foreign-committed"),
                     ("lost-import", "foreign-started"), ("lost-import", "foreign-committed"))
        controls = (("short", "foreign-started"), ("legacy", "foreign-started"), ("legacy", "foreign-linked"))
        proof_faults = ("bool", "float", "transaction", "foreign", "missing", "lost-pending",
                        *("login." + k for k in ("uid", "session", "start", "boot")),
                        *(f"{name}.{i}" for name in ("parent", "owner_id", "committed", "active", "pending")
                          for i in range(2 if name in ("parent", "owner_id") else 4)))
        transfer = [(("proof", fault), "transfer") for fault in proof_faults]
        transfer += [((boundary, "ok"), "transfer") for boundary in
                     ("before", "full", "published", "released", "removed", "finished", "moved")]
        transfer += [((boundary, fault), "transfer") for boundary in
                     ("original", "identity", "moved", "image", "release") for fault in ("inode", "bytes", "absent")]
        transfer += [(("moved", "linked-" + fault), "transfer") for fault in ("inode", "bytes", "absent")]
        transfer += [((b, f), "transfer") for b in ("released", "moved", "removed") for f in ("next", "linked-next" if b == "moved" else "reuse")]
        transfer += [(("released", fault), "transfer") for fault in
                     ("restart", "resume", "bound", "full-transfer", "same-start", "different-boot",
                      "failed-manager", "ready-retry", "bad-record")]
        transfer += [((b, "next"), "transfer") for b in ("before", "published", "full")]
        transfer += [(("moved", "resume"), "transfer"), (("removed", "restart"), "transfer")]
        transfer += [(("released", f"io/{edge}/{timing}/{interruption}"), "transfer")
                     for edge in ("handoff", "owner", "prepared", "active", "committed", "receipt", "cleanup")
                     for timing in ("before", "after") for interruption in ("exit", "space")]
        transfer += [(("ready", fault), "transfer") for fault in ("process", "mode", "channel")]
        transfer += [(("final", fault), "transfer") for fault in ("inode", "bytes", "absent", "active")]
        for replace in (*controls, *conflicts, *crashes, *((mode, case) for mode in ("login", "package") for case in crashes[4:]), ("partial", "foreign-committed"), *(("resume", case) for case in crashes[:4]), *races, *logind_errors, *faults, "cutoff", "addressed", "first-map", "revision", "codes", "import-error", "migration-error", False, True, "failure", "late", "commit", "cleanup", "cleanup-token", "cleanup-moved", "cleanup-linked", "cleanup-journal", "cleanup-foreign", "claim-race", "unlink-race", "recovery", "budget", "alarm",
                        *transfer, "cleanup-active", "cleanup-linked-active", "cleanup-moved-active", "cleanup-release",
                        "prepared", "logind", "logind-down", "reboot", "restart", "after-multiple", *timeouts):
            with self.subTest(case=replace), tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
                fault, replace = replace if isinstance(replace, tuple) else (None, replace)
                runtime = Path(work)
                proc = runtime / "123"
                proc.mkdir()
                pending = runtime / ".local/state/anykeys/pending.json"
                previous = dict(fake_login("1"), version="1.1.3")
                SESSION["write"](pending, previous)
                current = fake_login("2")
                if replace == "after-multiple":
                    previous.update(logins=[["1", 1], ["2", 2]], reason=10)
                    SESSION["write"](pending, previous)
                    current.update(boot=previous["boot"], start=3)
                states = {"anykeys.service": {"pid": 42}, "anykeys-tray.service": {"pid": 43}}
                def modules(proc, images, cache, ready=False):
                    SESSION["write"](cache, {})
                    if replace == "first-map":
                        return SESSION["lua_expected"]()
                    if replace in ("revision", "codes"):
                        data = dict(revision="first", codes=[38, 39])
                        if ready:
                            data[replace] = "second" if replace == "revision" else [39]
                        return data
                    if ready and replace in races[:3]:
                        substitute()
                    if ready and replace == "failure":
                        raise ValueError("verification failed")
                    if ready and replace is True:
                        SESSION["write"](pending, previous | {"reason": 99})
                    return False
                active_path = runtime / "anykeys-active.json"
                prior = dict(transaction="previous", login=current, snapshots=states,
                             services={u: entry["pid"] for u, entry in states.items()})
                if replace == "commit" or replace in crashes:
                    SESSION["write"](active_path, prior)
                published = []
                foreign = []
                record = SESSION["pending_record"]

                def substitute():
                    prior_record = record(journal)
                    value = json.loads(prior_record[2])
                    self.assertTrue(value["step"].startswith("started ") or value["step"] == "committed")
                    if replace == "ready-uuid":
                        value["id"] = str(uuid.uuid4())
                    if replace == "ready-bytes":
                        journal.write_bytes(prior_record[2] + b" ")
                    else:
                        SESSION["write"](journal, value)
                    foreign.append(record(journal))
                    self.assertEqual(foreign[0][0] == prior_record[0], replace == "ready-bytes")

                def write(path, data, **kwargs):
                    if path == journal and data["step"] == "committed" and replace == "before-commit":
                        substitute()
                    if path.name == "anykeys-transaction.json" and data["step"] == "committed" and replace == "commit":
                        raise OSError("commit failed")
                    result = SESSION["write"](path, data, **kwargs)
                    if path == journal and data["step"] == "committed" and replace == "after-commit":
                        raise OSError("after committed")
                    if path == active_path and data != prior:
                        if replace == "after-active":
                            substitute()
                        if replace == "active-foreign":
                            SESSION["write"](active_path, dict(data))
                            foreign.append(record(active_path))
                        published.append(data["transaction"])
                        if replace == "late":
                            SESSION["write"](pending, previous | {"reason": 99})
                    return result
                with patch.dict(fn.__globals__, CUTOFF=runtime / "cutoff", DEFERRED=runtime / "rows",
                                write=write, service=lambda unit, **k: states[unit],
                                login_identity=lambda *a, **k: current, manager_environment=lambda *_: {}, read_manager_environment=dict,
                                compositor=lambda *a: proc, started=lambda p: 100, installed_images=lambda: {},
                                modules=modules, run=lambda *a: "{}", system=lambda *a: None, tray_owner=lambda: 43,
                                processes=lambda **kw: (states, {}), channel_owned=lambda *a: True,
                                MIGRATION={"apply": lambda *a: None, "undo": lambda *a: None}), \
                        patch.object(Path, "is_socket", return_value=True), patch("signal.alarm"):
                    journal = runtime / "anykeys-transaction.json"
                    if replace == "transfer":
                        self.check_cleanup_transfer(runtime, current, states, *fault)
                        continue
                    if replace in crashes:
                        target = active_path if "active" in replace else journal
                        saved = runtime / ("." + target.name + ".claim") / "saved"
                        initial = record(pending)
                        link = os.link

                        def crash_move(src, dst, *args):
                            SESSION["move_saved"](src, dst, *args)
                            if src == target and replace != "active-linked":
                                intent = json.loads(SESSION["owner_record"](runtime).read_text())
                                step = intent["state"]["step"]
                                if target == active_path or step == replace.removeprefix("foreign-") or (
                                        replace == "foreign-started" and step == "started anykeys.service"):
                                    os._exit(73)

                        def crash_link(src, dst, **kwargs):
                            link(src, dst, **kwargs)
                            if link_destination(dst, kwargs) == journal and replace == "foreign-linked" and json.loads(journal.read_text())["step"] == "committed":
                                os._exit(73)
                            if link_destination(dst, kwargs) == active_path and replace == "active-linked":
                                os._exit(73)

                        actions = {u: {"pid": 0} for u in states}
                        if fault in (*rollback_faults, *public_faults):
                            boot = runtime / "sys/kernel/random/boot_id"
                            boot.parent.mkdir(parents=True)
                            boot.write_text(current["boot"])
                            actions = states
                            units = {u: runtime / path.name for u, path in SESSION["UNITS"].items()}
                            for unit, binary in units.items():
                                binary.write_text(unit)
                                exe = runtime / str(states[unit]["pid"]) / "exe"
                                exe.parent.mkdir()
                                exe.symlink_to(binary)
                            fn.__globals__.update(PROC=runtime, UNITS=units)

                        if actions is not states:
                            prior.update(snapshots=actions, services={u: 0 for u in actions})
                            SESSION["write"](active_path, prior)

                        def crash_processes(**kwargs):
                            return states, {} if kwargs.get("ready") else actions

                        migration = runtime / "migrated"
                        def apply(plan, record_move, reload):
                            if (fault, replace) not in conflicts:
                                return
                            record_move("source", "backup", {}, False)
                            migration.touch()
                            record_move("source", "backup", {}, True)

                        child = os.fork()
                        if not child:
                            try:
                                with patch.dict(fn.__globals__["MIGRATION"], apply=apply), patch.dict(SESSION["move_saved"].__globals__, move_saved=crash_move), patch("os.link", crash_link), patch.dict(
                                        fn.__globals__, processes=crash_processes, service=actions.__getitem__):
                                    fn("login", "2", runtime)
                            finally:
                                os._exit(1)
                        self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
                        self.assertEqual(target.exists(), replace in ("active-linked", "foreign-linked"))
                        saved = working(target) / "saved"
                        self.assertTrue(saved.exists())
                        restored = []
                        def restore(runtime, unit, *args):
                            restored.append(unit)
                            if fault == "partial" and len(restored) == 1:
                                raise OSError("tray failed")

                        with patch.dict(fn.__globals__, restore=restore, service=lambda unit, **kw: actions[unit]):
                            if fault in public_faults:
                                progress = SESSION["progress"]
                                def stop_after_environment(*args):
                                    progress(*args)
                                    if args[2] == "environment restored":
                                        os._exit(73)
                                child = os.fork()
                                if not child:
                                    try:
                                        with patch.dict(fn.__globals__, progress=stop_after_environment,
                                                        restore=lambda *a: os._exit(74)):
                                            SESSION["recover"](runtime, current)
                                    finally:
                                        os._exit(1)
                                self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
                                owner = SESSION["owner_record"](runtime)
                                state = json.loads(journal.read_text())
                                self.assertEqual(state, json.loads(owner.read_text())["state"])
                                self.assertEqual(state["step"], "environment restored")
                                self.assertEqual(state["switch_prefix"], list(states))
                                self.assertEqual(state["attempts"], list(states))
                                self.assertEqual(state.get("completed", []), [])
                                self.assertIsNone(working(target))
                                displaced = runtime / "saved-owner"
                                owner.rename(displaced)
                                self.assertIsNone(SESSION["owner_record"](runtime))
                                self.assertEqual(state["attempts"].pop(), "anykeys-tray.service")
                                if fault != "owner-lost":
                                    del state["directory"]
                                if fault == "public-ambiguous":
                                    del state["switch_prefix"]
                                SESSION["write"](journal, state)
                                def observations():
                                    return {p: record(p) for p in (journal, displaced, active_path, pending,
                                            migration, *recovery_files(owner.parent),
                                            *(SESSION["override_path"](runtime, unit) for unit in states))}
                                before = observations()
                                self.assertEqual(before[pending], initial)
                                self.assertTrue(migration.exists())
                                self.assertEqual(set(state["copies"]), set(states))
                                self.assertEqual(set(state["staged"]), set(states))
                                system, undo = unittest.mock.Mock(), unittest.mock.Mock()
                                load = unittest.mock.Mock(wraps=SESSION["public_transaction"])
                                with patch.dict(fn.__globals__, system=system, public_transaction=load), patch.dict(
                                        fn.__globals__["MIGRATION"], undo=undo):
                                    for mode in (None, None, "login", "package"):
                                        if mode:
                                            self.assertEqual(fn(mode, "2", runtime), 16 if mode == "login" else 19)
                                        else:
                                            with self.assertRaises(SESSION["JournalConflict"]):
                                                SESSION["recover"](runtime, current)
                                        load.assert_called_once_with(before[journal], runtime)
                                        load.reset_mock()
                                        self.assertEqual(observations(), before)
                                        self.assertIsNone(SESSION["owner_record"](runtime))
                                        self.assertIsNone(working(target))
                                        self.assertEqual(restored, [])
                                        system.assert_not_called()
                                        undo.assert_not_called()
                                continue
                            if replace.startswith("foreign-"):
                                original = record(saved)
                                SESSION["write"](saved, json.loads(original[2]))
                                foreign_record = record(saved)
                                self.assertNotEqual(original[0], foreign_record[0])
                                self.assertEqual(original[2], foreign_record[2])
                                owner = SESSION["owner_record"](runtime)
                                if fault == "legacy":
                                    historical_owner(owner, journal=journal)
                                    saved = working(journal) / "saved"
                                    intent = json.loads(owner.read_text())
                                    self.assertEqual(intent["state"].pop("switch_prefix"),
                                                     list(states)[:1 if replace == "foreign-started" else 2])
                                    # Generate the old layout together with its original candidate.
                                    payload = SESSION["journal_bytes"](intent["state"])
                                    intent["candidate"][1] = hashlib.sha256(payload).hexdigest()
                                    intent["progress_version"] = 2
                                    del intent["progress"]["state_sha256"]
                                    if replace == "foreign-linked":
                                        journal.write_bytes(payload)
                                    owner.write_bytes(SESSION["journal_bytes"](intent))
                                if fault in (*rollback_faults, "short", "rollback-missing"):
                                    progress = SESSION["progress"]
                                    def interrupt(*args):
                                        progress(*args)
                                        if args[2] == "environment restored" and fault != "rollback-missing":
                                            os._exit(73)
                                    child = os.fork()
                                    if not child:
                                        try:
                                            with patch.dict(fn.__globals__, progress=interrupt,
                                                            restore=lambda *a: os._exit(74)):
                                                SESSION["recover"](runtime, current)
                                        finally:
                                            os._exit(1)
                                    restoring = fault == "rollback-missing"
                                    self.assertEqual(os.waitpid(child, 0)[1], (74 if restoring else 73) << 8)
                                    state = json.loads(owner.read_text())["state"]
                                    self.assertEqual(state["step"], "restoring anykeys-tray.service" if restoring
                                                     else "environment restored")
                                    self.assertIs(state["imported"], False)
                                    prefix = list(states)[:1 if fault == "short" else 2]
                                    self.assertEqual(state["switch_prefix"], prefix)
                                    self.assertEqual(state["attempts"], prefix)
                                    self.assertEqual(state.get("completed", []), [])
                                if (fault, replace) in conflicts:
                                    calls = []
                                    def undo(moves, reload):
                                        self.assertEqual(moves, [["source", "backup", {}]])
                                        migration.rename(runtime / "original")
                                        moves.clear()

                                    invalid = fault not in foreign_active
                                    if invalid:
                                        intent = json.loads(owner.read_text())
                                        state = intent["state"]
                                        if fault == "false-completion":
                                            state["completed"] = [state["attempts"].pop()]
                                            self.assertEqual(state["completed"], ["anykeys-tray.service"])
                                        elif fault == "rollback-tail-missing":
                                            self.assertEqual(state["attempts"].pop(), "anykeys-tray.service")
                                        elif fault == "prefix-absent":
                                            del state["switch_prefix"]
                                        elif fault == "prefix-type":
                                            state["switch_prefix"] = "invalid"
                                        elif fault == "prefix-order":
                                            state["switch_prefix"].reverse()
                                        elif fault == "prefix-duplicate":
                                            state["switch_prefix"].append("anykeys.service")
                                        elif fault == "prefix-unknown":
                                            state["switch_prefix"][-1] = "unknown.service"
                                        elif fault == "prefix-started":
                                            self.assertEqual(state["step"], "started anykeys.service")
                                            state["switch_prefix"] = list(states)
                                        elif fault == "overlap":
                                            state["completed"] = ["anykeys.service"]
                                        elif fault == "duplicate-completed":
                                            state["completed"] = [state["attempts"].pop()] * 2
                                        elif fault == "lost-import":
                                            self.assertIs(state["imported"], True)
                                            state["imported"] = False
                                        else:
                                            self.assertEqual(state["attempts"].pop(0), "anykeys.service")
                                        owner.write_bytes(SESSION["journal_bytes"](intent))
                                    else:
                                        SESSION["write"](active_path, foreign_active[fault])
                                    active_before = record(active_path)
                                    owner_before = record(owner)
                                    def resources():
                                        return {p: record(p) for p in (*recovery_files(owner.parent), migration,
                                                *(SESSION["override_path"](runtime, unit) for unit in states))}
                                    before = resources()
                                    if fault in rollback_faults:
                                        self.assertEqual(set(state["copies"]), set(states))
                                        self.assertEqual(set(state["staged"]), set(states))
                                    intent_keys = json.loads(owner.read_text())["state"]["environment"]
                                    with patch.dict(fn.__globals__, system=lambda *a: calls.append(a)), patch.dict(
                                            fn.__globals__["MIGRATION"], undo=undo):
                                        for mode in (None, None, "login", "package"):
                                            if mode:
                                                self.assertEqual(fn(mode, "2", runtime), 16 if mode == "login" else 19)
                                            else:
                                                with self.assertRaises(ValueError):
                                                    SESSION["recover"](runtime, current)
                                            self.assertEqual(record(active_path), active_before)
                                            self.assertEqual(record(saved), foreign_record)
                                            self.assertEqual(record(pending), initial)
                                            self.assertFalse(journal.exists())
                                            self.assertEqual(migration.exists(), invalid)
                                            self.assertEqual((runtime / "original").exists(), not invalid)
                                            self.assertEqual(restored, [] if invalid else list(reversed(states)))
                                            if invalid:
                                                self.assertEqual(record(owner), owner_before)
                                                self.assertEqual(resources(), before)
                                                self.assertFalse(calls)
                                            else:
                                                self.assertEqual(json.loads(owner.read_text())["state"]["step"], "restored")
                                                self.assertEqual(calls, [("unset-environment", *intent_keys)])
                                    continue
                                expected = list(reversed(states))
                                if replace == "foreign-started":
                                    expected = ["anykeys.service"]
                                if replace == "foreign-linked":
                                    expected = []
                                for attempt in range(3 if fault == "partial" else 2):
                                    if fault in ("login", "package"):
                                        self.assertEqual(fn(fault, "2", runtime), 16 if fault == "login" else 19)
                                    else:
                                        with self.assertRaises(ValueError):
                                            SESSION["recover"](runtime, current)
                                    self.assertEqual(record(saved), foreign_record)
                                    self.assertEqual(record(pending), initial)
                                    self.assertEqual(restored, expected + (expected[:1] if attempt and fault == "partial" else []))
                                    state = json.loads(owner.read_text())["state"]
                                    self.assertEqual(state["id"], owner.parent.name)
                                    if replace == "foreign-linked":
                                        self.assertEqual(state["step"], "committed")
                                        self.assertEqual(SESSION["active_record"](runtime)["transaction"], state["id"])
                                    elif fault == "partial" and not attempt:
                                        self.assertEqual(state["switch_prefix"], list(states))
                                        self.assertEqual(state["completed"], ["anykeys.service"])
                                        self.assertEqual(state["attempts"], expected[:1])
                                    else:
                                        self.assertEqual(state["step"], "restored")
                                        self.assertFalse(state["imported"] or state["attempts"])
                                        self.assertEqual(SESSION["active_record"](runtime),
                                                         None if replace == "foreign-active" else prior)
                                continue
                            if fault == "resume":
                                self.assertEqual(fn("login", "2", runtime), 15)
                                self.assertEqual(record(pending), initial)
                            for _ in range(2):
                                SESSION["recover"](runtime, current)
                                self.assertEqual(record(pending), initial)
                                self.assertEqual(SESSION["active_record"](runtime), prior)
                                self.assertIsNone(working(target))
                                self.assertIsNone(SESSION["owner_record"](runtime))
                                self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                                self.assertEqual(restored, list(reversed(list(states)[:1 if replace.startswith("started") else 2])))
                        self.assertEqual(fn("login", "2", runtime), 0)
                        self.assertFalse(pending.exists())
                        self.assertEqual(SESSION["active_record"](runtime)["transaction"], json.loads(journal.read_text())["id"])
                        continue
                    if replace in races:
                        initial = record(pending)
                        calls = []
                        restores = []

                        retire = SESSION["Created"].remove
                        linked = []

                        def fail_retire(item):
                            entry = item.path
                            if (replace == "retire-commit" and not linked and journal.exists()
                                    and entry.exists() and entry.samefile(journal) and json.loads(journal.read_text())["step"] == "committed"):
                                linked.append(record(journal)[::2])
                                raise OSError("retirement after link")
                            return retire(item)

                        def intercept(src, dst, *args):
                            SESSION["move_saved"](src, dst, *args)
                            if src == pending and replace == "during-cleanup":
                                substitute()

                        def processes(**kwargs):
                            return states, {} if kwargs.get("ready") else {u: {"pid": 0} for u in states}

                        with patch.dict(fn.__globals__, processes=processes, service=lambda u: {"pid": 0},
                                        system=lambda *a: calls.append(a),
                                        restore=lambda runtime, unit, *a: restores.append(unit)), patch.dict(SESSION["move_saved"].__globals__, move_saved=intercept), patch.object(SESSION["Created"], "remove", fail_retire):
                            result = fn("login", "2", runtime)
                        self.assertNotEqual(result, 0)
                        self.assertEqual([a[1] for a in calls if a[0] == "start"], list(states))
                        if replace in ("after-commit", "retire-commit", "during-cleanup"):
                            self.assertEqual(restores, [])
                            self.assertEqual(record(pending)[::2], initial[::2])
                            self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                            if replace in ("after-commit", "retire-commit"):
                                if replace == "retire-commit":
                                    self.assertEqual(linked, [record(journal)[::2]])
                                self.assertEqual(json.loads(active_path.read_text())["transaction"],
                                                 json.loads(journal.read_text())["id"])
                                with patch.dict(fn.__globals__, switch=unittest.mock.Mock(side_effect=AssertionError)):
                                    self.assertEqual(fn("login", "2", runtime), 0)
                                self.assertFalse(pending.exists())
                            else:
                                self.assertEqual(record(journal), foreign[0])
                                with patch.dict(fn.__globals__, switch=unittest.mock.Mock(side_effect=AssertionError)):
                                    self.assertEqual(fn("login", "2", runtime), 16)
                                self.assertEqual(record(pending)[::2], initial[::2])
                            continue
                        self.assertEqual(restores, list(reversed(states)))
                        self.assertEqual(record(pending), initial)
                        if replace == "active-foreign":
                            self.assertEqual(record(active_path), foreign[0])
                        else:
                            self.assertFalse(active_path.exists())
                            self.assertEqual(record(journal), foreign[0])
                            with patch.dict(fn.__globals__, switch=unittest.mock.Mock(side_effect=AssertionError)):
                                self.assertEqual(fn("login", "2", runtime), 16)
                            self.assertEqual(record(journal), foreign[0])
                            self.assertEqual(record(pending), initial)
                        continue
                    if replace in (*logind_errors, "logind", "logind-down", "reboot", "restart"):
                        clock = [0]
                        manager = unittest.mock.Mock(return_value={})
                        queries = []
                        original = SESSION["pending_record"](pending)
                        def query(*args):
                            if args[0] != "/usr/bin/loginctl":
                                return "{}"
                            target = "show-session" if str(replace).startswith("show-session") else "show-user"
                            if args[1] == target:
                                queries.append(clock[0])
                                if len(queries) == 1 or replace.endswith("-down"):
                                    if replace in logind_errors:
                                        raise sp.CalledProcessError(1, args)
                                    clock[0] += 3
                                    raise sp.TimeoutExpired(args, 3)
                            if args[1] == "show-user":
                                return "2"
                            return (f"User={os.getuid()}\nClass=user\nType=wayland\nActive=yes\nRemote=no\n"
                                    "Desktop=Hyprland\nTimestampMonotonic=100")
                        def wait(delay):
                            clock[0] += delay
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            self.assertFalse(published or journal.exists() or manager.called)
                        with patch.dict(fn.__globals__, DEADLINE=17, manager_environment=manager, run=query,
                                        login_identity=SESSION["login_identity"]), patch("time.sleep", wait), \
                                patch("time.monotonic", lambda: clock[0]):
                            if replace in ("reboot", "restart"):
                                # Package lookup fails before the user can confirm logind.
                                fresh = runtime / "fresh"
                                fresh.mkdir()
                                with patch.dict(os.environ, HOME=str(fresh), ANYKEYS_LOGIN_START="100"):
                                    pending = fresh / ".local/state/anykeys/pending.json"
                                    self.assertEqual(fn("package", "2", runtime), 12)
                                    deferred = json.loads(pending.read_text())
                                    old = SESSION["login_identity"]("2")
                                    self.assertEqual(deferred, dict(old, version="1.1.3", reason=12))
                                    original = SESSION["pending_record"](pending)
                                    self.assertEqual(fn("login", "2", runtime), 0)
                                    self.assertEqual(SESSION["pending_record"](pending), original)
                                    self.assertFalse(manager.called or published)
                                    current = dict(old, start=101)
                                    if replace == "reboot":
                                        current.update(boot=str(uuid.uuid4()), start=1)
                                    with patch.dict(fn.__globals__, login_identity=lambda *a, **k: current):
                                        result = SESSION["dispatch"]("login", "2", runtime)
                            else:
                                result = SESSION["dispatch"]("login", None, runtime)
                                if replace.endswith("-down"):
                                    if replace in logind_errors:
                                        self.assertEqual((result, queries, clock[0]), (18, [i / 2 for i in range(18)], 8.5))
                                    else:
                                        self.assertEqual((result, queries, clock[0]), (18, [0, 3.5, 7], 10))
                                    self.assertEqual(SESSION["pending_record"](pending), original)
                                    self.assertFalse(manager.called or published or journal.exists())
                                    continue
                                self.assertEqual(queries[:2], [0, .5 if replace in logind_errors else 3.5])
                                current = SESSION["login_identity"]("2")
                        self.assertEqual((result, manager.call_count, len(published)), (0, 1, 1))
                        self.assertEqual(SESSION["active_record"](runtime)["login"], current)
                        self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                        self.assertFalse(pending.exists())
                        continue
                    if replace in ("cutoff", "addressed"):
                        cutoff = fn.__globals__["CUTOFF"]
                        if replace == "cutoff":
                            cutoff.write_text("100\n")
                        else:
                            current.update(boot=real_boot_login("2")["boot"])
                            with patch.dict(ACTIVATE["activate"].__globals__, DEFERRED=runtime / "rows"):
                                ACTIVATE["defer_groups"]([(os.getuid(), "2", False, 100)])
                        original = SESSION["pending_record"](pending)
                        current.update(start=100)
                        self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 0)
                        self.assertEqual(SESSION["pending_record"](pending), original)
                        self.assertFalse(journal.exists() or active_path.exists() or published)
                        current.update(start=101)
                        self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 0)
                        self.assertEqual(len(published), 1)
                        self.assertEqual(SESSION["active_record"](runtime)["login"], current)
                        self.assertFalse(pending.exists())
                        continue
                    if replace == "first-map":
                        original = SESSION["pending_record"](pending)
                        expected = dict(active=True, leader=67, codes=[38, 39], revision=str(uuid.uuid4()))
                        def query_map(*args):
                            if args[-1] == "--lua-expected":
                                return "{" if broken else json.dumps(expected)
                            return "{}"
                        with patch.dict(fn.__globals__, lua_files=lambda: (), run=query_map):
                            broken = True
                            self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 13)
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            self.assertFalse(journal.exists() or active_path.exists() or published)
                            broken = False
                            self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 0)
                        self.assertEqual(len(published), 1)
                        self.assertEqual(SESSION["active_record"](runtime)["login"], current)
                        self.assertFalse(pending.exists())
                        continue
                    if replace == "prepared":
                        tx = dict(format=1, id=str(uuid.uuid4()), login=current, original={}, copies={}, staged={},
                                  moves=[], attempts=[], environment={}, imported=False, previous_active=None,
                                  step="prepared")
                        SESSION["write"](journal, tx)
                        original = SESSION["pending_record"](pending)
                        def fail_restore(path, data):
                            if path == journal and data["step"] == "restored":
                                raise OSError(28, "full")
                            write(path, data)
                        with patch.dict(fn.__globals__, write=fail_restore):
                            self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 16)
                        self.assertEqual(SESSION["pending_record"](pending), original)
                        self.assertEqual(json.loads(journal.read_text()), tx)
                        self.assertFalse(published)
                        self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 0)
                        self.assertFalse(pending.exists())
                        self.assertEqual(len(published), 1)
                        self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                        continue
                    if replace in ("revision", "codes"):
                        original = SESSION["pending_record"](pending)
                        self.assertEqual(fn("login", "2", runtime), 15)
                        self.assertEqual(SESSION["pending_record"](pending), original)
                        self.assertFalse(published or active_path.exists())
                        self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                        continue
                    if replace in ("import-error", "migration-error"):
                        target = "daemon-reload" if replace == "migration-error" else "import-environment"
                        failures = []
                        def fail_switch(*args):
                            if journal.exists() and args[0] == target:
                                failures.append(args[0])
                                raise sp.CalledProcessError(1, ["/usr/bin/systemctl", "--user", *args])
                        migration = {"apply": lambda plan, record, reload: reload(), "undo": lambda *a: None}
                        with patch.dict(fn.__globals__, system=fail_switch, MIGRATION=migration), patch("time.sleep") as pause:
                            self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 15)
                            pause.assert_not_called()
                        self.assertEqual(failures, [target])
                        self.assertFalse(published)
                        self.assertEqual(json.loads(journal.read_text())["step"], "restored")
                        continue
                    if replace in timeouts:
                        original = SESSION["pending_record"](pending)
                        clock = [0]
                        manager = unittest.mock.Mock(return_value={})
                        calls = []
                        def command(*args):
                            if args[0] != (fault or "daemon-reload"):
                                return
                            calls.append(args)
                            self.assertEqual(manager.call_count, len(calls))
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            if replace != "once" or len(calls) == 1:
                                clock[0] += 3
                                if fault:
                                    raise sp.CalledProcessError(1, ["/usr/bin/systemctl", "--user", *args])
                                raise sp.TimeoutExpired(["/usr/bin/systemctl", "--user", *args], 3)
                            if fault == "show":
                                return ("MainPID=0\nControlGroup=\nDropInPaths=\nActiveState=inactive\n"
                                        "FragmentPath=/usr/lib/systemd/user/anykeys.service")
                        def inspect_units(**kw):
                            if fault == "show" and not journal.exists() and len(calls) < manager.call_count:
                                SESSION["service"]("anykeys.service")
                            return states, {}
                        def pause(delay):
                            clock[0] += delay
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            self.assertFalse(journal.exists() or active_path.exists())
                            if replace == "session":
                                current.update(session="3")
                            if replace == "pending":
                                SESSION["write"](pending, previous | {"reason": 99})
                            if replace == "journal":
                                SESSION["write"](journal, {"step": "moving"})
                        with patch.dict(fn.__globals__, DEADLINE=17, manager_environment=manager, system=command, processes=inspect_units,
                                        login_identity=lambda *a, **k: current.copy()), \
                                patch("time.monotonic", lambda: clock[0]), patch("time.sleep", pause):
                            result = SESSION["dispatch"]("login", "2", runtime)
                        if replace == "once":
                            self.assertEqual((result, len(calls), len(published)), (0, 2, 1))
                            self.assertFalse(pending.exists())
                            self.assertEqual(SESSION["active_record"](runtime)["login"], current)
                            self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                            continue
                        self.assertFalse(published or active_path.exists())
                        if replace == "pending":
                            self.assertEqual(json.loads(pending.read_text()), previous | {"reason": 99})
                        else:
                            self.assertEqual(SESSION["pending_record"](pending), original)
                        if replace == "journal":
                            self.assertEqual(json.loads(journal.read_text()), {"step": "moving"})
                        else:
                            self.assertFalse(journal.exists())
                        if replace == "permanent":
                            self.assertEqual((result, len(calls), clock[0]), (18, 3, 10))
                            self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 0)
                            self.assertEqual(len(published), 1)
                        else:
                            self.assertEqual((result, len(calls)), (12, 1))
                        continue
                    if replace in ("claim-race", "unlink-race"):
                        retire = SESSION["retire_claim"]
                        foreign = pending.with_name("foreign")
                        foreign.write_text("concurrent")
                        inode = foreign.stat().st_ino
                        def claim(src, dst, *args):
                            if src == pending and replace == "claim-race":
                                os.replace(foreign, pending)
                            SESSION["move_saved"](src, dst, *args)
                        def retiring(folder, *args, **kwargs):
                            if folder.parent == pending.parent and replace == "unlink-race" and not kwargs.get("conflict"):
                                os.replace(foreign, pending)
                            retire(folder, *args, **kwargs)
                        with patch.dict(SESSION["move_saved"].__globals__, move_saved=claim), patch.dict(fn.__globals__, retire_claim=retiring):
                            self.assertEqual(fn("login", "2", runtime), 15)
                        self.assertEqual(pending.stat().st_ino, inode)
                        self.assertEqual(pending.read_text(), "concurrent")
                        self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                        continue
                    def check_active_conflict(before_release=None):
                        committed = record(journal)
                        original_active = before_release or record(active_path)
                        self.assertEqual(json.loads(committed[2])["active_token"], SESSION["pending_token"](original_active))
                        owner = SESSION["owner_record"](runtime)
                        if before_release:
                            self.assertIsNotNone(owner)
                            owner_snapshot = record(owner)
                        else:
                            self.assertIsNone(owner)
                            active_path.rename(runtime / "original-active")
                            active_path.write_bytes(original_active[2])
                        replacement = record(active_path)
                        self.assertNotEqual(original_active[0], replacement[0])
                        self.assertEqual(original_active[2], replacement[2])
                        blocked = {name: unittest.mock.Mock(side_effect=AssertionError(name)) for name in
                                   ("switch", "change_pending", "finish_recovered_pending", "manager_environment", "notify_deferred")}
                        with patch.dict(fn.__globals__, **blocked):
                            for _ in range(2):
                                self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 16)
                                self.assertEqual(record(active_path), replacement)
                                self.assertEqual(record(journal), committed)
                                self.assertEqual(record(pending)[::2], original[::2])
                                if before_release:
                                    self.assertEqual(record(owner), owner_snapshot)
                                if replace in ("cleanup-active", "cleanup-release"):
                                    self.assertEqual(record(pending), original)
                                else:
                                    self.assertTrue(claim.samefile(pending))
                        for mock in blocked.values():
                            mock.assert_not_called()

                    if replace == "cleanup-release":
                        original = record(pending)
                        displaced = runtime / "original-active"
                        remove = SESSION["Created"].remove
                        captured = []

                        def swap_at_release(item):
                            remove(item)
                            if item.path.name == ".recovery" and json.loads(journal.read_text())["step"] == "committed":
                                captured.append(record(active_path))
                                active_path.rename(displaced)
                                active_path.write_bytes(displaced.read_bytes())

                        with patch.object(SESSION["Created"], "remove", swap_at_release):
                            self.assertEqual(fn("login", "2", runtime), 16)
                        self.assertTrue(displaced.exists())
                        before_release, = captured
                        check_active_conflict(before_release)
                        continue

                    if replace in ("cleanup-moved", "cleanup-linked", "cleanup-journal", "cleanup-foreign",
                                   "cleanup-moved-active", "cleanup-linked-active"):
                        original = SESSION["pending_record"](pending)
                        claim = pending.with_name(".pending-claim") / "saved"
                        def interrupt(src, dst, *args):
                            nonlocal claim
                            if src == pending:
                                claim = working(pending) / "saved"
                            if src == pending and dst == claim:
                                time.sleep(.01)
                            SESSION["move_saved"](src, dst, *args)
                            if src == pending and dst == claim:
                                raise KeyboardInterrupt
                        # Simulate process death, which also skips the finally block.
                        recover = SESSION["recover_pending"]
                        def during_start(*args):
                            if replace.startswith("cleanup-linked") or not claim.exists():
                                return recover(*args)
                        dispatch = SESSION["dispatch"]
                        with patch.dict(SESSION["move_saved"].__globals__, move_saved=interrupt), patch.dict(fn.__globals__, recover_pending=during_start):
                            with self.assertRaises(KeyboardInterrupt):
                                dispatch("login", "2", runtime)
                        self.assertEqual(pending.exists(), replace.startswith("cleanup-linked"))
                        self.assertEqual(claim.stat().st_ino, original[0])
                        self.assertNotEqual(claim.stat().st_ctime_ns, original[1])
                        if replace.endswith("-active"):
                            check_active_conflict()
                            continue
                        if replace == "cleanup-foreign":
                            pending.write_bytes(original[2])
                            foreign = SESSION["pending_record"](pending)
                        saved = SESSION["pending_record"](journal)
                        tx = json.loads(saved[2])
                        self.assertEqual(tx["step"], "committed")
                        active = SESSION["pending_record"](active_path)
                        switch = unittest.mock.Mock(side_effect=AssertionError)
                        verify = unittest.mock.Mock(wraps=modules)
                        with patch.dict(fn.__globals__, switch=switch, modules=verify):
                            if replace == "cleanup-journal":
                                def replace_journal(*args, **kwargs):
                                    SESSION["write"](journal, tx)
                                    return current
                                manager = unittest.mock.Mock(return_value={})
                                with patch.dict(fn.__globals__, login_identity=replace_journal,
                                                manager_environment=manager):
                                    self.assertNotEqual(dispatch("login", "2", runtime), 0)
                                manager.assert_not_called()
                                self.assertTrue(claim.samefile(pending))
                                self.assertEqual(pending.read_bytes(), original[2])
                                self.assertEqual(SESSION["pending_record"](active_path), active)
                                replaced = SESSION["pending_record"](journal)
                                self.assertNotEqual(saved[0], replaced[0])
                                self.assertEqual(saved[2], replaced[2])
                                blocked = {name: unittest.mock.Mock(side_effect=AssertionError(name)) for name in
                                           ("change_pending", "finish_recovered_pending", "manager_environment", "notify_deferred")}
                                with patch.dict(fn.__globals__, **blocked):
                                    for _ in range(2):
                                        self.assertEqual(dispatch("login", "2", runtime), 16)
                                        self.assertEqual(record(journal), replaced)
                                        self.assertEqual(record(active_path), active)
                                        self.assertTrue(claim.samefile(pending))
                                    for mock in blocked.values():
                                        mock.assert_not_called()
                                switch.assert_not_called()
                                continue
                            if replace == "cleanup-linked":
                                def interrupt_again(parent, src, dst, target=None):
                                    SESSION["move_exclusive"](parent, src, dst, target)
                                    if src == pending.name and dst == "checked":
                                        raise KeyboardInterrupt
                                with patch.dict(fn.__globals__, move_exclusive=interrupt_again):
                                    with self.assertRaises(KeyboardInterrupt):
                                        dispatch("login", "2", runtime)
                                self.assertTrue(claim.samefile(pending))
                            result = dispatch("login", "2", runtime)
                        switch.assert_not_called()
                        self.assertEqual(published, [tx["id"]])
                        self.assertEqual(SESSION["pending_record"](active_path), active)
                        self.assertEqual(SESSION["pending_record"](journal), saved)
                        if replace == "cleanup-foreign":
                            self.assertNotEqual(result, 0)
                            self.assertEqual(SESSION["pending_record"](pending), foreign)
                        else:
                            self.assertEqual(result, 0)
                            self.assertTrue(any(c.kwargs.get("ready") for c in verify.call_args_list))
                            self.assertFalse(pending.exists())
                            self.assertEqual(working(pending, completed=True), claim.parent)
                        continue
                    if replace in ("cleanup", "cleanup-token", "cleanup-active"):
                        original = SESSION["pending_record"](pending)
                        interrupted = unittest.mock.Mock(side_effect=OSError("interrupted cleanup"))
                        with patch.dict(fn.__globals__, change_pending=interrupted):
                            self.assertEqual(fn("login", "2", runtime), 15)
                        interrupted.assert_called_once()
                        self.assertEqual(SESSION["pending_record"](pending), original)
                        journal = runtime / "anykeys-transaction.json"
                        saved = SESSION["pending_record"](journal)
                        self.assertEqual(json.loads(saved[2])["step"], "committed")
                        if replace == "cleanup-active":
                            check_active_conflict()
                            continue
                        if replace == "cleanup-token":
                            self.assertFalse(pending.with_name(".pending-claim").exists())
                            active = record(active_path)
                            SESSION["write"](pending, previous)
                            other = record(pending)
                            self.assertNotEqual(original[0], other[0])
                            self.assertEqual(original[2], other[2])
                            switch, manager, notify = (unittest.mock.Mock() for _ in range(3))
                            with patch.dict(fn.__globals__, switch=switch, manager_environment=manager,
                                            notify_deferred=notify):
                                for _ in range(2):
                                    self.assertEqual(SESSION["dispatch"]("login", "2", runtime), 16)
                                    self.assertEqual(record(pending), other)
                                    self.assertEqual(record(journal), saved)
                                    self.assertEqual(record(active_path), active)
                                switch.assert_not_called()
                                manager.assert_not_called()
                                notify.assert_not_called()
                            continue
                        with patch.dict(fn.__globals__, switch=unittest.mock.Mock(side_effect=AssertionError)):
                            self.assertEqual(fn("login", "2", runtime), 0)
                        self.assertEqual(saved, SESSION["pending_record"](journal))
                        self.assertFalse(pending.exists())
                        continue
                    if replace in (False, "recovery", "budget", "alarm", "after-multiple"):
                        original = SESSION["pending_record"](pending)
                        journal = runtime / "anykeys-transaction.json"
                        clock = [90]
                        responses = [TimeoutError("manager unavailable"), {}]
                        if replace == "recovery":
                            unit = "anykeys.service"
                            tx = dict(format=1, id=str(uuid.uuid4()), login={k: v for k, v in previous.items() if k != "version"}, attempts=[unit],
                                      original={unit: states[unit]}, imported=True, moves=[], environment={},
                                      step="switching " + unit)
                            (runtime / tx["id"]).mkdir(mode=0o700)
                            SESSION["write"](journal, tx)
                            interrupted = SESSION["pending_record"](journal)
                            def after_recovery(mode):
                                restored = json.loads(journal.read_text())
                                self.assertEqual(restored["step"], "restored")
                                self.assertEqual(restored["attempts"], [])
                                return {}
                            responses.append(after_recovery)

                        def retry(delay):
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            if replace == "recovery":
                                self.assertEqual(SESSION["pending_record"](journal), interrupted)
                            clock[0] += delay

                        def manager(mode):
                            response = responses.pop(0)
                            if isinstance(response, Exception):
                                raise response
                            return response(mode) if callable(response) else response

                        def preflight(**kwargs):
                            if replace == "alarm":
                                clock[0] = 100
                                SESSION["expired"]()
                            if replace == "budget":
                                clock[0] = 96
                            return states, {}

                        with patch.dict(fn.__globals__, DEADLINE=100, manager_environment=manager, processes=preflight), \
                                patch("time.monotonic", lambda: clock[0]), patch("time.sleep", retry), \
                                patch("signal.signal"), patch("signal.setitimer"):
                            result = SESSION["dispatch"]("login", "2", runtime)
                        self.assertFalse(responses)
                        if replace in ("budget", "alarm"):
                            self.assertEqual(result, SESSION["RETRY"])
                            self.assertEqual(SESSION["pending_record"](pending), original)
                            self.assertFalse(journal.exists() or active_path.exists())
                            result = SESSION["dispatch"]("login", "2", runtime)
                        self.assertEqual(result, 0)
                        self.assertFalse(pending.exists())
                        self.assertEqual(len(published), 1)
                        self.assertEqual(json.loads(journal.read_text())["step"], "committed")
                        self.assertEqual(SESSION["active_record"](runtime)["login"], current)
                        self.assertEqual(fn("login", "2", runtime), 0)
                        self.assertEqual(SESSION["active_record"](runtime)["services"]["anykeys.service"], 42)
                        continue
                    else:
                        result = fn("login", "2", runtime)
                    if replace in ("late", "commit"):
                        self.assertEqual(len(published), 1)
                        self.assertEqual(result, 15)
                        self.assertEqual(SESSION["active_record"](runtime), prior if replace == "commit" else None)
                        self.assertEqual(json.loads(pending.read_text())["reason"], 99 if replace == "late" else 15)
                        self.assertEqual(json.loads((runtime / "anykeys-transaction.json").read_text())["step"], "restored")
                    elif replace == "failure":
                        self.assertEqual(result, 15)
                        saved = SESSION["pending_record"](pending)
                        self.assertEqual(json.loads(saved[2]), dict(current, version="1.1.3", reason=15, compositor=123))
                        with patch.dict(fn.__globals__, manager_environment=unittest.mock.Mock(side_effect=AssertionError)):
                            for mode, code in (("login", 0), ("package", 17)):
                                self.assertEqual(fn(mode, "2", runtime), code)
                                self.assertEqual(saved, SESSION["pending_record"](pending))
                    else:
                        self.assertEqual(result, 15)
                        self.assertEqual(json.loads(pending.read_text())["reason"], 99)

    def test_user_login_selection(self):
        fn = SESSION["login_identity"]
        details = {"7": "yes"}
        def loginctl(_, action, sid, *args):
            if action == "show-user":
                return " ".join(details)
            return (f"User={os.getuid()}\nClass=user\nType=wayland\nActive={details[sid]}\nRemote=no\n"
                    "Desktop=Hyprland\nTimestampMonotonic=100")
        with patch.dict(fn.__globals__, run=loginctl):
            self.assertEqual(fn(None)["session"], "7")
            with self.assertRaises(SESSION["LoginChanged"]):
                SESSION["confirm_login"](dict(fn("7"), session="999"))
            details["7"] = "no"
            with self.assertRaises(ValueError):
                fn("7")
            details["7"] = "yes"
            details["8"] = "yes"
            with self.assertRaises(ValueError):
                fn("7")
            self.assertEqual(fn("7", exclusive=False)["session"], "7")

    def test_notification_binding(self):
        fn = SESSION["activate"]
        for scope in ("7", "8"):
            with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work, ANYKEYS_LOGIN_START="1",
                ANYKEYS_DEFER_LOGINS='[["7",1],["8",2]]'):
                calls = []
                def run(cmd, *args):
                    if cmd == "/usr/bin/busctl":
                        return f"org.freedesktop.Notifications {os.getpid()} test user :1.42 unit 7"
                    calls.append(args)
                original = Path.read_text
                def read(path, *args, **kwargs):
                    if path == Path(f"/proc/{os.getpid()}/cgroup"):
                        return f"0::/user.slice/session-{scope}.scope"
                    return original(path, *args, **kwargs)
                with patch.dict(fn.__globals__, run=run, login_identity=real_boot_login), patch.object(Path, "read_text", read):
                    self.assertEqual(fn("ambiguous", "7", Path(work)), 10)
                if scope == "7":
                    call, = calls
                    self.assertEqual(call[call.index("--dest") + 1], ":1.42")
                    self.assertIn(TEXT, call)
                else:
                    self.assertFalse(calls)

    def test_login_lock_timeout(self):
        activate = SESSION["activate"]
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            runtime = Path(work)
            pending = runtime / ".local/state/anykeys/pending.json"
            journal = runtime / "anykeys-transaction.json"
            previous = fake_login("1")
            current = fake_login("2")
            SESSION["write"](pending, dict(previous, version="1.1.3"))
            SESSION["write"](journal, dict(format=1, id=str(uuid.uuid4()), login=previous,
                                           attempts=[], step="committed"))
            before = [SESSION["pending_record"](path) for path in (pending, journal)]
            with patch.dict(activate.__globals__, login_identity=lambda *a, **k: current), \
                    patch("fcntl.flock", side_effect=SESSION["expired"]) as lock, patch("signal.alarm"):
                self.assertEqual(activate("login", "2", runtime), SESSION["RETRY"])
                lock.assert_called_once()
            self.assertEqual(before, [SESSION["pending_record"](path) for path in (pending, journal)])

    def test_prepare_timeout(self):
        with tempfile.TemporaryDirectory() as work, \
                patch.dict(SESSION["recover"].__globals__, active_record=SESSION["expired"]):
            with self.assertRaises(SESSION["SwitchBudgetExpired"]):
                with SESSION["switch"](Path(work), fake_login("2"), {}, {}, {}, []):
                    self.fail("unexpected switch")
            self.assertEqual(list(Path(work).iterdir()), [])

    def test_switch_budget(self):
        switch = SESSION["switch"]
        with tempfile.TemporaryDirectory() as work, patch.dict(SESSION["recover"].__globals__, DEADLINE=17), \
                patch("time.monotonic", return_value=13), self.assertRaises(ValueError):
            with switch(Path(work), fake_login("2"), {}, {}, {}, []):
                self.fail("no time to switch")

    def test_budget_skipped_logins(self):
        install = ACTIVATE["activate"]
        dispatch = SESSION["dispatch"]
        groups = [(1001, "1", False, 10), (1002, "2", False, 20),
                  (1003, "3", [("3", 30), ("4", 40)], 30)]
        boot = real_boot_login("1")["boot"]
        for left, fault in ((15, None), (16, None), (15, "before"), (15, "after"), (15, "both")):
            with self.subTest(left=left, fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                lock, rows, cutoff = root / "transaction", root / "rows", root / "cutoff"
                clock = [0]
                calls = []
                def launch(uid, sid, pairs, start, seconds, fallback):
                    calls.append((uid, seconds, fallback))
                    clock[0] = 130 - left if not fallback else 129
                    return 19 if fallback else 0
                replace = os.replace
                def publish(src, dst):
                    if (fault == "both" and dst in (rows, cutoff)) or (dst == rows and fault == "before"):
                        raise OSError(28, "ENOSPC")
                    replace(src, dst)
                    if dst == rows and fault == "after":
                        raise OSError("interrupted publication")
                with patch.dict(install.__globals__, command=lambda *_: "anykeys 1.1.3-1",
                                sessions=lambda deadline: groups, launch=launch, CUTOFF=cutoff, DEFERRED=rows), \
                        patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=True), \
                        patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                        patch("time.monotonic", lambda: clock[0]), patch("time.monotonic_ns", return_value=100000), \
                        patch.dict(ACTIVATE["activate"].__globals__, TRANSACTION=lock), patch("builtins.print") as output:
                    with patch("os.replace", publish):
                        install()
                    output.assert_any_call(TEXT)
                    self.assertIn("истекло время проверки", str(output.call_args_list))
                    if fault == "both":
                        self.assertTrue(lock.read_text().endswith(" running"))
                        self.assertIn("не удалось сохранить", str(output.call_args_list))
                    with patch("sys.argv", ["activate", "hook"]):
                        install()
                    self.assertTrue(lock.read_text().endswith(" deferred"))
                    self.assertEqual(calls, [(1001, 100, False)] + ([(1002, 13, True)] if left == 16 else []))
                    if fault:
                        self.assertEqual(int(cutoff.read_text()), 100)
                        continue
                    before = rows.stat().st_ino, rows.stat().st_ctime_ns, rows.read_bytes()
                    ACTIVATE["defer_groups"](reversed(groups[1:]))
                    self.assertEqual((rows.stat().st_ino, rows.stat().st_ctime_ns, rows.read_bytes()), before)
                    ACTIVATE["defer_groups"]([(1003, "5", False, 50)])
                    self.assertEqual(len(json.loads(rows.read_bytes())["logins"]), 4)
                    self.assertEqual(json.loads(before[2]), dict(boot=boot, logins=[
                        [1002, "2", 20], [1003, "3", 30], [1003, "4", 40]]))
                manager = unittest.mock.Mock(side_effect=AssertionError())
                with patch.dict(dispatch.__globals__, DEFERRED=rows, CUTOFF=cutoff, manager_environment=manager,
                                switch=manager, recover=manager, modules=manager, processes=manager,
                                login_identity=lambda *a, **k: current), patch.dict(os.environ, HOME=work):
                    for uid, sid, start in json.loads(rows.read_bytes())["logins"]:
                        current = dict(uid=uid, session=sid, start=start, boot=boot)
                        with patch("os.getuid", return_value=uid), patch.dict(os.environ, ANYKEYS_LOGIN_START=str(start)):
                            self.assertEqual(dispatch("login", sid, root), 0)
                            self.assertEqual(dispatch("package", sid, root), 17)
                        for change in (dict(uid=1001), dict(start=start+1), dict(boot=str(uuid.uuid4()))):
                            self.assertFalse(SESSION["deferred_by_logind"](current | change))
                    manager.assert_not_called()
                    self.assertFalse((root / "anykeys-active.json").exists())
                    rows.write_text("{")
                    with self.assertRaises(ValueError):
                        SESSION["deferred_by_logind"](current)

    def test_group_publication(self):
        self.check_displaced_source("pending.json")
        fn = SESSION["dispatch"]
        root = fn.__globals__["CUTOFF"].parent
        pending = root / ".local/state/anykeys/pending.json"
        notify = unittest.mock.Mock()
        login = real_boot_login("7")
        with patch.dict(fn.__globals__, login_identity=lambda *a, **k: login,
                        notification_owner=lambda sid: ":1.7", run=notify), patch.dict(
                        os.environ, HOME=str(root), ANYKEYS_LOGIN_START="1"):
            def group(entries):
                os.environ["ANYKEYS_DEFER_LOGINS"] = json.dumps(entries)
                return fn("ambiguous", "7", root)
            pairs = [["7", 1], ["8", 2]]
            self.assertEqual(group(pairs), 10)
            # A killed writer left only the claimed record. Re-entry must
            # recover it under the dispatch lock before considering a new write.
            claim = pending.with_name(".pending-claim")
            claim.mkdir(mode=0o700)
            pending.rename(claim / "saved")
            self.assertEqual(group(pairs), 17)
            self.assertEqual(working(pending, completed=True), claim)
            before = SESSION["pending_record"](pending)
            for bad in ([], [["7", 2]], [["8", 2]], [["7", 1], ["7", 2]], [["7", 1], ["8", 0]]):
                self.assertEqual(group(bad), 19)
            with patch.dict(fn.__globals__, move_saved=unittest.mock.Mock(side_effect=OSError(28, "ENOSPC"))):
                self.assertEqual(group(pairs + [["9", 3]]), 19)
            self.assertEqual(SESSION["pending_record"](pending), before)
            self.assertEqual(notify.call_count, 1)
            self.assertEqual(group([pairs[0], ["9", 3]]), 10)
            self.assertEqual(json.loads(pending.read_text())["logins"], pairs + [["9", 3]])
            foreign = pending.with_name("foreign")
            foreign.write_text("other writer")
            inode = foreign.stat().st_ino
            def during_claim(src, dst, *args):
                if src == pending:
                    os.replace(foreign, pending)
                SESSION["move_saved"](src, dst, *args)
            with patch.dict(SESSION["move_saved"].__globals__, move_saved=during_claim):
                self.assertEqual(group(pairs + [["10", 4]]), 19)
            self.assertEqual(pending.stat().st_ino, inode)
            self.assertEqual(pending.read_text(), "other writer")
            self.assertEqual(notify.call_count, 2)
            for _ in range(2):
                self.assertEqual(group(pairs), 19)
                self.assertEqual(pending.stat().st_ino, inode)
            os.environ["HOME"] = str(root / "other")
            pending = Path.home() / ".local/state/anykeys/pending.json"
            SESSION["write"](pending, json.loads(before[2]))
            link = os.link
            def during_link(src, dst, **kwargs):
                if link_destination(dst, kwargs) == pending:
                    pending.write_text("published concurrently")
                link(src, dst, **kwargs)
            with patch("os.link", during_link):
                self.assertEqual(group(pairs + [["10", 4]]), 19)
            self.assertEqual(pending.read_text(), "published concurrently")
            conflict = working(pending) / "saved"
            for _ in range(2):
                self.assertEqual(group(pairs), 19)
                self.assertEqual(pending.read_text(), "published concurrently")
            self.assertEqual(conflict.read_bytes(), before[2])
            self.assertEqual(notify.call_count, 2)
            os.environ["HOME"] = str(root / "third")
            pending = Path.home() / ".local/state/anykeys/pending.json"
            SESSION["write"](pending, json.loads(before[2]))
            def race(path, data, **kwargs):
                pending.write_text("concurrent")
                SESSION["write"](path, data, **kwargs)
            with patch.dict(fn.__globals__, write=race):
                self.assertEqual(group(pairs + [["10", 4]]), 19)
            self.assertEqual(pending.read_text(), "concurrent")
            self.assertEqual(notify.call_count, 2)

    def test_activation_budget(self):
        fn = ACTIVATE["activate"]
        for elapsed in (0, 15):
            with tempfile.TemporaryDirectory() as work:
                lock = Path(work) / "transaction"
                calls = []
                def launch(*args, **kwargs):
                    calls.append((args, kwargs))
                    return 0
                with patch.dict(fn.__globals__, command=lambda *_: "anykeys 1.1.3-1",
                                sessions=lambda deadline: [(1000, "7", False, 123)], launch=launch), \
                        patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=True), \
                        patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                        patch("time.monotonic", side_effect=[0, elapsed, elapsed]), \
                        patch.dict(ACTIVATE["activate"].__globals__, TRANSACTION=lock), patch("sys.argv", ["activate", "install"]):
                    fn()
                    with patch("sys.argv", ["activate", "hook"]), patch("time.monotonic", return_value=elapsed):
                        fn()
                (args, kwargs), = calls
                if elapsed:
                    self.assertTrue(kwargs["fallback"])
                else:
                    self.assertGreaterEqual(args[-1], 17 + 70 + 3 * 3)

    def test_transaction_identity(self):
        fn = ACTIVATE["activate"]
        with tempfile.TemporaryDirectory() as work:
            lock = Path(work) / "transaction"
            launch = unittest.mock.Mock(return_value=0)
            image = Path(work) / "activate"
            image.touch()
            with patch.dict(fn.__globals__, __file__=str(image), command=lambda *_: "anykeys 1.1.3-1",
                            sessions=lambda deadline: [(1000, "7", False, 123)], launch=launch), \
                    patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=True), \
                    patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                    patch.dict(ACTIVATE["activate"].__globals__, TRANSACTION=lock), patch("sys.argv", ["activate", "install"]):
                replace = os.replace
                def interrupt(src, dst):
                    if dst == lock and Path(src).read_text().endswith(" done"):
                        raise InterruptedError()
                    replace(src, dst)
                with patch("os.replace", interrupt), self.assertRaises(InterruptedError):
                    fn()
                self.assertTrue(lock.read_text().endswith(" running"))
                with patch("sys.argv", ["activate", "hook"]):
                    fn()
                    self.assertGreater(int(fn.__globals__["CUTOFF"].read_text()), 0)
                    fn()
                    self.assertTrue(lock.read_text().endswith(" deferred"))
                    self.assertEqual(launch.call_count, 1)
                image.rename(image.with_suffix(".old"))
                image.touch()
                fn()
                self.assertTrue(lock.read_text().endswith(" done"))
                fn()
                self.assertEqual(launch.call_count, 2)
                with patch.dict(fn.__globals__, command=lambda *_: ""), patch("builtins.print") as output:
                    fn()
                    self.assertNotIn(TEXT, str(output.call_args_list))
                self.assertEqual(launch.call_count, 2)

    def test_no_graphical_session(self):
        install = ACTIVATE["activate"]
        for host, manager in ((False, True), (True, False), (True, True)):
            command = unittest.mock.Mock(side_effect=["anykeys 1.1.3-1", ""])
            launch = unittest.mock.Mock()
            transaction = install.__globals__["CUTOFF"].parent / "transaction"
            with patch.dict(install.__globals__, command=command, launch=launch, TRANSACTION=transaction), \
                    patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=host), \
                    patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=manager), \
                    patch("builtins.print") as output:
                install()
            output.assert_not_called()
            launch.assert_not_called()
            self.assertFalse(install.__globals__["CUTOFF"].exists())
            if host and manager:
                self.assertEqual(command.call_count, 2)
                self.assertTrue(transaction.read_text().endswith(" done"))
            else:
                command.assert_not_called()
                self.assertFalse(transaction.exists())

    def test_system_logind_failure(self):
        install = ACTIVATE["activate"]
        login = SESSION["activate"]
        cutoff = install.__globals__["CUTOFF"]
        runtime = cutoff.parent
        lock = runtime / "transaction"
        launch = unittest.mock.Mock()
        def command(*args):
            if args[0] == "/usr/bin/pacman":
                return "anykeys 1.1.3-1"
            self.assertEqual(args[:2], ("/usr/bin/loginctl", "list-sessions"))
            raise sp.CalledProcessError(1, args)
        with patch.dict(install.__globals__, command=command, launch=launch), \
                patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=True), \
                patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                patch.dict(ACTIVATE["activate"].__globals__, TRANSACTION=lock), patch("builtins.print") as output, \
                patch("time.monotonic_ns", return_value=100000):
            install()
            output.assert_any_call(TEXT)
        launch.assert_not_called()
        self.assertTrue(lock.read_text().endswith(" deferred"))
        self.assertEqual(int(cutoff.read_text()), 100)
        manager = unittest.mock.Mock(side_effect=OSError())
        current = fake_login("2")
        with patch.dict(os.environ, HOME=str(runtime)), patch.dict(login.__globals__,
                login_identity=lambda *a, **k: current, manager_environment=manager):
            for start in (1, 100):
                current.update(start=start)
                self.assertEqual(login("login", "2", runtime), 0)
                self.assertEqual(login("package", "2", runtime), 17)
            manager.assert_not_called()
            self.assertFalse((runtime / "anykeys-active.json").exists())
            current.update(start=101)
            self.assertEqual(login("login", "2", runtime), 18)
            manager.assert_called_once()

    def test_manager_notification(self):
        fn = SESSION["activate"]
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            calls = []
            with patch.dict(fn.__globals__, login_identity=fake_login,
                            manager_environment=unittest.mock.Mock(side_effect=sp.TimeoutExpired("busctl", 3)),
                            notification_owner=lambda sid: ":1.37", run=lambda *args: calls.append(args)), \
                    patch.object(Path, "is_socket", return_value=True):
                self.assertEqual(SESSION["dispatch"]("package", "7", Path(work)), 11)
                self.assertEqual(sum(TEXT in call for call in calls), 1)
                self.assertIn(TEXT, (ARCH / "anykeys.install").read_text())

    def test_terminal_deferral(self):
        import io
        install = ACTIVATE["activate"]
        for version, code in (("1.1.3", 11), ("1.1.3", None), ("1.1.2", 11)):
            attempt = unittest.mock.Mock(side_effect=[code, 11])
            with tempfile.TemporaryDirectory() as work, patch.dict(
                    install.__globals__, TRANSACTION=Path(work) / "transaction",
                    command=lambda *_: f"anykeys {version}-1", attempt=attempt,
                    sessions=lambda _: [(1100, "7", False, 123)]), \
                    patch("os.getuid", return_value=0), patch("os.path.samefile", return_value=True), \
                    patch.object(Path, "exists", return_value=True), patch.object(Path, "is_dir", return_value=True), \
                    patch("sys.stdout", new_callable=io.StringIO) as out, \
                    patch("sys.stderr", new_callable=io.StringIO) as err:
                install()
                if version == "1.1.2":
                    attempt.assert_not_called()
                    self.assertNotIn(TEXT, out.getvalue() + err.getvalue())
                    self.assertIn("не подтверждена", err.getvalue())
                else:
                    reason = ACTIVATE["REASONS"][11] if code else "обработчик сеанса не завершил проверку"
                    self.assertEqual(out.getvalue().encode(),
                                     f"AnyKeys activation uid=1100 sid=7\n{TEXT}\nAnyKeys — {reason}\n".encode())

    def test_timeout_notification(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            calls = []
            with patch.dict(SESSION["activate"].__globals__, login_identity=fake_login,
                            notification_owner=lambda sid: ":1.42", run=lambda *args: calls.append(args)):
                self.assertEqual(SESSION["activate"]("timeout", "8", Path(work)), 11)
                self.assertIn(TEXT, calls[0])
                marker = Path(work) / ".local/state/anykeys/pending.json"
                self.assertEqual(json.loads(marker.read_text())["session"], "8")

    def test_unavailable_bus(self):
        self.assertEqual(SESSION["MESSAGE"], TEXT)
        self.assertEqual(ACTIVATE["MESSAGE"], TEXT)
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, HOME=work):
            calls = []
            with patch.dict(SESSION["activate"].__globals__, login_identity=fake_login,
                            notification_owner=lambda sid: ":1.42", run=lambda *args: calls.append(args)):
                self.assertEqual(SESSION["activate"]("package", "7", Path(work)), 11)
                self.assertIn(TEXT, calls[0])
                marker = Path(work) / ".local/state/anykeys/pending.json"
                self.assertEqual(json.loads(marker.read_text())["session"], "7")


def real_boot_login(sid, **kwargs):
    return dict(fake_login(sid), boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())


def fake_login(sid, **kwargs):
    return dict(session=sid, uid=os.getuid(), start=1, boot=str(uuid.uuid4()))


def mock_stat(original):
    def stat(path, **kwargs):
        if path == Path("/run/anykeys.previous"):
            raise FileNotFoundError()
        if path.name in ("anykeys.so", "anykeys-paste.so"):
            return original(ROOT)
        return original(path, **kwargs)
    return stat


if __name__ == "__main__":
    if "--without-socket" in sys.argv:
        sys.argv.remove("--without-socket")
        sys.argv.extend("TestActivation." + name for name in unittest.defaultTestLoader.getTestCaseNames(TestActivation)
                        if name != "test_socket")
    unittest.main()
