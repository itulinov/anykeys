"""Exercise the actual AnyKeys tray across two private SNI watcher lifetimes."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time

WATCH = 'org.kde.StatusNotifierWatcher'
APP = 'local.anykeys.Tray'
DBUS = 'org.freedesktop.DBus'
XML = f"""<node><interface name="{WATCH}">
  <method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
  <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
  <property name="ProtocolVersion" type="i" access="read"/>
  <property name="RegisteredStatusNotifierItems" type="as" access="read"/>
</interface></node>"""


@contextmanager
def process(args):
    with sp.Popen(args, stdout=sys.stderr) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except sp.TimeoutExpired:
                    child.kill()


def check(binary):
    from gi.repository import Gio, GLib
    runtime = Path(os.environ['XDG_RUNTIME_DIR'])
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def daemon(method, name):
        return bus.call_sync(DBUS, '/org/freedesktop/DBus', DBUS, method,
                             GLib.Variant('(s)', (name,)), None, 0, 2000, None).unpack()[0]

    def pump(seconds, ready=lambda: False):
        end = time.monotonic()+seconds
        context = GLib.MainContext.default()
        while time.monotonic()<end:
            context.iteration(False)
            if ready():
                return
            time.sleep(.01)

    @contextmanager
    def watcher():
        flags = Gio.DBusConnectionFlags
        conn = Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
                flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        calls = []

        def register(connection, sender, path, interface, method, params, invocation):
            service = params.unpack()[0]
            calls.append((sender, service) if service.startswith('/') else (service,'/StatusNotifierItem'))
            invocation.return_value(None)

        def prop(connection, sender, path, interface, key):
            return {'IsStatusNotifierHostRegistered': GLib.Variant('b',True),
                    'ProtocolVersion': GLib.Variant('i',0),
                    'RegisteredStatusNotifierItems': GLib.Variant('as',[s+p for s,p in calls])}[key]

        node = Gio.DBusNodeInfo.new_for_xml(XML)
        try:
            conn.register_object('/StatusNotifierWatcher',node.interfaces[0],register,prop,None)
            code = conn.call_sync(DBUS,'/org/freedesktop/DBus',DBUS,'RequestName',
                                  GLib.Variant('(su)',(WATCH,4)),None,0,2000,None).unpack()[0]
            if code!=1:
                raise RuntimeError('Тестовое имя службы занято')
            yield calls
        finally:
            conn.close_sync(None)

    def verify(app, calls):
        pump(6,lambda: bool(calls) or app.poll() is not None)
        pump(1)
        if app.poll() is not None or len(calls)!=1:
            raise AssertionError(f'PID {app.pid}, exit={app.poll()}, регистраций: {len(calls)}')
        service,path = calls[0]
        if any(daemon('GetConnectionUnixProcessID',name)!=app.pid for name in (service,APP)):
            raise AssertionError('Владелец SNI или приложения изменился')
        status = bus.call_sync(service,path,'org.freedesktop.DBus.Properties','Get',
                GLib.Variant('(ss)',('org.kde.StatusNotifierItem','Status')),None,0,2000,None).unpack()[0]
        if status!='Active':
            raise AssertionError(f'Статус SNI: {status}')
        return {'watcher':daemon('GetNameOwner',WATCH),'pid':app.pid,'count':len(calls),
                'status':status,'path':path}

    config = runtime/'sway.conf'
    config.write_text('xwayland disable\noutput * resolution 640x480\n')
    with process(['sway','-c',str(config)]) as sway:
        pump(5,lambda: any(runtime.glob('wayland-[0-9]')) or sway.poll() is not None)
        display = next(runtime.glob('wayland-[0-9]'),None)
        if not display or sway.poll() is not None:
            raise RuntimeError('Не запустился изолированный дисплей Sway')
        os.environ['WAYLAND_DISPLAY']=display.name
        with ExitStack() as stack:
            with watcher() as calls:
                app=stack.enter_context(process([binary]))
                first=verify(app,calls)
            pump(.6)
            if daemon('NameHasOwner',WATCH) or app.poll() is not None or daemon('GetConnectionUnixProcessID',APP)!=app.pid:
                raise AssertionError('Сбой при отключении службы трея')
            with watcher() as calls:
                second=verify(app,calls)
            if first['watcher']==second['watcher']:
                raise RuntimeError('Служба не была заменена')
            return {'watcher':[first,second]}


def isolated(binary, script=__file__):
    with tempfile.TemporaryDirectory(prefix='anykeys-sni-') as tmp:
        env = dict(GIO_USE_VFS='local',TMPDIR=tmp,PATH=os.environ['PATH'],HOME=tmp,XDG_RUNTIME_DIR=tmp,XDG_CONFIG_HOME=tmp,
                   XDG_CURRENT_DESKTOP='Hyprland',GDK_BACKEND='wayland',WLR_BACKENDS='headless',
                   WLR_RENDERER='pixman',WLR_LIBINPUT_NO_DEVICES='1',NO_AT_BRIDGE='1',LANG='C.UTF-8')
        return sp.call(['dbus-run-session','--',sys.executable,'-B',script,binary,'--private'],env=env)


if __name__=='__main__':
    if len(sys.argv)==2:
        sys.exit(isolated(sys.argv[1]))
    if sys.argv[2:]!=['--private'] or not os.environ.get('WLR_BACKENDS')=='headless':
        sys.exit('usage: tray_recovery.py PATH_TO_ANYKEYS')
    try:
        result=check(sys.argv[1])
    except AssertionError as error:
        result={'failure':str(error)}
    except Exception as error:
        result={'unavailable':repr(error)}
    print(json.dumps(result,ensure_ascii=False))
    sys.exit(1 if 'failure' in result else 2 if 'unavailable' in result else 0)
