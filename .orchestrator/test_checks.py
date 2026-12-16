"""Run with team test."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator import engine as team
from orchestrator.fixtures import ProfileCase

class Checks(ProfileCase):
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
        with patch.object(team.lab,'desktop_instance',return_value={'tray':42}), patch.object(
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
        with patch.object(team.lab,'tray_changed',return_value=True), patch.object(
                team,'gui_checks',return_value=(['tray.watcher'],{'failure':'duplicate'})):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','tray')
        self.assertEqual(self.calls.count('COORDINATOR'),1)
        self.assertEqual(self.calls.count('TESTER'),9)

    def test_socket_requires_actual_execution(self):
        name=team.lab.SOCKET_TEST
        ok=f'test {name} ... ok\ntest result: ok. 1 passed; 0 failed'
        self.assertEqual(team.lab.socket_verdict(0,ok),'PASS')
        self.assertEqual(team.lab.socket_verdict(0,'running 0 tests'),'UNAVAILABLE')
        self.assertEqual(team.lab.socket_verdict(1,'bwrap: Operation not permitted'),'UNAVAILABLE')
        self.assertEqual(team.lab.socket_verdict(101,f'test {name} ... FAILED\nassertion failed'),'FIX')

    def test_socket_denied_never_becomes_pass(self):
        self.resume('PASS')
        self.report='PASS'
        with patch.object(team.lab,'before_tests',return_value=('UNAVAILABLE','no sockets')):
            team.main('develop','test socket')
        uid=team.git('branch','--show-current').split('-')[-1]
        state=team.pending_run(team.BASE/uid)
        self.assertIn(team.lab.SOCKET_TEST,state['checks'][0])
        self.assertEqual(self.calls.count('COORDINATOR'),1)

    def test_socket_defect_reaches_developer(self):
        self.resume('PASS')
        self.calls.clear()
        def fail(folder,end):
            (folder/'socket-test.log').write_text('assertion failed')
            return 'FIX','socket failure'
        with patch.object(team.lab,'before_tests',side_effect=fail):
            with self.assertRaisesRegex(SystemExit,'Unresolved'):
                team.main('develop','socket')
        self.assertEqual(self.calls.count('DEVELOPER'),9)
        self.assertNotIn('COORDINATOR',self.calls)

    def test_retry_after_blocked_tester(self):
        self.resume('PASS')
        self.report='BLOCKED\nRequired command unavailable'
        with self.assertRaisesRegex(SystemExit,'Blocked'):
            team.main('develop','socket')
        uid=team.git('branch','--show-current').split('-')[-1]
        self.calls.clear()
        self.report='PASS'
        with patch.object(team.lab,'before_tests',return_value=('PASS','verified socket')):
            team.main('retry',uid)
        self.assertEqual(self.calls,['TESTER','COORDINATOR'])
        answer=next((team.BASE/uid).glob('resume-*/TESTER-1.md'))
        self.assertIn('verified socket',answer.read_text())

    def test_running_tray_is_detected_without_contact(self):
        names = 'local.anykeys.Tray 123 anykeys\nio.github.itulinov.AnyKeys 234 python3\n'
        with patch.dict(os.environ,DBUS_SESSION_BUS_ADDRESS='private'), patch.object(
                team.sp,'check_output',return_value=names) as call:
            detected=team.lab.desktop_instance()
        self.assertEqual(detected['tray'],123)
        self.assertEqual(detected['integration'],234)
        self.assertEqual(call.call_args.args[0][-1],'list')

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
                team.lab,'desktop_instance',return_value={'tray':42}), patch.object(
                team,'fingerprint',return_value='snapshot'), patch.object(team.sp,'run'), patch.object(
                team.sp,'check_output',side_effect=FileNotFoundError('missing dbus-run-session')):
            folder=self.run_dir/'gui-probe'
            folder.mkdir()
            remaining,evidence=team.gui_checks(folder,['tray.icon','other'],'snapshot')
        self.assertIn('unavailable',evidence)
        self.assertEqual(remaining,['tray.icon','other'])

    def test_retry_coordinator_requires_menu_evidence(self):
        with patch.object(team.lab,'package_checks',return_value=list(team.lab.lab.CASES)), \
             patch.object(team.lab.lab,'packages',return_value=(None,None,'digest')):
            state_path = self.run_dir/'state.json'
            state = json.loads(state_path.read_text())
            state['report'] += '\ndigest'
            state_path.write_text(json.dumps(state))
            self.block_acceptance()
            with patch.object(team.lab.lab,'packages',return_value=(None,None,'changed')), self.assertRaisesRegex(SystemExit,'Пакет'):
                team.main('accept',self.run_dir.name)
            with patch.object(team,'gui_checks',return_value=(['omarchy.launch'],{})), \
                 self.assertRaisesRegex(SystemExit,'меню'):
                team.main('retry',self.run_dir.name)
            self.assertFalse(self.calls)
            with patch.object(team,'gui_checks',return_value=([],{'package':{'sha256':'digest'}})) as gui:
                team.main('accept',self.run_dir.name)
            self.assertEqual(set(gui.call_args.args[1]),{'omarchy.discovery','omarchy.icon','omarchy.launch'})
            self.assertEqual(self.calls,['COORDINATOR'])

class LabTests(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package=self.folder/'pkg'
        self.package.write_bytes(b'pkg')
        self.meta=(self.package,None,team.hashlib.sha256(b'pkg').hexdigest())

    def test_isolated_data(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            data=team.lab.lab.generate(root)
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
        with patch.object(team.lab.lab,'execute',execute):
            results,_=team.lab.lab.profile('hypr',self.folder,self.meta)
        self.assertEqual(results,{'hypr.paste':'lab-hypr.log'})
        self.assertFalse(folders[0].exists())

    def test_cleanup_after_failure(self):
        folders=[]
        def fail(cmd,log,folder,timeout):
            folders.append(cmd[2])
            log.write_text('PASS hypr.paste native\nPASS hypr.paste lua')
            return 1
        with patch.object(team.lab.lab,'packages',return_value=self.meta), patch.object(team.lab.lab,'execute',fail):
            report=team.lab.lab.run(self.folder,['hypr.paste'])
        self.assertIn('failure',report)
        self.assertNotIn('hypr.paste',report)
        self.assertFalse(folders[0].exists())

    def test_unavailable_stays_pending(self):
        with patch.object(team,'fingerprint',return_value='clean'),patch.object(
                team.lab.lab,'packages',side_effect=FileNotFoundError('missing archive')):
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
        with patch.object(team.lab.lab,'packages',side_effect=ValueError('bad checksum')):
            report=team.lab.lab.run(self.folder,['arch.install'])
        self.assertEqual(report['failure'],'bad checksum')

    def test_arch_profile_preserves_manual_checks(self):
        with patch.object(team,'fingerprint',return_value='clean'),patch.object(
                team.lab.lab,'run',return_value={'arch.install':'log'}):
            remaining,_=team.gui_checks(self.folder,['arch.install','arch.upgrade','other'],'clean')
        self.assertEqual(remaining,['arch.upgrade','other'])
