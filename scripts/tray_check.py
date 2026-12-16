"""Probe only the AnyKeys instance started by this test."""
from functools import lru_cache
import json
import os
import re
from pathlib import Path
import shutil
import subprocess as sp
import tempfile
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


def hypr(command):
    return json.loads(sp.check_output(['hyprctl', '-j', command], timeout=4))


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


def chevron(frame):
    width, data = frame
    for x in range(width-8,max(7,width-550),-1):
        for y in range(9,20):
            def bright(dx,dy):
                i=3*((y+dy)*width+x+dx)
                return sum(data[i:i+3])>310
            if (bright(0,0) and all(bright(d,sign*d) for d in (2,4) for sign in (-1,1))
                    and not any(bright(dx,dy) for dx,dy in
                                [(4,0),(6,0),(-3,0),(0,4),(0,-4),(7,4),(7,-4)])):
                return x+2,y


def move(x,y):
    command = f'hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})'
    sp.run(['hyprctl','dispatch',command],check=True,timeout=3,stdout=sp.DEVNULL)


def hover(monitors, original):
    layers = hypr('layers')
    frames = bars(monitors)
    for m in monitors:
        name = m['name']
        if name not in frames or not any(w['namespace']=='omarchy-bar' and w['y']==m['y']
                for level in layers[name]['levels'].values() for w in level):
            continue
        point = chevron(frames[name])
        if point:
            target = dict(x=m['x']+point[0],y=m['y']+point[1])
            original.update(start=hypr('cursorpos'),target=target)
            move(**target)
            return


def probe(binary, results, tmp, pointer):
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
        return [entry for entry in entries if daemon('GetConnectionUnixProcessID',entry.split('/')[0])==pid]
    if owner() or not daemon('NameHasOwner',WATCH):
        raise RuntimeError('Индикатор уже запущен или нет StatusNotifierWatcher')
    monitors = hypr('monitors')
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
        for window in hypr('clients'):
            pid = window['pid']
            if window['mapped'] and Path(f'/proc/{pid}/exe').resolve()==binary:
                if int(Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[1])==proc.pid:
                    return window['address']
    def close(address):
        if not re.fullmatch(r'0x[0-9a-fA-F]+',address) or editor()!=address:
            return
        command = 'hl.dsp.window.close({ window = "address:' + address + '" })'
        sp.run(['hyprctl','dispatch',command],check=True,
               timeout=4,stdout=sp.DEVNULL)
    if shutil.which('grim'):
        try:
            hover(monitors,pointer)
        except (KeyError,ValueError,OSError,sp.SubprocessError) as error:
            results['hover_error']=str(error)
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
                results['settings']='Hyprland mapped '+address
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


if __name__=='__main__':
    import sys
    results={}
    pointer={}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            probe(Path(sys.argv[1]).resolve(),results,tmp,pointer)
    except AssertionError as error:
        results['failure']=str(error)
    except Exception as error:
        results['unavailable']=repr(error)
    finally:
        if pointer and hypr('cursorpos')==pointer['target']:
            move(**pointer['start'])
    print(json.dumps(results,ensure_ascii=False))
