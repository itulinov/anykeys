"""Probe only the AnyKeys instance started by this test."""
from functools import lru_cache
import json
import os
import sys
from pathlib import Path
import shutil
import subprocess as sp
from tray_recovery import isolated, process
import time

NAME = 'local.anykeys.Tray'
WATCH = 'org.kde.StatusNotifierWatcher'
MENU = 'com.canonical.dbusmenu'


def wait_for(predicate, seconds=6):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(.15)
    raise TimeoutError('Нет ответа: ' + predicate.__name__)


def sway(command):
    return json.loads(sp.check_output(['swaymsg','-s',os.environ['SWAYSOCK'],'-r','-t',command],timeout=4))


def bars(monitors):
    if not shutil.which('grim'):
        return {}
    frames = {}
    for m in monitors:
        height = 48
        width = int(m['width']/m['scale'])
        geometry = f"{m['x']},{m['y']} {width}x{height}"
        raw = sp.check_output(['grim','-s','1','-g',geometry,'-t','ppm','-'],timeout=4)
        header, size, maximum, data = raw.split(b'\n',3)
        if header == b'P6' and maximum == b'255' and len(data)==width*height*3:
            frames[m['name']] = (width, data)
    return frames


@lru_cache(None)
def reference(side):
    return sp.check_output(['magick','icon/default.png','-resize',f'{side}x{side}',
                            '-depth','8','gray:-'],timeout=3)


