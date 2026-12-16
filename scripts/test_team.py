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
        original = subprocess.check_output

        def session(cmd, **kwargs):
            if cmd[0] != 'agtermctl':
                return original(cmd, **kwargs)
            return 'test'

        def respond(path, data):
            put(path, data)
            if path.name.split('-')[0] in team.ROLES:
                role = path.name.split('-')[0]
                self.calls.append(role)
                if role == 'DEVELOPER':
                    self.edit()
                put(path.with_suffix('.md'), {'TESTER': self.report, 'ARCHITECT': self.arch}.get(role, 'PASS'))

        put = team.put
        self.enterContext(patch.object(team.sp, 'check_output', session))
        self.enterContext(patch.object(team, 'put', respond))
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
        (folder/f'{role}-{count}.md').write_text('PASS')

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
