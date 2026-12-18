"""Exercise the Bash installer in a temporary directory without root."""

import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        (self.tools / 'dirname').symlink_to(shutil.which('dirname'))
        (self.tools / 'python3').symlink_to(sys.executable)
        for name in ('ip', 'ss', 'nft'):
            (self.tools / name).symlink_to('/bin/false')
        for name in ('re_port.py', 're_port_config.json'):
            shutil.copyfile(ROOT / name, self.root / name)
        # Run only a relocated copy. Keep the real installer's root check intact.
        script = (ROOT / 'install.sh').read_text().replace('$EUID', '0')
        self.assertEqual(script.count("ROOT = Path('/')"), 1)
        script = script.replace("ROOT = Path('/')", "ROOT = Path.cwd()")
        self.script = self.root / 'install.sh'
        self.script.write_text(script)
        self.binary = self.root / 'usr/local/bin/re.port'
        self.config = self.root / 'etc/re-port/re_port_config.json'
        self.registry = self.root / 'var/lib/re-port/re_port_registry.json'

        self.old_config = self.root / 'etc/re.port/config.json'
        self.old_registry = self.root / 'var/lib/re.port/registry.json'
        self.old_lock = self.old_registry.with_suffix('.json.lock')
        self.lock = self.registry.with_suffix('.json.lock')

    def install(self):
        return subprocess.run(['/bin/bash', str(self.script)], cwd=self.root,
                              env={'PATH': str(self.tools)}, capture_output=True, text=True, timeout=10)

    def test_missing_dependencies_before_changes(self):
        for name in ('ss', 'nft'):
            (self.tools / name).unlink()
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ss nft', result.stderr)
        self.assertFalse((self.root / 'etc').exists())
        self.assertFalse(self.binary.exists())

    def test_python_check_before_changes(self):
        python = self.tools / 'python3'
        python.unlink()
        python.symlink_to('/bin/false')
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Python 3.8', result.stderr)
        self.assertFalse(self.config.exists())

    def test_install_and_upgrade(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.access(self.binary, os.X_OK))
        self.assertEqual(self.config.read_bytes(), (ROOT / 're_port_config.json').read_bytes())
        self.assertFalse(self.registry.exists())
        self.assertEqual(self.registry.parent.stat().st_mode & 0o777, 0o700)
        self.config.write_text('{"block_size": 64}')
        self.config.chmod(0o600)
        self.registry.write_text('existing data')
        self.binary.write_text('previous release')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.binary.read_bytes(), (ROOT / 're_port.py').read_bytes())
        self.assertEqual(self.config.read_text(), '{"block_size": 64}')
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.registry.read_text(), 'existing data')

    def legacy(self):
        self.old_config.parent.mkdir(parents=True, mode=0o750)
        self.old_registry.parent.mkdir(parents=True, mode=0o700)
        self.old_config.write_bytes(b'{"block_size": 24}\n')
        self.old_config.chmod(0o640)
        self.old_registry.write_bytes(b'{"machines": {}, "excluded": []}\n')
        self.old_registry.chmod(0o600)
        self.old_lock.write_bytes(b'lock')
        self.old_lock.chmod(0o640)
        self.binary.parent.mkdir(parents=True)
        self.binary.write_text('original executable')

    @staticmethod
    def snapshot(path):
        st = path.stat()
        return (st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode,
                path.read_bytes() if path.is_file() else None)

    def test_migration_preserves_tree_and_metadata(self):
        self.legacy()
        backup = self.old_registry.parent / 'backups/old/snapshot.json'
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b'backup')
        extra = self.old_config.parent / '.custom'
        extra.write_bytes(b'other data')
        paths = {self.old_config: self.config, self.old_registry: self.registry,
                 self.old_lock: self.lock, self.old_config.parent: self.config.parent,
                 self.old_registry.parent: self.registry.parent,
                 backup: self.registry.parent / 'backups/old/snapshot.json',
                 extra: self.config.parent / '.custom'}
        expected = {target: self.snapshot(old) for old, target in paths.items()}
        for _ in range(2):
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            for path, snapshot in expected.items():
                self.assertEqual(self.snapshot(path), snapshot)
            self.assertFalse(self.old_registry.exists())
            self.assertFalse(self.old_config.exists())
            self.assertEqual(self.binary.read_bytes(), (ROOT / 're_port.py').read_bytes())

    def test_conflicts_abort_before_moving_either_tree(self):
        self.legacy()
        for path in (self.registry, self.config, self.lock,
                     self.registry.parent / 'backups/another.json',
                     self.old_config.parent / self.config.name,
                     self.old_registry.parent / self.registry.name):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'different')
                before = {p: self.snapshot(p) for p in (self.old_config, self.old_registry,
                                                         self.old_lock, self.binary, path)}
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                for p, snapshot in before.items():
                    self.assertEqual(self.snapshot(p), snapshot)
                path.unlink()
                for directory in (self.registry.parent / 'backups', self.registry.parent,
                                  self.config.parent):
                    if directory.exists():
                        directory.rmdir()

    def test_symlink_and_unverified_staging_refused(self):
        self.legacy()
        self.old_lock.unlink()
        self.old_lock.symlink_to(self.old_config)
        self.assertNotEqual(self.install().returncode, 0)
        self.old_lock.unlink()
        self.config.parent.symlink_to(self.root / 'missing')
        self.assertNotEqual(self.install().returncode, 0)
        self.config.parent.unlink()
        stage = self.old_registry.parent.with_name('.re_port_migration')
        stage.mkdir()
        self.assertNotEqual(self.install().returncode, 0)
        self.assertTrue(stage.is_dir())
        self.assertTrue(self.old_registry.is_file())

    def test_busy_cli_and_installer(self):
        self.legacy()
        for path in (self.old_lock, self.binary.parent):
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.assertIn('busy', self.install().stderr)
                self.assertEqual(self.binary.read_text(), 'original executable')
                self.assertTrue(self.old_config.is_file())
            finally:
                os.close(fd)
        with self.old_lock.open() as waiting:
            self.assertEqual(self.install().returncode, 0)
            self.assertTrue(os.path.samestat(os.fstat(waiting.fileno()), self.lock.stat()))
            fcntl.flock(waiting, fcntl.LOCK_EX)
            self.assertIn('busy', self.install().stderr)
            with self.assertRaises(OSError):
                self.old_registry.write_text('stale writer')

    def test_interrupted_migration_resumes_after_each_rename(self):
        original = self.script.read_text()
        for step in range(1, 8):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ('re_port.py', 're_port_config.json'):
                    shutil.copyfile(self.root / name, root / name)
                old = root / 'var/lib/re.port'
                old.mkdir(parents=True)
                (old / 'registry.json').write_bytes(b'original')
                config = root / 'etc/re.port'
                config.mkdir(parents=True)
                (config / 'config.json').write_bytes(b'custom')
                script = root / 'install.sh'
                script.write_text(original.replace('    sync(target.parent)', f'''
    move.count = getattr(move, 'count', 0) + 1
    if move.count == {step}:
        os._exit(99)
    sync(target.parent)'''))
                def run():
                    return subprocess.run(['/bin/bash', str(script)], cwd=root, timeout=10,
                                          env={'PATH': str(self.tools)}, capture_output=True)
                self.assertEqual(run().returncode, 99)
                script.write_text(original)
                result = run()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'var/lib/re-port/re_port_registry.json').read_bytes(),
                                 b'original')
                self.assertEqual((root / 'etc/re-port/re_port_config.json').read_bytes(), b'custom')

    def test_config_only(self):
        self.old_config.parent.mkdir(parents=True)
        self.old_config.write_text('{}')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config.read_text(), '{}')
        self.assertFalse(self.registry.exists())

    def test_registry_only_without_lock_or_config(self):
        self.old_registry.parent.mkdir(parents=True)
        self.old_registry.write_bytes(b'{"machines": {}, "excluded": []}')
        before = self.snapshot(self.old_registry)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.snapshot(self.registry), before)
        self.assertTrue(self.lock.is_file())
        self.assertEqual(self.config.read_bytes(), (ROOT / 're_port_config.json').read_bytes())

    def test_marker_before_exchange_can_resume(self):
        self.legacy()
        script = self.script.read_text()
        self.script.write_text(script.replace('move(self.old, self.stage, EXCHANGE)',
                                              'os._exit(98)'))
        self.assertEqual(self.install().returncode, 98)
        self.assertTrue(self.old_registry.exists())
        self.script.write_text(script)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.registry.is_file())

    def test_failed_binary_publish_is_retryable(self):
        self.legacy()
        script = self.script.read_text()
        self.script.write_text(script.replace('os.replace(tmp, path)',
                                              "raise OSError('simulated publish failure')"))
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('simulated publish failure', result.stderr)
        self.assertEqual(self.binary.read_text(), 'original executable')
        snapshot = self.snapshot(self.registry)
        self.script.write_text(script)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(snapshot, self.snapshot(self.registry))
        self.assertEqual(self.binary.read_bytes(), (ROOT / 're_port.py').read_bytes())

    def test_new_target_appears_during_migration(self):
        self.legacy()
        script = self.script.read_text()
        self.script.write_text(script.replace('        state.finish()', '''
        STATE.mkdir()
        (STATE / REGISTRY_NAME).write_text('concurrent data')
        state.finish()'''))
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.registry.read_text(), 'concurrent data')
        staged = self.registry.parent.with_name('.re-port-migration') / self.registry.name
        self.assertEqual(staged.read_bytes(), b'{"machines": {}, "excluded": []}\n')
        self.script.write_text(script)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.registry.read_text(), 'concurrent data')

    def test_unsupported_config_filesystem_leaves_both_trees_in_place(self):
        self.legacy()
        original = self.script.read_text()
        for flag in ('NOREPLACE', 'EXCHANGE'):
            with self.subTest(flag=flag):
                self.script.write_text(original.replace('    if rename(-100,', f'''
    if flags == {flag} and CONFIG.parent in target.parents:
        raise OSError('unsupported rename flag')
    if rename(-100,'''))
                result = self.install()
                self.assertIn('unsupported rename flag', result.stderr)
                self.assertTrue(self.old_registry.is_file())
                self.assertTrue(self.old_config.is_file())
                self.assertFalse(self.config.parent.with_name('.re_port_migration').exists())
                self.assertFalse(self.registry.parent.with_name('.re_port_migration').exists())
                self.assertEqual(self.binary.read_text(), 'original executable')

    def test_missing_renameat2_does_not_disable_either_cli(self):
        self.legacy()
        self.script.write_text(self.script.read_text().replace(
            "getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)", "None"))
        result = self.install()
        self.assertIn('renameat2', result.stderr)
        self.assertTrue(self.old_registry.is_file())
        self.assertFalse(self.registry.parent.with_name('.re_port_migration').exists())

    def test_preflight_location_and_missing_dirname(self):
        other = self.root / 'other'
        other.mkdir()
        (other / 're_port.py').write_text('wrong input')
        def run():
            return subprocess.run(['/bin/bash', str(self.script)], cwd=other,
                                  env={'PATH': str(self.tools)}, capture_output=True, timeout=10)
        self.assertEqual(run().returncode, 0)
        self.assertEqual(self.binary.read_bytes(), (ROOT / 're_port.py').read_bytes())
        self.binary.unlink()
        (self.tools / 'dirname').unlink()
        result = run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'dirname', result.stderr)
        self.assertFalse(self.binary.exists())
        self.assertFalse((other / 'usr').exists())

    def test_preflight_bad_inputs(self):
        for name in ('re_port.py', 're_port_config.json'):
            path = self.root / name
            original = path.read_bytes()
            for data in (None, b'', b'invalid('):
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertFalse((self.root / 'usr').exists())
            path.write_bytes(original)

    def test_installed_removal_and_reinstall(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        def version():
            return subprocess.check_output([self.binary, '--version'], cwd=self.root, text=True)
        self.assertEqual(version(), subprocess.check_output(
            [sys.executable, ROOT / 're_port.py', '--version'], text=True))
        self.registry.write_text('{"machines": {}, "excluded": []}')
        paths = [self.config, self.registry, self.lock]
        for target in (self.config.parent, self.registry.parent):
            for old in ('re.port', 're_port'):
                marker = target.with_name(old)
                self.assertIn('name reserved', marker.read_text())
                paths.append(marker)
        before = [self.snapshot(p) for p in paths]
        self.binary.unlink()
        self.assertEqual(before, [self.snapshot(p) for p in paths])
        self.assertEqual(self.install().returncode, 0)
        self.assertTrue(version().startswith('re.port '))
        self.assertEqual(before, [self.snapshot(p) for p in paths])

    def middle(self, chained=False):
        for path in (self.config, self.registry, self.lock):
            previous = path.parent.with_name('re_port')
            previous.mkdir(parents=True, exist_ok=True)
            (previous / path.name).write_bytes(b'preserve')
            if chained:
                previous.with_name('re.port').write_text(
                    f're.port data moved to {previous} (inode {previous.stat().st_ino})\n')

    def test_middle_upgrade_and_waiter(self):
        self.middle()
        previous = self.lock.parent.with_name('re_port')
        original = self.snapshot(previous / self.lock.name)
        with (previous / self.lock.name).open() as waiting:
            fcntl.flock(waiting, fcntl.LOCK_EX)
            self.assertIn('busy', self.install().stderr)
            fcntl.flock(waiting, fcntl.LOCK_UN)
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(os.path.samestat(os.fstat(waiting.fileno()), self.lock.stat()))
            self.assertEqual(original, self.snapshot(self.lock))
        for path in (self.registry, self.config):
            self.assertEqual(path.read_bytes(), b'preserve')
            for old in ('re.port', 're_port'):
                with self.assertRaises(OSError):
                    path.parent.with_name(old).mkdir(exist_ok=True)

    def test_historical_marker_and_changed_inode(self):
        self.middle(chained=True)
        markers = [self.old_config.parent, self.old_registry.parent]
        before = [self.snapshot(p) for p in markers]
        for _ in range(2):
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(before, [self.snapshot(p) for p in markers])
        self.registry.parent.rename(self.root / 'saved')
        shutil.copytree(self.root / 'saved', self.registry.parent)
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(before, [self.snapshot(p) for p in markers])

    def test_mixed_generations_and_unknown_marker(self):
        self.middle()
        current = self.registry.parent.with_name('re_port')
        current.rename(self.old_registry.parent)
        for path in (self.registry, self.lock):
            (self.old_registry.parent / path.name).rename(
                self.old_registry if path == self.registry else self.old_lock)
        self.assertIn('mixed', self.install().stderr)
        self.assertTrue(self.old_registry.exists())
        self.assertFalse(self.registry.parent.exists())
        self.old_config.parent.write_text('unknown history')
        self.assertIn('unrecognized', self.install().stderr)

    def test_plan_rejects_replaced_lock_and_unknown_tree(self):
        self.middle()
        original = self.script.read_text()
        self.script.write_text(original.replace('        state.stage_old()', '        os._exit(92)'))
        self.assertEqual(self.install().returncode, 92)
        self.script.write_text(original)
        old = self.lock.parent.with_name('re_port') / self.lock.name
        saved = self.root / 'original'
        old.rename(saved)
        old.touch()
        self.assertIn('inputs changed', self.install().stderr)
        old.unlink()
        saved.rename(old)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.lock.read_bytes(), b'preserve')

    def test_resume_chained_and_fresh(self):
        original = self.script.read_text()
        for chained in (True, False):
            for step in (1, 2, 3, 4):
                with self.subTest(chained=chained, step=step):
                    case = InstallTests()
                    case.setUp()
                    try:
                        if chained:
                            case.middle(chained=True)
                        hook = '        state.stage_old()' if step == 1 else (
                            '        config.stage_old()' if step == 2 else
                            '        config.finish()' if step == 3 else '        state.finish()')
                        case.script.write_text(original.replace(hook, hook + '\n        os._exit(96)'))
                        self.assertEqual(case.install().returncode, 96)
                        case.script.write_text(original)
                        result = case.install()
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertFalse(case.registry.parent.with_name('.re-port-install').exists())
                        if chained:
                            self.assertEqual(case.registry.read_bytes(), b'preserve')
                    finally:
                        case.doCleanups()

    def test_lock_hard_link_to_data_refused(self):
        self.legacy()
        self.old_lock.unlink()
        os.link(self.old_registry, self.old_lock)
        self.assertIn('must be distinct', self.install().stderr)
        self.assertFalse(self.registry.parent.exists())
        self.assertTrue(self.old_registry.samefile(self.old_lock))

    def test_reserved_names_on_both_generations(self):
        for old in ('re.port', 're_port'):
            for target in (self.config.parent, self.registry.parent):
                marker = target.with_name(old)
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_bytes(b'unknown')
                self.assertNotEqual(self.install().returncode, 0)
                self.assertEqual(marker.read_bytes(), b'unknown')
                self.assertFalse(self.binary.exists())
                marker.unlink()

    def test_all_pairs_of_state_generations(self):
        for a, b in (('re.port', 're_port'), ('re_port', 're-port'), ('re.port', 're-port')):
            first, second = [self.registry.parent.with_name(n) for n in (a, b)]
            for path in (first, second):
                path.mkdir(parents=True)
            self.assertIn('conflicting directories', self.install().stderr)
            for path in (first, second):
                self.assertFalse(any(path.iterdir()))
                path.rmdir()

    def test_no_space_and_failed_sync_are_retryable(self):
        self.legacy()
        before = self.snapshot(self.old_lock)
        original = self.script.read_text()
        self.script.write_text(original.replace('            out.write(content)',
                                                "            raise OSError('disk full')"))
        self.assertIn('disk full', self.install().stderr)
        self.assertFalse(self.registry.parent.with_name('.re-port-install').exists())
        self.script.write_text(original.replace('    sync(target.parent)',
                                                "    raise OSError('sync failed')"))
        self.assertIn('sync failed', self.install().stderr)
        self.script.write_text(original)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(before, self.snapshot(self.lock))

    def test_preserves_hard_links_and_user_attributes(self):
        self.legacy()
        extra = self.old_registry.parent / '.extra'
        os.link(self.old_registry, extra)
        try:
            os.setxattr(extra, 'user.re_port_test', b'preserved')
        except OSError as exc:
            import errno
            if exc.errno not in (errno.ENOTSUP, errno.EPERM):
                raise
            has_attrs = False
        else:
            has_attrs = True
        self.assertEqual(self.install().returncode, 0)
        self.assertTrue(self.registry.samefile(self.registry.parent / extra.name))
        if has_attrs:
            self.assertEqual(os.getxattr(self.registry, 'user.re_port_test'), b'preserved')

    def test_busy_middle_and_directory_conflict_after_exchange(self):
        self.middle()
        original = self.script.read_text()
        self.script.write_text(original.replace('        state.stage_old()',
                                                '        state.stage_old()\n        os._exit(91)'))
        self.assertEqual(self.install().returncode, 91)
        self.script.write_text(original)
        stage = self.registry.parent.with_name('.re-port-migration')
        with (stage / self.lock.name).open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('busy', self.install().stderr)
        self.registry.parent.mkdir()
        self.assertIn('conflicting directories', self.install().stderr)
        self.assertEqual((stage / self.registry.name).read_bytes(), b'preserve')

    def test_old_staging_and_missing_lock_after_install(self):
        self.middle()
        stage = self.config.parent.with_name('.re_port_migration')
        stage.write_text('old exchange')
        self.assertIn('v0.2.0', self.install().stderr)
        self.assertFalse(self.binary.exists())
        stage.unlink()
        self.assertEqual(self.install().returncode, 0)
        self.lock.rename(self.root / 'saved-lock')
        self.assertNotEqual(self.install().returncode, 0)
        self.assertFalse(self.lock.exists())

    # The ordinary suite and extracted archives work without Git. One CI job
    # supplies full history to exercise the exact published Python sources.
    if os.environ.get('RE_PORT_TEST_HISTORY') == '1':
        def test_published_cli_open_before_upgrade(self):
            import contextlib
            import io
            import runpy
            from unittest.mock import patch

            releases = (
                ('cd9279c197c00eaadfb9c66c74b16588b39a07a2', 're.port.py', 'config.json'),
                ('830bd31b04c90350620d080e89de1727b1084ae5', 're_port.py', 're_port_config.json'),
            )
            for sha, source, template in releases:
                with self.subTest(source=source):
                    case = InstallTests()
                    case.setUp()
                    self.addCleanup(case.doCleanups)
                    script = case.root / 'previous.py'
                    script.write_bytes(subprocess.check_output(
                        ['git', 'show', sha + ':' + source], cwd=ROOT))
                    app = runpy.run_path(str(script))['main'].__globals__
                    for key in ('DEFAULT_CONFIG', 'DEFAULT_REGISTRY'):
                        app[key] = case.root / app[key].relative_to('/')
                    cfg, reg = app['DEFAULT_CONFIG'], app['DEFAULT_REGISTRY']
                    cfg.parent.mkdir(parents=True)
                    cfg.write_bytes(subprocess.check_output(
                        ['git', 'show', sha + ':' + template], cwd=ROOT))
                    app.update(host_identity=lambda: dict(hostname='test', machine_id=None, addresses=[]),
                               ephemeral_ports=set, socket_ports=set, nat_targets=dict)
                    argv = ['re.port', 'allocate', '192.0.2.1', '22']
                    real_flock = fcntl.flock

                    def upgrade(fd, flags):
                        result = case.install()
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertTrue(os.path.samestat(os.fstat(fd), case.lock.stat()))
                        real_flock(fd, flags)

                    with patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()), \
                            contextlib.redirect_stderr(io.StringIO()):
                        app['main']()
                        before = case.snapshot(reg)
                        argv[-1] = '23'
                        with patch.object(fcntl, 'flock', upgrade), self.assertRaises(SystemExit) as exc:
                            app['main']()
                        self.assertNotEqual(exc.exception.code, 0)
                        with self.assertRaises(SystemExit) as exc:
                            app['main']()
                        self.assertNotEqual(exc.exception.code, 0)
                        self.assertEqual(case.snapshot(case.registry), before)
