"""Run with python -B -m unittest scripts.test_team."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import team


class ManualTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(root)
        self.enterContext(patch.multiple(team, ROOT=root, BASE=root/'target'))
        self.enterContext(patch.dict(os.environ, AGTERM_SOCKET='', AGTERM_WINDOW_ID='', AGTERM_WORKSPACE_ID=''))
        subprocess.run(['git', 'init', '-q', '-b', 'main'], check=True)
        Path('.gitignore').write_text('/target/\n')
        subprocess.run(['git', 'add', '.gitignore'], check=True)
        subprocess.run(['git', '-c', 'user.email=test@example.org', '-c', 'user.name=Test',
                        'commit', '-qm', 'init'], check=True)
        self.edit = lambda: None
        self.calls = []
        self.arch = 'PASS'
        self.report = team.MANUAL+'\nCHECK: test A'
        self.worker = self.enterContext(patch.object(team, 'worker', self.coordinate))
        team.main('develop', 'test')
        self.run_dir = next(p for p in team.BASE.iterdir() if p.is_dir())
        self.calls.clear()

    def test_approve_architecture(self):
        self.resume('PASS')
        self.arch = 'BLOCKED\nUse tray'
        with self.assertRaisesRegex(SystemExit, 'Blocked'):
            team.main('develop', 'indicator')
        uid = team.git('branch', '--show-current').split('-')[-1]
        run = team.BASE/uid
        original = (run/'ARCHITECT-1.md').read_text()
        self.assertIn('Use tray', team.approval_task(run))
        Path('extra').touch()
        with self.assertRaisesRegex(SystemExit, 'изменился'):
            team.main('approve', uid)
        Path('extra').unlink()
        # Older runs only stored the report path and status.
        team.save_state(run, dict(report='ARCHITECT-1.md'), 'BLOCKED')
        team.git('switch', 'main')
        with self.assertRaisesRegex(SystemExit, 'Переключитесь'):
            team.main('approve', uid)
        team.git('switch', 'dev/anykeys-'+uid)
        self.calls.clear()
        self.arch = 'PASS'
        team.main('approve', uid)
        self.assertEqual(self.calls, ['ARCHITECT', 'DEVELOPER', 'REVIEWER', 'TESTER'])
        prompt = next(run.glob('approve-*/ARCHITECT-1')).read_text()
        for item in ('indicator', 'утвердил', 'Use tray'):
            self.assertIn(item, prompt)
        self.assertEqual((run/'ARCHITECT-1.md').read_text(), original)
        with self.assertRaisesRegex(SystemExit, 'только BLOCKED'):
            team.main('approve', uid)

    def test_approve_rejects_other_blocks(self):
        for report in ('TESTER-1.md', '../ARCHITECT-1.md'):
            team.save_state(self.run_dir, dict(report=report), 'BLOCKED')
            with self.assertRaisesRegex(SystemExit, 'только BLOCKED'):
                team.main('approve', self.run_dir.name)
        self.assertEqual(self.calls, [])

    def coordinate(self, folder, role, mode, end, count):
        self.calls.append(role)
        if role=='DEVELOPER':
            self.edit()
        msg = {'TESTER': self.report, 'ARCHITECT': self.arch}.get(role, 'PASS')
        (folder/f'{role}-{count}.md').write_text(msg)

    def resume(self, status=None):
        if status:
            path = self.run_dir/'manual.json'
            rows = json.loads(path.read_text())
            rows[0].update(status=status, observed='measured')
            path.write_text(json.dumps(rows))
        team.main('resume', self.run_dir.name)

    def test_pass(self):
        with self.assertRaises(SystemExit):
            self.resume()
        self.resume('PASS')
        self.assertEqual(self.calls, ['COORDINATOR'])
        self.assertTrue((self.run_dir/'acceptance.md').exists())
        with self.assertRaises(SystemExit):
            self.resume()

    def test_fix(self):
        self.resume('FIX')
        self.assertEqual(self.calls, ['DEVELOPER', 'REVIEWER', 'TESTER'])
        state = json.loads((self.run_dir/'state.json').read_text())
        self.assertEqual(state['status'], team.MANUAL)
        self.assertNotEqual(state['results'], 'manual.json')

    def test_changed_files(self):
        Path('changed').touch()
        with self.assertRaises(SystemExit):
            self.resume('PASS')
        self.assertFalse(self.calls)

    def test_blocked(self):
        self.report = 'BLOCKED'
        with self.assertRaisesRegex(SystemExit, 'Blocked'):
            self.resume('FIX')
        self.assertFalse((self.run_dir/'acceptance.md').exists())

    def test_auto_only(self):
        manual = self.run_dir/'manual.json'
        before = manual.read_bytes()
        subprocess_run = subprocess.run
        with patch.object(team.sp, 'run', wraps=subprocess.run) as invoke:
            def fake(cmd, **kwargs):
                if cmd[0] == 'git':
                    return subprocess_run(cmd, **kwargs)
                self.assertNotIn('nested', cmd)
                return subprocess.CompletedProcess(cmd, 0)
            invoke.side_effect = fake
            team.main('auto-only', self.run_dir.name)
        state = json.loads((self.run_dir/'state.json').read_text())
        self.assertEqual(state['status'], team.MANUAL)
        self.assertEqual(state['auto_only']['status'], 'AUTO_ONLY_PASS')
        self.assertEqual(before, manual.read_bytes())
        self.assertFalse(self.calls)
        self.assertFalse((self.run_dir/'acceptance.md').exists())
        panel = json.loads(next(self.run_dir.glob('auto-*/monitor.json')).read_text())
        self.assertEqual((panel['status'], panel['done']), ('AUTO_ONLY_PASS', 4))

    def test_monitor_resume(self):
        panel = json.loads((self.run_dir/'monitor.json').read_text())
        self.assertEqual((panel['status'], panel['done']), (team.MANUAL, 3))
        self.resume('PASS')
        path = next(self.run_dir.glob('resume-*/monitor.json'))
        panel = json.loads(path.read_text())
        screen = team.render(path.parent, panel, panel['stop']+500)
        self.assertIn('5/5   100%', screen)
        self.assertNotIn('RUNNING', screen)

    def test_skip_manual_acceptance(self):
        path=self.run_dir/'manual.json'
        original=path.read_bytes()
        team.control('resume','',skip_manual=True)
        self.assertEqual(self.calls,['COORDINATOR'])
        self.assertEqual(path.read_bytes(),original)
        self.assertIn('SKIPPED test A',(self.run_dir/'acceptance.md').read_text())
        self.assertEqual(json.loads((self.run_dir/'state.json').read_text())['skipped'],['test A'])

    def test_skip_preserves_fix(self):
        path=self.run_dir/'manual.json'
        rows=json.loads(path.read_text())
        rows[0].update(status='FIX',observed='defect')
        path.write_text(json.dumps(rows))
        team.control('resume',self.run_dir.name,skip_manual=True)
        self.assertEqual(self.calls,['DEVELOPER','REVIEWER','TESTER'])

    def test_skip_rejects_partial_result(self):
        path=self.run_dir/'manual.json'
        rows=json.loads(path.read_text())
        rows[0]['observed']='defect'
        path.write_text(json.dumps(rows))
        with self.assertRaises(SystemExit):
            team.main('resume',self.run_dir.name,skip_manual=True)
        self.assertFalse(self.calls)

    def test_retry_pending_tester(self):
        old = (self.run_dir/'manual.json').read_bytes()
        team.control('retry','')
        self.assertEqual(self.calls,['TESTER'])
        state = team.pending_run(self.run_dir)
        self.assertNotEqual(state['results'],'manual.json')
        self.assertEqual((self.run_dir/'manual.json').read_bytes(),old)
        prompt = next(self.run_dir.glob('resume-*/TESTER-1')).read_text()
        self.assertIn('Повтори тестирование',prompt)
        self.assertIn('test A',prompt)

    def test_retry_tester_pass(self):
        self.report = 'PASS'
        team.main('retry',self.run_dir.name)
        self.assertEqual(self.calls,['TESTER','COORDINATOR'])
        self.assertTrue((self.run_dir/'acceptance.md').exists())

    def test_retry_snapshot_guard(self):
        Path('changed').touch()
        with self.assertRaisesRegex(SystemExit,'изменились'):
            team.main('retry',self.run_dir.name)
        self.assertFalse(self.calls)

    def test_changed_tray_runs_watcher_after_pass(self):
        self.resume('PASS')
        self.report='PASS'
        def edit():
            path=Path('crates/anykeys-app/src/tray.rs')
            path.parent.mkdir(parents=True)
            path.touch()
        self.edit=edit
        with patch.object(team,'gui_checks',return_value=([],{'watcher':'verified'})) as probe:
            team.main('develop','tray')
        self.assertEqual(probe.call_args.args[1],['tray.watcher'])
        self.assertEqual(self.calls[-2:],['TESTER','COORDINATOR'])

    def test_private_watcher_does_not_replace_visual_check(self):
        with patch.object(team,'desktop_instance',return_value={'tray':42}), patch.object(
                team,'fingerprint',return_value='snapshot'), patch.object(team.sp,'run'), patch.object(
                team.sp,'check_output',return_value='{"watcher":[1,2]}') as invoke:
            folder=self.run_dir/'gui-probe'
            folder.mkdir()
            remaining,evidence=team.gui_checks(folder,['tray.watcher','Quickshell'],'snapshot')
        self.assertEqual(remaining,['Quickshell'])
        self.assertEqual(invoke.call_count,1)
        self.assertTrue(invoke.call_args.args[0][2].endswith('tray_recovery.py'))

    def test_watcher_failure_blocks_acceptance(self):
        self.resume('PASS')
        self.report='PASS'
        with patch.object(team,'tray_changed',return_value=True), patch.object(
                team,'gui_checks',return_value=(['tray.watcher'],{'failure':'duplicate'})):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','tray')
        self.assertEqual(self.calls.count('COORDINATOR'),1)
        self.assertEqual(self.calls.count('TESTER'),3)

    def test_socket_requires_actual_execution(self):
        name=team.SOCKET_TEST
        ok=f'test {name} ... ok\ntest result: ok. 1 passed; 0 failed'
        self.assertEqual(team.socket_verdict(0,ok),'PASS')
        self.assertEqual(team.socket_verdict(0,'running 0 tests'),'UNAVAILABLE')
        self.assertEqual(team.socket_verdict(1,'bwrap: Operation not permitted'),'UNAVAILABLE')
        self.assertEqual(team.socket_verdict(101,f'test {name} ... FAILED\nassertion failed'),'FIX')

    def test_socket_denied_never_becomes_pass(self):
        self.resume('PASS')
        self.report='PASS'
        with patch.object(team,'socket_probe',return_value=('UNAVAILABLE','no sockets')):
            team.main('develop','test socket')
        uid=team.git('branch','--show-current').split('-')[-1]
        state=team.pending_run(team.BASE/uid)
        self.assertIn(team.SOCKET_TEST,state['checks'][0])
        self.assertEqual(self.calls.count('COORDINATOR'),1)

    def test_socket_defect_reaches_developer(self):
        self.resume('PASS')
        self.calls.clear()
        def fail(folder,end):
            (folder/'socket-test.log').write_text('assertion failed')
            return 'FIX','socket failure'
        with patch.object(team,'socket_probe',side_effect=fail):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','socket')
        self.assertEqual(self.calls.count('DEVELOPER'),3)
        self.assertNotIn('COORDINATOR',self.calls)

    def test_retry_after_blocked_tester(self):
        self.resume('PASS')
        self.report='BLOCKED\nRequired command unavailable'
        with self.assertRaisesRegex(SystemExit,'Blocked'):
            team.main('develop','socket')
        uid=team.git('branch','--show-current').split('-')[-1]
        self.calls.clear()
        self.report='PASS'
        with patch.object(team,'socket_probe',return_value=('PASS','verified socket')):
            team.main('retry',uid)
        self.assertEqual(self.calls,['TESTER','COORDINATOR'])
        answer=next((team.BASE/uid).glob('resume-*/TESTER-1.md'))
        self.assertIn('verified socket',answer.read_text())

    def test_graphics_to_acceptance(self):
        self.resume('PASS')
        self.report = team.MANUAL+'\nCHECK: tray.icon'
        with patch.object(team,'gui_checks',return_value=([],{'icon':{'screen':[[3,4,12]]}})):
            team.main('develop','test tray')
        self.assertEqual(self.calls[-2:],['TESTER','COORDINATOR'])
        self.assertEqual(team.git('branch','--show-current'),'main')

    def test_gui_pending_keeps_unavailable(self):
        state=json.loads((self.run_dir/'state.json').read_text())
        team.pause_manual(self.run_dir,self.run_dir,state['task'],state['plan'],state['change'],
                          state['review'],state['report'],['tray.settings','GNOME'])
        with patch.object(team,'gui_checks',return_value=(['GNOME'],{'settings':'mapped'})):
            team.main('gui',self.run_dir.name)
        pending=team.pending_run(self.run_dir)
        self.assertEqual(pending['checks'],['GNOME'])
        self.assertIn('mapped',pending['report'])
        panel=json.loads(next(self.run_dir.glob('gui-*/monitor.json')).read_text())
        self.assertEqual(panel['rows']['TESTER']['status'],team.MANUAL)
        self.assertFalse(self.calls)

    def test_running_tray_is_detected_without_contact(self):
        names = 'local.anykeys.Tray 123 anykeys\nio.github.itulinov.AnyKeys 234 python3\n'
        with patch.dict(os.environ,DBUS_SESSION_BUS_ADDRESS='private'), patch.object(
                team.sp,'check_output',return_value=names) as call:
            detected=team.desktop_instance()
        self.assertEqual(detected['tray'],123)
        self.assertEqual(detected['integration'],234)
        self.assertEqual(call.call_args.args[0][-1],'list')

    def test_optional_only_reaches_coordinator(self):
        self.resume('PASS')
        self.report=team.MANUAL+'\nOPTIONAL: GNOME'
        team.main('develop','optional')
        folder=next(d for d in team.BASE.iterdir() if d.is_dir() and d!=self.run_dir)
        self.assertEqual(self.calls[-2:],['TESTER','COORDINATOR'])
        self.assertIn('SKIPPED GNOME',(folder/'acceptance.md').read_text())
        self.assertIn('GNOME',(folder/'COORDINATOR-1').read_text())
        self.assertFalse((folder/'manual.json').exists())

    def test_required_dominates_optional(self):
        self.resume('PASS')
        self.report=team.MANUAL+'\nOPTIONAL: GNOME\nCHECK: config\nOPTIONAL: config'
        team.main('develop','mixed')
        folder=next(d for d in team.BASE.iterdir() if d.is_dir() and d!=self.run_dir)
        state=team.pending_run(folder)
        self.assertEqual(state['checks'],['config'])
        self.assertEqual(state['optional_skipped'],['GNOME'])
        self.run_dir=folder
        self.resume('PASS')
        self.assertIn('SKIPPED GNOME',(folder/'acceptance.md').read_text())

    def test_optional_defect_cannot_pass(self):
        self.resume('PASS')
        self.report=team.MANUAL+'\nOPTIONAL: tray.icon'
        with patch.object(team,'gui_checks',return_value=([],{'failure':'duplicate'})):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','test tray')
        self.assertEqual(self.calls.count('COORDINATOR'),1)

    def test_private_session_has_no_host_display(self):
        from scripts import tray_recovery
        with patch.dict(os.environ,WAYLAND_DISPLAY='live',DISPLAY='live',SWAYSOCK='live',
                        DBUS_SESSION_BUS_ADDRESS='live',HYPRLAND_INSTANCE_SIGNATURE='live'), patch.object(
                tray_recovery.sp,'call',return_value=0) as call:
            tray_recovery.isolated('anykeys')
        env=call.call_args.kwargs['env']
        self.assertEqual(env['WLR_BACKENDS'],'headless')
        self.assertNotIn('live',env.values())
        self.assertEqual(call.call_args.args[0][0],'dbus-run-session')

    def test_missing_isolation_keeps_checks(self):
        with patch.dict(os.environ,HYPRLAND_INSTANCE_SIGNATURE=''), patch.object(
                team,'desktop_instance',return_value={'tray':42}), patch.object(
                team,'fingerprint',return_value='snapshot'), patch.object(team.sp,'run'), patch.object(
                team.sp,'check_output',side_effect=FileNotFoundError('missing dbus-run-session')):
            folder=self.run_dir/'gui-probe'
            folder.mkdir()
            remaining,evidence=team.gui_checks(folder,['tray.icon','other'],'snapshot')
        self.assertIn('unavailable',evidence)
        self.assertEqual(remaining,['tray.icon','other'])

    def test_gui_failure_returns_to_developer(self):
        self.resume('PASS')
        self.report=team.MANUAL+'\nCHECK: tray.icon'
        with patch.object(team,'gui_checks',return_value=([],{'failure':'duplicate'})):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','test tray')
        self.assertEqual(self.calls.count('DEVELOPER'),3)
        self.assertEqual(self.calls.count('COORDINATOR'),1)

    def test_unavailable_panel_does_not_restart_agents(self):
        with patch.dict(os.environ,AGTERM_SOCKET='unavailable'), patch.object(
                team,'new_session',side_effect=OSError('no socket')) as session:
            team.main('audit','audit without panel')
        session.assert_called_once()
        self.assertEqual(session.call_args.args[1][0],'monitor')
        self.assertEqual(self.calls,['REVIEWER','ARCHITECT','COORDINATOR','REVIEWER'])

    def test_relay_without_sessions(self):
        original = team.put
        def respond(path,data):
            original(path,data)
            if path.suffix=='.ready':
                original(path.with_suffix('.agent'),'PASS')
            if path.name=='monitor.json' and 'reply-1.md' in data:
                original(path.parent/'reply-1.md','response')
        with patch.object(team,'put',respond), patch.object(team,'new_session') as session:
            team.main('relay','external review')
        session.assert_not_called()
        self.assertFalse(self.calls)
        self.assertTrue(next(team.BASE.glob('*/consensus.md')).is_file())

    def test_audit_panel(self):
        team.main('audit', 'test')
        path = next(team.BASE.glob('*/consensus.md')).parent
        panel = json.loads((path/'monitor.json').read_text())
        self.assertEqual((panel['status'], panel['done'], panel['limit']), ('PASS', 4, 2))

    def test_retry_and_silence(self):
        panel = team.Monitor(self.run_dir, 'demo', 'test', 'develop', 9999999999)
        panel.cycle(1)
        panel.begin('REVIEWER', Path('review.log'), 'Ревью')
        panel.result('FIX\nОшибка\033[2J')
        panel.cycle(2)
        panel.begin('DEVELOPER', Path('dev.log'), 'Исправления')
        start = panel.data['rows']['DEVELOPER']['start']
        screen = team.render(self.run_dir, panel.data, start+91)
        self.assertIn('Итерация 2/3', screen)
        self.assertIn('FIX Ошибка', screen)
        self.assertNotIn('\033', screen)
        self.assertIn('без новых данных', screen)
        log = self.run_dir/'dev.log'
        log.touch()
        os.utime(log, (start+90, start+90))
        self.assertNotIn('без новых данных', team.render(self.run_dir, panel.data, start+91))
        panel.finish('BLOCKED', 'Timeout')
        self.assertNotIn('RUNNING', team.render(self.run_dir, panel.data, start+92))

    def test_fast_forward_preserves_tracked_local_edits(self):
        path=Path('team.md')
        path.write_text('reviewed')
        team.git('add','team.md')
        team.git(*team.BOT,'commit','-m','reviewed')
        path.write_text('local edits')
        Path('feature').write_text('accepted')
        base=team.git('rev-parse','HEAD')
        team.merge_task(self.run_dir.name,base,team.fingerprint(),['team.md'],None)
        self.assertEqual(team.git('branch','--show-current'),'main')
        self.assertEqual(team.git('show','main:team.md'),'reviewed')
        self.assertEqual(team.git('show','main:feature'),'accepted')
        self.assertEqual(path.read_text(),'local edits')

    def test_fast_forward_refuses_busy_main(self):
        with tempfile.TemporaryDirectory() as worktree:
            team.git('worktree','add',worktree,'main')
            with self.assertRaisesRegex(SystemExit,'занята'):
                team.finish_fast_forward(team.git('branch','--show-current'),
                                          team.git('rev-parse','main'),team.git('rev-parse','HEAD'))

    def test_merge_and_cleanup(self):
        self.resume('PASS')
        base = team.git('rev-parse', 'main')
        Path('scripts').mkdir()
        Path('scripts/team.py').write_text('local only')
        Path('old').write_text('remove me')
        team.git('add', 'old')
        team.git('-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                 'commit', '-qm', 'fixture')
        def change():
            Path('old').unlink()
            Path('feature').write_text('accepted\n')
        self.edit = change
        self.report = 'PASS'
        team.main('develop', 'feature')
        self.assertEqual(team.git('branch', '--show-current'), 'main')
        self.assertEqual(team.git('branch', '--list', 'dev/anykeys-*'), '')
        self.assertEqual(team.git('show', 'main:feature'), 'accepted')
        self.assertEqual(team.git('ls-tree', '--name-only', 'main', 'old', 'scripts'), '')
        self.assertEqual(team.git('status', '--porcelain', '-uall'), '?? scripts/team.py')
        self.assertNotEqual(base, team.git('rev-parse', 'main'))

    def block_acceptance(self):
        def blocked(folder, role, mode, end, count):
            self.assertEqual(role, 'COORDINATOR')
            (folder/f'{role}-{count}.md').write_text('BLOCKED\nmissing proof')
        with patch.object(team,'worker',blocked), self.assertRaisesRegex(SystemExit,'Blocked'):
            self.resume('PASS')

    def test_accept_only(self):
        self.block_acceptance()
        team.control('accept',self.run_dir.name)
        self.assertEqual(self.calls,['COORDINATOR'])
        self.assertIn('measured',next(self.run_dir.glob('resume-*/evidence.md')).read_text())
        self.assertTrue((self.run_dir/'acceptance.md').exists())

    def test_accept_rejects_changes(self):
        self.block_acceptance()
        Path('changed').write_text('changed')
        with self.assertRaisesRegex(SystemExit,'изменились'):
            team.main('accept',self.run_dir.name)
        self.assertFalse(self.calls)

    def test_retry_coordinator_requires_menu_evidence(self):
        with patch.object(team,'package_checks',return_value=list(team.lab.CASES)), \
             patch.object(team.lab,'packages',return_value=(None,None,'digest')):
            state_path = self.run_dir/'state.json'
            state = json.loads(state_path.read_text())
            state['report'] += '\ndigest'
            state_path.write_text(json.dumps(state))
            self.block_acceptance()
            with patch.object(team.lab,'packages',return_value=(None,None,'changed')), self.assertRaisesRegex(SystemExit,'Пакет'):
                team.main('accept',self.run_dir.name)
            with patch.object(team,'gui_checks',return_value=(['omarchy.launch'],{})), \
                 self.assertRaisesRegex(SystemExit,'меню'):
                team.main('retry',self.run_dir.name)
            self.assertFalse(self.calls)
            with patch.object(team,'gui_checks',return_value=([],{'package':{'sha256':'digest'}})) as gui:
                team.main('accept',self.run_dir.name)
            self.assertEqual(set(gui.call_args.args[1]),{'omarchy.discovery','omarchy.icon','omarchy.launch'})
            self.assertEqual(self.calls,['COORDINATOR'])

    def test_resume_merges_changes(self):
        self.edit = lambda: Path('feature').write_text('manual\n')
        self.resume('FIX')
        self.assertEqual(team.git('branch', '--show-current'), 'dev/anykeys-'+self.run_dir.name)
        rows = json.loads((self.run_dir/'manual.json').read_text())
        rows[0].update(status='PASS', observed='verified')
        state = json.loads((self.run_dir/'state.json').read_text())
        (self.run_dir/state['results']).write_text(json.dumps(rows))
        team.main('resume', self.run_dir.name)
        self.assertEqual(team.git('show', 'main:feature'), 'manual')
        self.assertEqual(team.git('branch', '--show-current'), 'main')

    def test_main_moves_during_acceptance(self):
        def coordinate(*args):
            self.coordinate(*args)
            if args[1]!='COORDINATOR':
                return
            new = team.git('-c', 'user.name=Test', '-c', 'user.email=test@example.org',
                           'commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'other work')
            team.git('update-ref', 'refs/heads/main', new)
        with patch.object(team, 'worker', coordinate):
            self.resume('PASS')
        self.assertEqual(self.calls, ['COORDINATOR', 'DEVELOPER', 'REVIEWER', 'TESTER'])
        state = json.loads((self.run_dir/'state.json').read_text())
        self.assertEqual(state['status'], team.MANUAL)
        self.assertEqual(team.git('branch', '--show-current'), 'dev/anykeys-'+self.run_dir.name)
        self.assertFalse((self.run_dir/'acceptance.md').exists())

    def conflict_fixture(self, repair):
        self.resume('PASS')
        self.report = 'PASS'
        self.calls.clear()
        def edit():
            feature = Path('feature')
            if not feature.exists():
                feature.write_text('task\n')
                blob = team.git('hash-object', '-w', 'feature')
                feature.write_text('main\n')
                team.git('add', 'feature')
                tree = team.git('write-tree')
                team.git('restore', '--staged', 'feature')
                feature.write_text(team.git('cat-file', 'blob', blob)+'\n')
                other = team.git(*team.BOT, 'commit-tree', tree, '-p', 'main', '-m', 'parallel')
                team.git('update-ref', 'refs/heads/main', other)
            elif repair and '<<<<<<<' in feature.read_text():
                self.assertEqual(team.git('show', 'main:feature'), 'main')
                feature.write_text('main\ntask\n')
        self.edit = edit
        team.main('develop', 'integration')

    def test_conflict_retested(self):
        self.conflict_fixture(True)
        self.assertEqual(team.git('show', 'main:feature'), 'main\ntask')
        self.assertEqual(team.git('branch', '--show-current'), 'main')
        self.assertEqual(team.git('branch', '--list', 'dev/anykeys-*'), '')
        self.assertEqual(self.calls.count('REVIEWER'), 2)
        self.assertEqual(self.calls.count('TESTER'), 2)
        self.assertEqual(self.calls.count('COORDINATOR'), 2)

    def test_conflict_markers_block_merge(self):
        with self.assertRaisesRegex(SystemExit, 'конфликты'):
            self.conflict_fixture(False)
        self.assertEqual(team.git('show', 'main:feature'), 'main')
        self.assertTrue(team.git('branch', '--show-current').startswith('dev/anykeys-'))
        self.assertEqual(self.calls.count('TESTER'), 1)

    def test_resume_interrupted_review(self):
        self.resume('PASS')
        self.calls.clear()
        real = team.recover_agent
        def fail_review(folder, role, *args):
            if role == 'REVIEWER':
                raise SystemExit('lost')
            return real(folder, role, *args)
        with patch.object(team, 'recover_agent', fail_review):
            with self.assertRaisesRegex(SystemExit, 'lost'):
                team.main('develop','new task')
        uid = team.git('branch','--show-current').split('-')[-1]
        self.assertEqual(self.calls,['ARCHITECT','DEVELOPER'])
        Path('extra').touch()
        with self.assertRaisesRegex(SystemExit, 'изменился'):
            team.main('retry',uid)
        Path('extra').unlink()
        self.calls.clear()
        team.main('resume',uid)
        self.assertEqual(self.calls,['REVIEWER','TESTER'])


class LabTests(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package=self.folder/'pkg'
        self.package.write_bytes(b'pkg')
        self.meta=(self.package,None,team.hashlib.sha256(b'pkg').hexdigest())

    def test_isolated_data(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            data=team.lab.generate(root)
            directory=root/'home/test/.config/anykeys'
            for name in ('config.json','last-good.json'):
                self.assertEqual(json.loads((directory/name).read_text()),data)
            self.assertNotEqual(data['revision'],json.loads(Path('extension/default.json').read_text())['revision'])

    def test_both_modes_required_and_cleanup(self):
        folders=[]
        def execute(cmd,log,folder,timeout):
            folders.append(cmd[2])
            log.write_text('PASS hypr.launch native\nPASS hypr.paste native\nPASS hypr.paste lua\n')
            return 0
        with patch.object(team.lab,'execute',execute):
            results,_=team.lab.profile('hypr',self.folder,self.meta)
        self.assertEqual(results,{'hypr.paste':'lab-hypr.log'})
        self.assertFalse(folders[0].exists())

    def test_cleanup_after_failure(self):
        folders=[]
        def fail(cmd,log,folder,timeout):
            folders.append(cmd[2])
            log.write_text('PASS hypr.paste native\nPASS hypr.paste lua')
            return 1
        with patch.object(team.lab,'packages',return_value=self.meta), patch.object(team.lab,'execute',fail):
            report=team.lab.run(self.folder,['hypr.paste'])
        self.assertIn('failure',report)
        self.assertNotIn('hypr.paste',report)
        self.assertFalse(folders[0].exists())

    def test_unavailable_stays_pending(self):
        with patch.object(team,'fingerprint',return_value='clean'),patch.object(
                team.lab,'packages',side_effect=FileNotFoundError('missing archive')):
            pending,report=team.gui_checks(self.folder,['arch.install','other'],'clean')
        self.assertEqual(pending,['arch.install','other'])
        self.assertIn('arch_unavailable',report)

    def test_os_checks_excluded_but_local_checks_kept(self):
        with patch.object(team,'fingerprint',return_value='clean'):
            pending,report=team.gui_checks(self.folder,['На Ubuntu проверить сборку DEB',
                                                        'bash -n scripts/build-deb.sh'],'clean')
        self.assertEqual(pending,['bash -n scripts/build-deb.sh'])
        self.assertEqual(len(report['out_of_scope']),1)

    def test_corrupt_package_is_rejected(self):
        with patch.object(team.lab,'packages',side_effect=ValueError('bad checksum')):
            report=team.lab.run(self.folder,['arch.install'])
        self.assertEqual(report['failure'],'bad checksum')

    def test_arch_profile_preserves_manual_checks(self):
        with patch.object(team,'fingerprint',return_value='clean'),patch.object(
                team.lab,'run',return_value={'arch.install':'log'}):
            remaining,_=team.gui_checks(self.folder,['arch.install','arch.upgrade','other'],'clean')
        self.assertEqual(remaining,['arch.upgrade','other'])


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.panel = Mock()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(team.time,'sleep'))
        self.enterContext(patch.object(team,'BASE',self.folder))

    def run_agent(self, launch):
        def request(n):
            return self.folder/f'DEVELOPER-{n+1}'
        def worker(folder,role,mode,end,count):
            launch(role,folder/f'{role}-{count}')
        with patch.object(team,'worker',worker):
            return team.recover_agent(self.folder,'DEVELOPER','develop',team.time.time()+100,
                                      self.panel,request)

    def test_restart_once(self):
        def launch(role,p):
            if p.name.endswith('1'):
                p.with_suffix('.pid').write_text('123')
                raise OSError('lost session')
            p.with_suffix('.md').write_text('PASS')
        self.assertEqual(self.run_agent(launch)[1],'PASS')
        self.assertTrue((self.folder/'DEVELOPER-1.cancel').exists())
        self.assertEqual(team.time.sleep.call_count,15)

    def test_retry_limit(self):
        def launch(role,p):
            p.with_suffix('.pid').write_text('123')
            raise OSError('offline')
        with self.assertRaisesRegex(SystemExit,'исчерпаны'):
            self.run_agent(launch)
        self.assertEqual(len(list(self.folder.glob('*.failure'))),4)
        self.assertEqual(team.time.sleep.call_count,105)

    def test_stop_during_backoff(self):
        def launch(role,p):
            (self.folder/'stop').touch()
            p.with_suffix('.pid').write_text('123')
            raise OSError('offline')
        with self.assertRaisesRegex(SystemExit,'Остановлено'):
            self.run_agent(launch)
        self.assertEqual(len(list(self.folder.glob('*.failure'))),1)

    def test_duplicate_worker(self):
        with (self.folder/'agent.lock').open('a') as lock:
            team.fcntl.flock(lock,team.fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                team.execute_agent(self.folder/'p',[],None,None,'',None,0)

    def test_blocked_is_not_a_crash(self):
        def launch(role,p):
            p.with_suffix('.md').write_text('BLOCKED\nDecision')
        self.assertTrue(self.run_agent(launch)[1].startswith('BLOCKED'))
        team.time.sleep.assert_not_called()

    def test_all_roles_start_directly(self):
        codex = self.folder/'codex'
        codex.write_text("""#!/bin/sh
