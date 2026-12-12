"""Exercise the Bash installer in a temporary directory without root."""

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
        for name in ('dirname', 'install'):
            (self.tools / name).symlink_to(shutil.which(name))
        (self.tools / 'python3').symlink_to(sys.executable)
        for name in ('ip', 'ss', 'nft'):
            (self.tools / name).symlink_to('/bin/false')
        for name in ('re.port.py', 'config.json'):
            shutil.copyfile(ROOT / name, self.root / name)
        # Run only a relocated copy. Keep the real installer's root check intact.
        script = (ROOT / 'install.sh').read_text().replace('$EUID', '0')
        for prefix in ('/usr/local/bin', '/etc/re.port', '/var/lib/re.port'):
            script = script.replace(prefix, '.' + prefix)
        self.script = self.root / 'install.sh'
        self.script.write_text(script)
        self.binary = self.root / 'usr/local/bin/re.port'
        self.config = self.root / 'etc/re.port/config.json'
        self.registry = self.root / 'var/lib/re.port/registry.json'

    def install(self):
        return subprocess.run(['/bin/bash', str(self.script)], cwd=self.root,
                              env={'PATH': str(self.tools)}, capture_output=True, text=True)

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
        self.assertEqual(self.config.read_bytes(), (ROOT / 'config.json').read_bytes())
        self.assertFalse(self.registry.exists())
        self.assertEqual(self.registry.parent.stat().st_mode & 0o777, 0o700)
        self.config.write_text('{"block_size": 64}')
        self.config.chmod(0o600)
        self.registry.write_text('existing data')
        self.binary.write_text('previous release')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.binary.read_bytes(), (ROOT / 're.port.py').read_bytes())
        self.assertEqual(self.config.read_text(), '{"block_size": 64}')
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.registry.read_text(), 'existing data')
