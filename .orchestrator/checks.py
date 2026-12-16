import os, re, json, time, sys, shutil, subprocess as sp
from pathlib import Path
from tempfile import TemporaryDirectory
from scripts.lab import runner as lab
from orchestrator import engine as core

MANUAL='MANUAL_TEST_REQUIRED'
TRAY_CHECKS = {
    'watcher': 'Повторная регистрация SNI после замены службы трея на отдельной шине D-Bus.',
    'icon': 'В трее изолированной тестовой панели появляется один значок AnyKeys.',
    'duplicate': 'Повторный запуск сохраняет один значок и владельца local.anykeys.Tray.',
    'menu': 'Индикатор публикует доступные пункты «Настройки» и «Выход».',
    'settings': 'Выбор «Настройки» открывает редактор.',
    'close': 'После закрытия редактора индикатор продолжает работать.',
    'exit': 'Выход завершает процесс, освобождает D-Bus и убирает значок.',
    'restart': 'Повторный запуск после выхода восстанавливает значок.',
}


SOCKET_TEST = 'distinguishes_running_helper_from_stale_socket'


def before_tests(folder, end):
    """Run the known ignored test without exposing the desktop or writable sources."""
    source = core.ROOT/'crates/anykeys-app/src/main.rs'
    if not source.is_file() or f'fn {SOCKET_TEST}(' not in source.read_text():
        return None
    registry = Path(os.environ.get('CARGO_HOME', Path.home()/'.cargo'))/'registry'
    log = folder/'socket-test.log'
    with TemporaryDirectory(prefix='anykeys-sockets-') as tmp:
        cmd = ['bwrap','--unshare-all','--die-with-parent','--new-session','--clearenv',
               '--ro-bind','/usr','/usr','--symlink','usr/bin','/bin',
               '--symlink','usr/lib','/lib','--symlink','usr/lib','/lib64',
               '--dev','/dev','--proc','/proc','--bind',tmp,'/tmp',
               '--setenv','PATH','/usr/bin','--setenv','HOME','/tmp',
               '--setenv','CARGO_HOME','/tmp/cargo','--setenv','CARGO_TARGET_DIR','/tmp/build',
               '--ro-bind',str(registry),'/tmp/cargo/registry',
               *(arg for item in ('Cargo.toml','Cargo.lock','crates','icon','extension')
                 for arg in ('--ro-bind',str(core.ROOT/item),'/project/'+item)),
               '--chdir','/project',
               'cargo','test','--offline','--locked','-p','anykeys','--bin','anykeys',
               '--','--ignored','--exact',SOCKET_TEST]
        try:
            with log.open('w') as stream:
                core.cancelled(folder,end)
                deadline = min(end,time.time()+core.TESTING['check_timeout'])
                with sp.Popen(cmd,stdout=stream,stderr=sp.STDOUT) as proc:
                    try:
                        while proc.poll() is None:
                            core.cancelled(folder,end)
                            if time.time()>=deadline:
                                raise TimeoutError('Тайм-аут изолированного теста')
                            time.sleep(.5)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
            output = log.read_text(errors='replace')
            status = socket_verdict(proc.returncode,output)
        except OSError as error:
            with log.open('a') as stream:
                print(error,file=stream)
            status = 'UNAVAILABLE'
    result = f'{status} {SOCKET_TEST} (Bubblewrap, без сети, журнал {log})'
    core.put(folder/'socket-result.txt',result)
    return status,result


def socket_verdict(code,output):
    if code==0 and f'test {SOCKET_TEST} ... ok' in output.splitlines() and 'test result: ok. 1 passed;' in output:
        return 'PASS'
    if code and f'test {SOCKET_TEST} ... FAILED' in output.splitlines():
        if 'PermissionDenied' in output and 'Operation not permitted' in output:
            return 'UNAVAILABLE'
        return 'FIX'
    return 'UNAVAILABLE'


def annotate(msg,result):
    status,evidence = result
    first = msg.partition('\n')[0]
    if first not in ('PASS', MANUAL):
        return msg
    if status=='UNAVAILABLE':
        msg = MANUAL+'\n'+msg.partition('\n')[2]
        msg += '\nCHECK: Проверить Unix-сокеты в совместимом окружении: '+SOCKET_TEST
    return msg+'\n'+evidence


def tray_changed():
    return bool(core.git('status','--porcelain','--','crates/anykeys-app/src/tray.rs'))


def desktop_instance():
    """Only ask the bus daemon. Never activate or contact the user's app."""
    result = {'tray':'unknown','integration':'unknown','processes':[]}
    for path in Path('/proc').glob('[0-9]*/exe'):
        try:
            if path.parent.stat().st_uid!=os.getuid():
                continue
            name=path.readlink().name.removesuffix(' (deleted)')
            if name in ('anykeys','anykeys-hyprland'):
                result['processes'].append([name,int(path.parent.name)])
        except OSError:
            continue
    if os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
        try:
            raw = sp.check_output(['busctl','--user','--no-pager','--timeout=2','list'],
                                  stderr=sp.DEVNULL,text=True,timeout=3)
            owners={fields[0]:int(fields[1]) for line in raw.splitlines()
                    if len(fields:=line.split())>1 and fields[1].isdigit()}
            result.update(tray=owners.get('local.anykeys.Tray'),
                          integration=owners.get('io.github.itulinov.AnyKeys'))
        except (OSError,sp.SubprocessError):
            pass
    return result


def package_checks():
    if not (core.ROOT/'packaging/arch/PKGBUILD').is_file():
        return []
    if not core.git('status','--porcelain','--','packaging/arch','scripts/build-arch.sh'):
        return []
    return list(lab.CASES)