test "$5" = "-o" && test "$HTTPS_PROXY" = "test-proxy" || exit 1
printf '%s' "$PPID" > "$6"
""")
        codex.chmod(0o700)
        with patch.dict(os.environ,PATH=str(self.folder),HTTPS_PROXY='test-proxy'), patch.object(
                team,'new_session',side_effect=AssertionError('unexpected worker session')):
            for role in team.ROLES+['COORDINATOR']:
                def request(n):
                    p=self.folder/f'{role}-{n+1}'
                    p.write_text('test')
                    return p
                answer,msg = team.recover_agent(self.folder,role,'develop',team.time.time()+100,
                                                self.panel,request)
                self.assertEqual(msg,str(os.getpid()))
                self.assertEqual(answer.name,role+'-1.md')
                self.assertTrue(answer.with_suffix('.pid').exists())
        self.assertFalse((self.folder/'proxy.json').exists())
        self.assertFalse(any('RESTART' in str(c) for c in self.panel.publish.call_args_list))

    def test_direct_worker_cancelled_before_start(self):
        (self.folder/'stop').touch()
        with patch.object(team.sp,'Popen') as launch, self.assertRaisesRegex(SystemExit,'Остановлено'):
            team.worker(self.folder,'TESTER','develop',team.time.time()+60,1)
        launch.assert_not_called()
