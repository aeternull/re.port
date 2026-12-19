"""Independent checks for the source archive and its publication boundary."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from tools import build_release as builder


ROOT = Path(__file__).resolve().parents[1]
EXPECTED = """CHANGELOG.md DEPLOYMENT.md LICENSE README.md RELEASE_NOTES.md
docs/USER_GUIDE.md install.sh re_port.py re_port_config.json
tests/test_build_release.py tests/test_concurrency.py tests/test_install.py
tests/test_re_port.py tools/build_release.py""".split()


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.out = self.work / "first"

    def run_builder(self, root, output, mask):
        previous = os.umask(mask)
        try:
            subprocess.run([sys.executable, "-IB", str(root / "tools/build_release.py"),
                            output.name], cwd=self.work, env={"PATH": ""}, check=True)
        finally:
            os.umask(previous)

    def test_roundtrip(self):
        self.out.mkdir()
        self.run_builder(ROOT, self.out, 0o777)
        version = subprocess.check_output(
            [sys.executable, "-B", str(ROOT / "re_port.py"), "--version"], text=True
        ).strip().split()[1]
        prefix = "re_port-" + version
        archive = self.out / (prefix + ".tar.gz")
        self.assertEqual(set(self.out.iterdir()), {archive, self.out / "SHA256SUMS"})
        raw = archive.read_bytes()
        self.assertEqual(raw[3], 0)  # No optional gzip fields.
        self.assertEqual(int.from_bytes(raw[4:8], "little"), 946684800)
        checksum = hashlib.sha256(raw).hexdigest()
        self.assertEqual((self.out / "SHA256SUMS").read_bytes(),
                         f"{checksum}  {archive.name}\n".encode("ascii"))

        tree = self.work / prefix
        with tarfile.open(archive, "r:gz") as source:
            directories = [prefix, prefix + "/docs", prefix + "/tests", prefix + "/tools"]
            expected = sorted(directories + [prefix + "/" + n for n in EXPECTED])
            self.assertEqual(source.getnames(), expected)
            for member in source.getmembers():
                self.assertFalse(member.pax_headers)
                self.assertEqual((member.uid, member.gid, member.uname, member.gname),
                                 (0, 0, "", ""))
                self.assertEqual(member.mtime, 946684800)
                if member.name in directories:
                    self.assertEqual((member.type, member.mode, member.size),
                                     (tarfile.DIRTYPE, 0o755, 0))
                    (self.work / member.name).mkdir()
                    continue
                self.assertEqual(member.type, tarfile.REGTYPE)
                name = member.name[len(prefix) + 1:]
                mode = 0o755 if name in ("install.sh", "re_port.py") else 0o644
                self.assertEqual(member.mode, mode)
                data = source.extractfile(member).read()
                self.assertEqual(data, (ROOT / name).read_bytes())
                # Use only independently listed paths, never tar-supplied paths.
                target = tree / name
                target.write_bytes(data)
                target.chmod(mode)
                os.utime(target, (100, 100))

        second = self.work / "second"
        self.run_builder(tree, second, 0o022)
        for path in self.out.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            self.assertEqual(path.read_bytes(), (second / path.name).read_bytes())
        self.assertEqual(subprocess.check_output([str(tree / "re_port.py"), "--version"],
                                                 cwd=tree, text=True).strip(), "re.port " + version)
        subprocess.run([sys.executable, "-B", "-m", "unittest",
                        "test_install.InstallTests.test_reinstall_preserves_registry_config_and_lock",
                        "test_install.InstallTests.test_clean_install_without_legacy_paths"],
                       cwd=tree / "tests", check=True)

    def test_invalid_inputs_before_staging(self):
        root = self.work / "source"
        for name in EXPECTED:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, root / name)
        leaf = root / EXPECTED[-1]
        leaf.unlink()
        with mock.patch.object(builder, "ROOT", root), mock.patch.object(builder, "write_archive") as write:
            with self.assertRaises(FileNotFoundError):
                builder.build(self.out)
            leaf.symlink_to(ROOT / EXPECTED[-1])
            with self.assertRaises(ValueError):
                builder.build(self.out)
            leaf.unlink()
            os.mkfifo(leaf)
            with self.assertRaises(ValueError):
                builder.build(self.out)
            leaf.unlink()
            leaf.parent.rmdir()
            leaf.parent.symlink_to(ROOT / "tools")
            with self.assertRaises(OSError):
                builder.build(self.out)
            write.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_unsafe_names_and_versions(self):
        for name in ("../LICENSE", "/LICENSE", "docs/../LICENSE", "docs//LICENSE"):
            with self.assertRaises(ValueError):
                builder.read_source(ROOT, name)
        for source in ("", "VERSION = '../bad'", "VERSION = '1.2.3'\nVERSION = '1.2.4'",
                       "VERSION = str(1)"):
            with self.assertRaises(ValueError):
                builder.version(source)

    def test_output_conflicts(self):
        link = self.work / "link"
        link.symlink_to(self.work)
        for path in (link, link / "first", self.work / ".." / "first"):
            with self.assertRaises(ValueError):
                builder.build(path)
        builder.build(self.out)
        before = {p: p.read_bytes() for p in self.out.iterdir()}
        with self.assertRaises(ValueError):
            builder.build(self.out)
        self.assertEqual(before, {p: p.read_bytes() for p in self.out.iterdir()})

    def test_failed_checksum_leaves_empty_destination(self):
        self.out.mkdir()
        with mock.patch.object(builder.hashlib, "sha256", side_effect=OSError("failure")):
            with self.assertRaises(OSError):
                builder.build(self.out)
        self.assertEqual(list(self.work.iterdir()), [self.out])
        self.assertFalse(any(self.out.iterdir()))

    def test_concurrent_publication(self):
        def competing_writer(stage, output):
            output.mkdir()
            (output / "SHA256SUMS").write_bytes(b"winner")
            os.rename(stage, output)

        with mock.patch.object(Path, "rename", competing_writer):
            with self.assertRaises(OSError):
                builder.build(self.out)
        self.assertEqual(list(self.work.iterdir()), [self.out])
        self.assertEqual(list(self.out.iterdir()), [self.out / "SHA256SUMS"])
        self.assertEqual((self.out / "SHA256SUMS").read_bytes(), b"winner")
