"""Fixed test profiles for AnyKeys. No commands are taken from agent reports."""
from functools import cmp_to_key
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import tempfile
import time
import tomllib

from .fixtures import generate

LAB = Path(__file__).resolve().parent
CASES = {
    'omarchy.discovery': 'Поиск AnyKeys через меню приложений Omarchy',
    'omarchy.icon': 'Значок результата поиска соответствует PNG из пакета',
    'omarchy.launch': 'Enter в меню открывает редактор из пакета',
    'arch.install': 'Чистая установка pacman без Rust/Cargo, владелец root и учёт файлов пакета',
    'arch.upgrade': 'Обновление с предыдущего пакета и удаление с проверкой обеих конфигураций',
    'hypr.launch': 'Запуск .desktop и закрытие редактора во вложенном Hyprland, проверка иконки',
    'hypr.paste': 'Загрузка модулей и вставка в терминал после закрытия редактора',
    'hypr.reload': 'Обновление настроек и проверка нового текста в Native и Lua',
    'hypr.session': 'Два цикла старта служб systemd и проверка единственного обработчика',
}


def packages():
    version=tomllib.loads(Path('crates/anykeys-app/Cargo.toml').read_text())['package']['version']
    candidates=list(Path('dist').glob(f'anykeys-{version}-*-x86_64.pkg.tar.zst'))
    if len(candidates)!=1:
        raise FileNotFoundError(f'Ожидается один пакет AnyKeys {version} в dist/')
    current=candidates[0].resolve()
    digest=hashlib.sha256(current.read_bytes()).hexdigest()
    if Path(str(current)+'.sha256').read_text().split()[0]!=digest:
        raise ValueError('Неверная SHA256 пакета')
    release = current.name.split('-',1)[1].rsplit('-',1)[0]
    if sp.check_output(['pacman','-Qp',current],text=True).split()!=['anykeys',release]:
        raise ValueError('Имя или версия не совпадает с метаданными пакета')
    previous=os.environ.get('ANYKEYS_PREVIOUS_PACKAGE')
    if previous:
        old=Path(previous).resolve(strict=True)
    else:
        def older():
            for directory in (Path('dist'),Path('target/accept111')):
                for path in directory.rglob('anykeys-*-x86_64.pkg.tar.zst'):
                    parts=path.name.split('-')
                    if len(parts)==4 and sp.check_output(['vercmp',parts[1],version],text=True).strip()=='-1':
                        yield path
        def compare(left,right):
            versions=[p.name.split('-',1)[1].rsplit('-',1)[0] for p in (left,right)]
            return int(sp.check_output(['vercmp',*versions])) or (left.stat().st_mtime_ns-right.stat().st_mtime_ns)
        old=max(older(),key=cmp_to_key(compare),default=None)
    if old:
        name,installed=sp.check_output(['pacman','-Qp',old],text=True).split()
        if name!='anykeys' or int(sp.check_output(['vercmp',installed,release]))>=0:
            raise ValueError('Нужен предыдущий выпуск AnyKeys')
    return current,old,digest


def execute(command,log,folder,timeout):
    with log.open('w') as stream, sp.Popen(command,stdout=stream,stderr=sp.STDOUT,
                                          start_new_session=True) as proc:
        deadline=time.monotonic()+timeout
        try:
            while proc.poll() is None:
                if (folder/'stop').exists():
                    raise SystemExit('Остановлено пользователем')
                if time.monotonic()>=deadline:
                    raise TimeoutError('Истёк срок испытания')
                time.sleep(.25)
            return proc.returncode
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid,signal.SIGTERM)
                    proc.wait(timeout=8)
                except sp.TimeoutExpired:
                    os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass


def profile(group,folder,package):
    log=folder/f'lab-{group}.log'
    with tempfile.TemporaryDirectory(prefix='anykeys-lab-') as name:
        work=Path(name)
        current,old,digest=package
        generate(work)
        if os.getuid()==0:
            raise PermissionError('Запускайте лабораторию от обычного пользователя')
        if group in ('arch','session') and not shutil.which('podman'):
            raise FileNotFoundError('Нужен rootless Podman')
        cmd=['bash',LAB/(group+'.sh'),work,current,old or '']
        code=execute(cmd,log,folder,180)
        if group=='omarchy':
            screenshot=work/'proof/menu.png'
            if screenshot.is_file() and not screenshot.is_symlink():
                shutil.copyfile(screenshot,folder/'omarchy-menu.png')
            elif code==0:
                raise ValueError('Нет снимка меню Omarchy')
        text=log.read_text(errors='replace')
        if hashlib.sha256(current.read_bytes()).hexdigest()!=digest:
            raise ValueError('Пакет изменился во время испытаний')
        if code==77 or (code and any(x in text for x in ('bwrap:','Failed to obtain podman configuration','cannot clone:','Operation not permitted: clone'))):
            return {},text[-500:] or 'Недоступно окружение '+group
        if code:
            raise ValueError(f'{group}: ошибка {code}, {log.name}\n{text[-700:]}')
        lines=text.splitlines()
        passed={}
        for case in CASES:
            if group!=('session' if case=='hypr.session' else case.split('.')[0]):
                continue
            if group=='hypr':
                ok=all(f'PASS {case} {mode}' in lines for mode in ('native','lua'))
            elif case=='hypr.session':
                ok='PASS hypr.session' in lines
            else:
                ok='PASS '+case in lines
            if ok:
                passed[case]=log.name
        return passed,'; '.join(l for l in lines if l.startswith('UNAVAILABLE'))


def run(folder,checks):
    results={}
    groups={'session' if item=='hypr.session' else item.split('.')[0] for item in checks if item in CASES}
    package=None
    for group in sorted(groups):
        try:
            if package is None:
                package=packages()
                current,old,digest=package
                results['package']={'file':str(current),'bytes':current.stat().st_size,
                                    'sha256':digest,'previous':old.name if old else None}
            passed,limits=profile(group,folder,package)
            results.update(passed)
            if limits:
                results[group+'_unavailable']=limits
            if group=='arch' and not package[1]:
                results['arch_upgrade_unavailable']='Не найден предыдущий пакет'
        except (OSError,sp.SubprocessError) as error:
            results[group+'_unavailable']=str(error)
        except (ValueError,IndexError) as error:
            results['failure']=str(error)
            break
    (folder/'lab.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
    return results
