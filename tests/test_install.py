"""Clean re.port installer tests. Copy into repository tests/ and run only this file."""
import fcntl
import json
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
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        tools = self.root / 'tools'
        tools.mkdir()
        for name, target in [('dirname', shutil.which('dirname')),
                             ('python3', sys.executable), ('ip', '/bin/false'),
                             ('ss', '/bin/false'), ('nft', '/bin/false')]:
            (tools / name).symlink_to(target)
        for name in ('re_port.py', 're_port_config.json'):
            shutil.copyfile(ROOT / name, self.root / name)
        source = (ROOT / 'install.sh').read_text()
        assert source.count("ROOT = Path('/')") == 1, 'clean installer root relocation point not found'
        source = source.replace('$EUID', '0').replace("ROOT = Path('/')", 'ROOT = Path.cwd()')
        self.script = self.root / 'install.sh'
        self.script.write_text(source)
        self.env = {'PATH': str(tools)}
        self.registry = self.root / 'var/lib/re-port/re_port_registry.json'
        self.lock = self.root / 'var/lib/re-port/re_port_registry.json.lock'
        self.config = self.root / 'etc/re-port/re_port_config.json'
        self.cli = self.root / 'usr/local/bin/re.port'

    def run_install(self, success=True):
        r = subprocess.run(['/bin/bash', str(self.script)], cwd=self.root, env=self.env,
                           text=True, capture_output=True, timeout=15)
        if success:
            self.assertEqual(r.returncode, 0, r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0, r.stderr)
        return r

    def test_clean_install_without_legacy_paths(self):
        self.run_install()
        self.assertTrue(self.cli.is_file())
        self.assertTrue(self.config.is_file())
        self.assertTrue(self.lock.is_file())
        self.assertFalse(self.registry.exists())
        for parent in (self.root / 'etc', self.root / 'var/lib'):
            for old in ('re.port', 're_port'):
                self.assertFalse((parent / old).exists())

    def test_reinstall_preserves_registry_config_and_lock(self):
        self.run_install()
        data = {'schema_version': 1, 'machines': {}, 'excluded': []}
        self.registry.write_text(json.dumps(data))
        self.config.write_text('{"block_size": 32}')
        before = (self.registry.stat().st_ino, self.lock.stat().st_ino,
                  self.config.stat().st_ino)
        self.run_install()
        self.assertEqual(json.loads(self.registry.read_text()), data)
        self.assertEqual(json.loads(self.config.read_text()), {'block_size': 32})
        self.assertEqual(before, (self.registry.stat().st_ino, self.lock.stat().st_ino,
                                  self.config.stat().st_ino))

    def test_missing_lock_never_recreated_for_existing_registry(self):
        self.run_install()
        self.registry.write_text('{"machines": {}, "excluded": []}')
        self.lock.unlink()
        self.run_install(success=False)
        self.assertFalse(self.lock.exists())

    def test_invalid_registry_rejected(self):
        self.run_install()
        self.registry.write_text('broken')
        self.run_install(success=False)
        self.assertEqual(self.registry.read_text(), 'broken')

    def test_symlink_registry_rejected(self):
        self.run_install()
        outside = self.root / 'external.json'
        outside.write_text('{}')
        self.registry.symlink_to(outside)
        self.run_install(success=False)
        self.assertEqual(outside.read_text(), '{}')

    def test_busy_lock_refused(self):
        self.run_install()
        with self.lock.open('rb') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_install(success=False)

    def test_old_tree_left_untouched(self):
        for parent in (self.root / 'etc', self.root / 'var/lib'):
            old = parent / 're_port'
            old.mkdir(parents=True)
            (old / 'sentinel').write_text('legacy')
        self.run_install()
        self.assertFalse(self.registry.exists())
        for parent in (self.root / 'etc', self.root / 'var/lib'):
            self.assertEqual((parent / 're_port/sentinel').read_text(), 'legacy')


    def test_existing_config_is_not_overwritten(self):
        self.run_install()
        original = b'{"block_size": 32}\n'
        self.config.write_bytes(original)
        self.config.chmod(0o600)
        self.run_install()
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_invalid_config_blocks_reinstall(self):
        self.run_install()
        self.config.write_text('{broken')
        before = self.cli.read_bytes()
        self.run_install(success=False)
        self.assertEqual(self.config.read_text(), '{broken')
        self.assertEqual(self.cli.read_bytes(), before)

    def test_lock_symlink_refused(self):
        self.run_install()
        self.lock.unlink()
        self.lock.symlink_to(self.config)
        self.run_install(success=False)
        self.assertTrue(self.lock.is_symlink())

    def test_busy_bin_directory_refused(self):
        self.run_install()
        fd = os.open(self.cli.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_install(success=False)
        finally:
            os.close(fd)

    def test_invalid_registry_preserves_binary(self):
        self.run_install()
        old_binary = self.cli.read_bytes()
        self.registry.write_text('broken')
        self.run_install(success=False)
        self.assertEqual(self.cli.read_bytes(), old_binary)

    def test_clean_installer_does_not_import_legacy_data(self):
        for parent in (self.root / 'etc', self.root / 'var/lib'):
            old = parent / 're_port'
            old.mkdir(parents=True)
            (old / 'sentinel').write_text('legacy')
        self.run_install()
        self.assertFalse(self.registry.exists())
        for parent in (self.root / 'etc', self.root / 'var/lib'):
            self.assertEqual((parent / 're_port/sentinel').read_text(), 'legacy')

    def test_registry_revalidated_after_lock_acquired(self):
        self.run_install()
        self.registry.write_text(json.dumps({
            'schema_version': 1, 'machines': {}, 'excluded': []
        }))
        original = self.cli.read_bytes()
        source = self.script.read_text()
        anchor = '            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)'
        self.assertEqual(source.count(anchor), 1)
        # Deterministic hook: a concurrent writer changes the registry
        # between the installer's initial path checks and its flock.
        source = source.replace(anchor,
            "            REGISTRY_FILE.write_text('broken')\n" + anchor)
        self.script.write_text(source)
        self.run_install(success=False)
        self.assertEqual(self.registry.read_text(), 'broken')
        self.assertEqual(self.cli.read_bytes(), original)

    def test_failed_binary_publish_is_retryable(self):
        self.run_install()
        original_binary = self.cli.read_bytes()
        original_lock_inode = self.lock.stat().st_ino
        original_registry = json.dumps({'schema_version': 1, 'machines': {}, 'excluded': []})
        self.registry.write_text(original_registry)
        original_script = self.script.read_text()
        anchor = '                os.replace(tmp, path)'
        self.assertEqual(original_script.count(anchor), 1)
        self.script.write_text(original_script.replace(
            anchor,
            "                if path == BIN / 're.port':\n"
            "                    raise OSError('injected executable publish failure')\n" + anchor))
        result = self.run_install(success=False)
        self.assertIn('injected executable publish failure', result.stderr)
        self.assertNotIn('Installation completed.', result.stdout)
        self.assertEqual(self.cli.read_bytes(), original_binary)
        self.assertEqual(self.registry.read_text(), original_registry)
        self.assertEqual(self.lock.stat().st_ino, original_lock_inode)
        self.script.write_text(original_script)
        self.run_install()
        self.assertEqual(self.registry.read_text(), original_registry)
        self.assertEqual(self.lock.stat().st_ino, original_lock_inode)

    def test_two_simultaneous_installers_are_serialized(self):
        import time
        original_script = self.script.read_text()
        anchor = '        fcntl.flock(bin_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)'
        self.assertEqual(original_script.count(anchor), 1)
        self.script.write_text(original_script.replace(
            anchor,
            anchor + "\n        Path('bin-lock-acquired').touch()\n"
            "        import time\n        time.sleep(0.5)"))
        first = subprocess.Popen(['/bin/bash', str(self.script)], cwd=self.root,
                                 env=self.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        try:
            marker = self.root / 'bin-lock-acquired'
            deadline = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < deadline:
                self.assertIsNone(first.poll(), 'first installer quit before acquiring lock')
                time.sleep(0.01)
            self.assertTrue(marker.exists(), 'first installer never acquired the lock')
            second = self.run_install(success=False)
            self.assertIn('busy', second.stderr.lower())
            out, err = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0, err)
            self.assertIn('Installation completed.', out)
            self.assertTrue(self.cli.is_file())
            self.assertTrue(self.lock.is_file())
        finally:
            if first.poll() is None:
                first.kill()
                first.communicate()
            self.script.write_text(original_script)

    def test_binary_directory_sync_failure_is_reported(self):
        self.run_install()
        original_script = self.script.read_text()
        anchor = '            sync(path.parent)'
        self.assertEqual(original_script.count(anchor), 1)
        self.script.write_text(original_script.replace(
            anchor,
            "            if path.parent == BIN:\n"
            "                raise OSError('injected publish sync failure')\n" + anchor))
        result = self.run_install(success=False)
        self.assertIn('injected publish sync failure', result.stderr)
        self.assertNotIn('Installation completed.', result.stdout)
        self.assertTrue(self.cli.is_file())
        self.assertTrue(self.lock.is_file())
        self.script.write_text(original_script)
        self.run_install()

if __name__ == '__main__':
    unittest.main()