def verify(folder, checks, snapshot):
    if core.fingerprint()!=snapshot:
        raise SystemExit('Файлы изменились перед проверками')
    if len(checks)==1 and checks[0] in BASE_CHECKS:
        env = os.environ.copy()
        for key in ('WAYLAND_DISPLAY','DISPLAY','HYPRLAND_INSTANCE_SIGNATURE','DBUS_SESSION_BUS_ADDRESS'):
            env.pop(key,None)
        with (folder/'tests.log').open('a') as log:
            sp.run(BASE_CHECKS[checks[0]],env=env,stdout=log,stderr=sp.STDOUT,timeout=core.TESTING['check_timeout'],check=True)
        return [],{checks[0]:'PASS'}
    # Ubuntu guest execution was removed. Local package checks still apply.
    excluded = [item for item in checks if re.match(
        r'(?i)^(?:ubuntu[.]gnome$|(?:на|в|запустить|установить|загрузить|in|on) (?:виртуальной |чистой )?ubuntu\b|ubuntu\s*[:—])',item)]
    checks = [item for item in checks if item not in excluded]
    cases = [item for item in checks if item in lab.CASES]
    evidence = {'out_of_scope':excluded} if excluded else {}
    if cases:
        print('Изолированные проверки',*cases,flush=True)
        evidence.update(lab.run(folder,cases))
        if core.fingerprint()!=snapshot:
            raise SystemExit('Файлы изменились во время изолированных проверок')
        if evidence.get('failure'):
            return checks,evidence
    checks = [item for item in checks if item not in cases or not evidence.get(item)]
    if not any('tray.'+key in checks for key in TRAY_CHECKS):
        return checks,evidence
    checks,tray=tray_checks(folder,checks,snapshot)
    return checks,dict(evidence,**tray)


def tray_checks(folder, checks, snapshot):
    requested = {key for key in TRAY_CHECKS if 'tray.'+key in checks}
    if not requested:
        return checks, {}
    evidence = {'desktop_before':desktop_instance()}
    try:
        with (folder/'gui.log').open('w') as log:
            sp.run(['cargo','build','--locked','--offline','-p','anykeys',
                    '--target-dir',str(core.ROOT/'target')], check=True, stdout=log, stderr=log, timeout=core.TESTING['check_timeout'])
            if core.fingerprint()!=snapshot:
                raise SystemExit('Изменения перед графической проверкой')
            core.cancelled(folder, time.time()+1)
            def probe(script, timeout):
                try:
                    raw = sp.check_output([sys.executable,'-B',str(core.ROOT/'scripts'/script),
                                           str(core.ROOT/'target/debug/anykeys')], text=True,stderr=log,timeout=timeout)
                except sp.CalledProcessError as error:
                    if not error.output:
                        raise
                    data = json.loads(error.output.splitlines()[-1])
                    if 'failure' not in data and 'unavailable' not in data:
                        raise
                    return data
                return json.loads(raw.splitlines()[-1])
            if 'watcher' in requested:
                evidence.update(probe('tray_recovery.py',45))
                if 'unavailable' in evidence:
                    evidence['watcher_error']=evidence.pop('unavailable')
            if requested-{'watcher'} and 'failure' not in evidence:
                evidence.update(probe('tray_check.py',100))
    except (OSError,ValueError,IndexError,RuntimeError,sp.SubprocessError) as error:
        evidence['unavailable']=str(error)
    if core.fingerprint()!=snapshot:
        raise SystemExit('Файлы изменились во время графической проверки')
    evidence['desktop_after']=desktop_instance()
    core.put(folder/'gui.json',json.dumps(evidence,ensure_ascii=False,indent=2))
    remaining = [c for c in checks if not (c.startswith('tray.') and c[5:] in requested and evidence.get(c[5:]))]
    return remaining,evidence


LOCAL_FILES = ('scripts/lab', 'scripts/tray_recovery.py', 'scripts/tray_check.py', 'docs/audit/team.md',
               'docs/audit/omarchy-audit.md', 'docs/audit/omarchy-review.md')

CASES = {**lab.CASES, **{'tray.'+k:v for k,v in TRAY_CHECKS.items()}}
OPTIONAL = ('hypr.session',)
BASE_CHECKS = {
    'cargo': ['cargo','test','--locked','--offline','--workspace'],
    'team': ['team','test'],
    'model': ['bash','tests/hyprland/run.sh','model'],
    'hypr': [sys.executable,'-B','tests/hyprland/auto.py'],
}

def tester_env(cwd):
    return {'CARGO_TARGET_DIR':str(cwd/'target')}

def doctor():
    for tool in ('git','codex','agtermctl','cargo','bwrap','podman'):
        print(tool,shutil.which(tool))

def pending():
    return ['tray.watcher'] if tray_changed() else []

def select(files):
    return list(package_checks())+pending()

def acceptance(evidence,digest):
    if not digest and package_checks():
        digest = lab.packages()[2]
        if digest not in evidence:
            raise SystemExit('SHA256 пакета отсутствует в результатах тестирования')
    return digest

def validate(digest):
    if lab.packages()[2]!=digest:
        raise SystemExit('Пакет изменился')

def recheck(digest,folder,snapshot):
    keys = [k for k in lab.CASES if k.startswith('omarchy.')]
    remaining,proof = core.gui_checks(folder,keys,snapshot)
    if remaining or proof.get('failure') or proof.get('package',{}).get('sha256')!=digest:
        raise SystemExit('Проверка меню не завершена: '+str(proof))
    return core.gui_report('',proof)
