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
        self.config = self.root / 'etc/re_port/re_port_config.json'
        self.registry = self.root / 'var/lib/re_port/re_port_registry.json'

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
                self.assertEqual((root / 'var/lib/re_port/re_port_registry.json').read_bytes(),
                                 b'original')
                self.assertEqual((root / 'etc/re_port/re_port_config.json').read_bytes(), b'custom')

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
        self.script.write_text(script.replace('    state.finish()', '''
    STATE.mkdir()
    (STATE / REGISTRY_NAME).write_text('concurrent data')
    state.finish()'''))
        self.assertNotEqual(self.install().returncode, 0)
        self.assertEqual(self.registry.read_text(), 'concurrent data')
        staged = self.registry.parent.with_name('.re_port_migration') / self.registry.name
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
