"""Pause only the verified aktest user manager inside the disposable VM."""
import os
from pathlib import Path
import pwd
import select
import signal
import subprocess as sp
import sys
import time


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    check(os.getuid() == 0 and Path("/etc/arch-release").exists()
          and "anykeys_disposable=1" in Path("/proc/cmdline").read_text().split(), "guest only")
    sp.run(["/usr/bin/systemd-detect-virt", "--vm"], check=True, timeout=3)
    account = pwd.getpwnam("aktest")
    uid = account.pw_uid
    runtime = Path(f"/run/user/{uid}")
    check(uid > 0 and account.pw_dir == "/home/aktest" and runtime.stat().st_uid == uid, "wrong account")
    env = dict(PATH="/usr/bin", HOME=account.pw_dir, XDG_RUNTIME_DIR=str(runtime),
               DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    user = dict(user=uid, group=account.pw_gid, extra_groups=[], env=env, cwd="/")

    def query(*args, **kwargs):
        return sp.check_output(args, timeout=3, text=True, **kwargs).strip()

    def bus(*args):
        return query("/usr/bin/busctl", "--user", *args, **user)

    def dbus(method, name):
        return bus("call", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                   "org.freedesktop.DBus", method, "s", name).split()[1].strip('"')

    def owner(name):
        connection = dbus("GetNameOwner", name)
        check(connection.startswith(":"), "missing connection")
        return connection, int(dbus("GetConnectionUnixProcessID", connection))

    def manager():
        return bus("get-property", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                   "org.freedesktop.systemd1.Manager", "Environment")

    def main_pid():
        return int(query("/usr/bin/systemctl", "show", f"user@{uid}.service", "-p", "MainPID", "--value"))

    pid = main_pid()
    check(pid > 1, "invalid MainPID")
    fd = os.pidfd_open(pid)
    proc = Path(f"/proc/{pid}")
    connection, peer = owner("org.freedesktop.systemd1")
    check(pid == peer == main_pid() and proc.stat().st_uid == uid
          and (proc / "exe").samefile("/usr/lib/systemd/systemd")
          and b"--user" in (proc / "cmdline").read_bytes().split(b"\0"), "unverified manager")
    receiver = owner("org.freedesktop.Notifications")
    check(receiver[1] > 1 and receiver[1] != pid and manager().startswith("as "), "missing baseline")
    print("verified", uid, pid, connection, receiver, flush=True)

    # A pidfd cannot be redirected by PID reuse. EOF also resumes on parent death.
    read, write = os.pipe()
    ready, ack = os.pipe()
    child = os.fork()
    if not child:
        os.close(write)
        os.close(ready)
        os.setsid()
        os.write(ack, b"1")
        armed = select.select([read], [], [], 40)[0]
        signal.pidfd_send_signal(fd, signal.SIGCONT)
        os._exit(0 if armed else 1)
    os.close(read)
    os.close(ack)
    try:
        check(select.select([ready], [], [], 2)[0] and os.read(ready, 1) == b"1", "watchdog")
        signal.pidfd_send_signal(fd, signal.SIGSTOP)
        start = time.monotonic()
        check(query("/usr/bin/loginctl", "show-user", str(uid), "-p", "Sessions", "--value"), "logind")
        print("logind OK", flush=True)
        check(owner("org.freedesktop.systemd1") == (connection, pid)
              and owner("org.freedesktop.Notifications") == receiver, "D-Bus ownership changed")
        print("org.freedesktop.DBus OK", flush=True)
        try:
            manager()
        except sp.TimeoutExpired:
            print("Manager.Environment timeout", time.monotonic() - start, flush=True)
        else:
            raise RuntimeError("Manager.Environment still available")
        package = "dist/anykeys-1.1.3-1-x86_64.pkg.tar.zst"
        sp.run(["/usr/bin/pacman", "-U", "--noconfirm", package], check=True, timeout=23)
        check((proc / "stat").read_text().rsplit(")", 1)[1].split()[0] == "T", "early resume")
        print("pacman=0 elapsed", time.monotonic() - start, flush=True)
    finally:
        os.close(write)
        signal.pidfd_send_signal(fd, signal.SIGCONT)
        _, status = os.waitpid(child, 0)
        check(manager().startswith("as ") and main_pid() == pid, "manager did not recover")
        print("Manager.Environment restored", flush=True)
        check(status == 0, "watchdog expired")


if __name__ == "__main__":
    main()