def icon_positions(before, after):
    # Find the new light square and match the dark lettering against the bundled icon.
    found = {}
    for name in before.keys() & after.keys():
        width, rgb = after[name]
        if width != before[name][0]:
            continue
        def gray(data):
            return bytes((a+b+c)//3 for a,b,c in zip(data[::3],data[1::3],data[2::3]))
        old, new = gray(before[name][1]), gray(rgb)
        candidates = []
        for y in range(48):
            for x in range(width):
                i = y*width+x
                if new[i]>185 and old[i]<120 and (x==0 or new[i-1]<185):
                    candidates.extend((x-d,y) for d in range(min(4,x+1)))
        matches = []

        for side in range(12,37):
            pixels = reference(side)
            pattern = [(y*width+x, pixels[y*side+x])
                       for y in range(2,side-2) for x in range(2,side-2)]
            for x,y in candidates:
                if x+side>width or y+side>48 or new[y*width+x+side//2]<170:
                    continue
                pos = y*width+x
                if new[pos+width*(side-3)+side//2]<170:
                    continue
                # Both the background and the glyph must match.
                if sum(abs(new[pos+i]-old[pos+i]) for i,_ in pattern)<35*len(pattern):
                    continue
                dark = [new[pos+i] for i,v in pattern if v<145]
                if not dark or sum(dark)/len(dark)>152:
                    continue
                score = sum(abs(new[pos+i]-v) for i,v in pattern)/len(pattern)
                if score<31:
                    matches.append((score,x,y,side))

        locations = []
        for score,x,y,side in sorted(matches):
            if all(abs(x-prev[0])>side//2 for prev in locations):
                locations.append([x,y,side])
        if locations:
            found[name]=locations
    return found


def probe(binary, results, tmp):
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION,None)
    def call(name,path,interface,method,args=None):
        return bus.call_sync(name,path,interface,method,args,None,0,3000,None).unpack()[0]
    def daemon(method, name):
        return call('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus',
                    method,GLib.Variant('(s)',(name,)))
    def owner():
        return daemon('GetConnectionUnixProcessID',NAME) if daemon('NameHasOwner',NAME) else None
    def prop(name,path,interface,key):
        return call(name,path,'org.freedesktop.DBus.Properties','Get',GLib.Variant('(ss)',(interface,key)))
    def items(pid):
        entries = prop(WATCH,'/StatusNotifierWatcher',WATCH,'RegisteredStatusNotifierItems')
        return [entry for entry in entries if daemon('NameHasOwner',entry.split('/')[0])
                and daemon('GetConnectionUnixProcessID',entry.split('/')[0])==pid]
    wait_for(lambda: daemon('NameHasOwner',WATCH))
    if owner():
        raise RuntimeError('Занята тестовая шина')
    monitors = [dict(name=o['name'],scale=1,**o['rect']) for o in sway('get_outputs') if o['active']]
    env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=tmp, XDG_DATA_HOME=tmp,
               XDG_CACHE_HOME=tmp, XDG_STATE_HOME=tmp)
    def capture():
        try:
            time.sleep(.65)
            return bars(monitors)
        except (OSError,ValueError,sp.SubprocessError) as error:
            results['capture_error']=str(error)
            return {}
    def editor():
        nodes = [sway('get_tree')]
        while nodes:
            node = nodes.pop()
            nodes.extend(node.get('nodes',[]) + node.get('floating_nodes',[]))
            pid = node.get('pid')
            if pid and node.get('visible') and Path(f'/proc/{pid}/exe').resolve()==binary:
                if int(Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[1])==proc.pid:
                    return node['id']

    def close(address):
        if isinstance(address,int) and editor()==address:
            sp.run(['swaymsg','-s',os.environ['SWAYSOCK'],f'[con_id={address}] kill'],
                   check=True,timeout=4,stdout=sp.DEVNULL)
    before = capture()
    for iteration in range(2):
        proc = sp.Popen([binary],env=env)
        try:
            wait_for(lambda: owner()==proc.pid)
            entries = wait_for(lambda: items(proc.pid))
            if len(entries)!=1:
                raise AssertionError('Несколько регистраций одного процесса')
            name, path = entries[0].split('/',1)
            menu = prop(name,'/'+path,'org.kde.StatusNotifierItem','Menu')
            def layout():
                return bus.call_sync(name,menu,MENU,'GetLayout',GLib.Variant('(iias)',(0,-1,['label','enabled','visible'])),
                                     None,0,3000,None).unpack()[1][2]
            labels = {props['label']:key for key,props,_ in wait_for(layout)
                      if 'label' in props and props.get('enabled',True) and props.get('visible',True)}
            def click(label):
                bus.call_sync(name,menu,MENU,'Event',GLib.Variant('(isvu)',
                              (labels[label],'clicked',GLib.Variant('i',0),0)),None,0,3000,None)
            if not {'Настройки','Выход'} <= labels.keys():
                raise AssertionError('Неполное меню индикатора')
            results['menu']='D-Bus Menu: Настройки, Выход'
            current=capture()
            visible = icon_positions(before,current)
            if visible and all(len(v)==1 for v in visible.values()):
                results['restart' if iteration else 'icon']=visible
            if not iteration:
                sp.run([binary],env=env,check=True,timeout=5)
                if owner()!=proc.pid or items(proc.pid)!=entries:
                    raise AssertionError('Повторный запуск изменил регистрацию')
                if visible and visible==icon_positions(before,capture()) and 'icon' in results:
                    results['duplicate']=f'PID {proc.pid}, один SNI, значок на прежнем месте'
                click('Настройки')
                address = wait_for(editor,12)
                results['settings']=f'Sway mapped {address}'
                close(address)
                wait_for(lambda: not editor())
                if owner()!=proc.pid or items(proc.pid)!=entries:
                    raise AssertionError('Индикатор завершился вместе с редактором')
                if 'icon' in results and icon_positions(before,capture())==visible:
                    results['close']='Редактор закрыт, SNI и значок сохранены'
            click('Выход')
            if proc.wait(timeout=6)!=0:
                raise AssertionError('Ошибка выхода')
            wait_for(lambda: not owner() and not items(proc.pid))
            after = capture()
            if 'icon' in results and visible and visible.keys() <= after.keys() and not icon_positions(before,after):
                results['exit']='Имя освобождено, процесс завершён, значок исчез'
            before = after
        finally:
            if proc.poll() is None:
                try:
                    address=editor()
                    if address:
                        close(address)
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except sp.TimeoutExpired:
                        proc.kill()
                        proc.wait()


def private_desktop(binary,results):
    runtime=Path(os.environ['XDG_RUNTIME_DIR'])
    config=runtime/'sway.conf'
    config.write_text("""xwayland disable
output * resolution 1024x768
bar {
    position top
    height 28
    tray_padding 3
    workspace_buttons no
    status_command -
}
""")
    with process(['sway','-c',str(config)]) as compositor:
        display=wait_for(lambda: next(runtime.glob('wayland-[0-9]'),None))
        sock=wait_for(lambda: next(runtime.glob(f'sway-ipc.*.{compositor.pid}.sock'),None))
        os.environ.update(WAYLAND_DISPLAY=display.name,SWAYSOCK=str(sock))
        results['environment']='headless Sway + swaybar, private D-Bus'
        probe(binary,results,str(runtime))


if __name__=='__main__':
    if len(sys.argv)==2:
        sys.exit(isolated(sys.argv[1],__file__))
    if sys.argv[2:]!=['--private'] or os.environ.get('WLR_BACKENDS')!='headless':
        sys.exit('usage: tray_check.py PATH_TO_ANYKEYS')
    results={}
    try:
        private_desktop(Path(sys.argv[1]).resolve(),results)
    except AssertionError as error:
        results['failure']=str(error)
    except Exception as error:
        results['unavailable']=repr(error)
    print(json.dumps(results,ensure_ascii=False))
    sys.exit(1 if 'failure' in results else 2 if 'unavailable' in results else 0)
