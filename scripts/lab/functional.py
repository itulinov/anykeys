"""Runs only inside the nested Wayland namespace."""
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import time
import uuid

if os.environ.get('ANYKEYS_LAB')!='hypr' or not __debug__:
    sys.exit('Requires isolated test session and active assertions')
mode = sys.argv[1]
config = Path.home()/'.config/anykeys/config.json'
data = json.loads(config.read_text())


def ctl(*args):
    return sp.check_output(['hyprctl', *args],text=True,timeout=5).strip()


def wait(fn):
    for _ in range(50):
        value = fn()
        if value:
            return value
        time.sleep(.1)
    raise AssertionError('timeout '+fn.__name__)


def editor():
    return next((w for w in json.loads(ctl('-j','clients')) if w['mapped']
                 and Path(f"/proc/{w['pid']}/exe").resolve()==Path('/usr/bin/anykeys')),None)


os.kill(int(os.environ['HELPER']),0)
assert Path('ready').exists()
assert Path('/usr/share/icons/hicolor/128x128/apps/anykeys.png').read_bytes().startswith(b'\x89PNG')
sp.run(['gio','launch','/usr/share/applications/anykeys.desktop'],check=True,timeout=6)
window=wait(editor)
ctl('dispatch','hl.dsp.window.close({ window = "address:'+window['address']+'" })')
wait(lambda: not editor())
wait(lambda: json.loads(ctl('-j','activewindow')).get('class')=='foot')
print('PASS hypr.launch',mode)
keyboard=sp.Popen(['/tools/type'],stdin=sp.PIPE,stdout=sp.PIPE,text=True)


def paste():
    old=Path('input').read_bytes()
    print('66 -66 17 -17 50 -50 0',file=keyboard.stdin,flush=True)
    assert keyboard.stdout.readline().strip()=='ok'
    expected=data['rules'][0]['text'].encode()
    time.sleep(1)
    got=Path('input').read_bytes()[len(old):]
    assert got==expected,(got,expected)


paste()
plugins = json.loads(ctl('-j','plugin','list'))
assert any(p['name']=='anykeys' for p in plugins)==(mode=='native'),plugins
assert '/usr/lib/anykeys/anykeys-paste.so' in Path('/proc',os.environ['COMPOSITOR_PID'],'maps').read_text()
print('plugins',plugins)
print('PASS hypr.paste',mode)
data['revision']=str(uuid.uuid4())
data['rules'][0]['text']='Edited-'+uuid.uuid4().hex
tmp=config.with_suffix('.tmp')
tmp.write_text(json.dumps(data))
tmp.replace(config)
if mode=='lua':
    sp.run(['anykeys-hyprland','--lua-sync'],check=True)
    ctl('reload')
time.sleep(1)
paste()
keyboard.stdin.close()
keyboard.wait(timeout=2)
print('PASS hypr.reload',mode)
