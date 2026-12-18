"""Build the standalone re.port source release on Linux."""

import argparse
import ast
import gzip
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import tarfile
import tempfile


ROOT = Path(__file__).absolute().parents[1]
EPOCH = 946684800
FILES = (
    "CHANGELOG.md", "DEPLOYMENT.md", "LICENSE", "README.md", "RELEASE_NOTES.md",
    "docs/USER_GUIDE.md", "install.sh", "re_port.py", "re_port_config.json",
    "tests/test_build_release.py", "tests/test_concurrency.py",
    "tests/test_install.py", "tests/test_re_port.py", "tools/build_release.py",
)


def read_source(root, name):
    """Open each component relative to a pinned directory without following links."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*", name):
        raise ValueError(f"unsafe input name: {name}")
    *parents, leaf = name.split("/")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parents:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        if not stat.S_ISREG(os.stat(leaf, dir_fd=directory, follow_symlinks=False).st_mode):
            raise ValueError(f"expected regular file: {name}")
        with os.fdopen(os.open(leaf, flags | os.O_NONBLOCK, dir_fd=directory), "rb") as src:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise ValueError(f"expected regular file: {name}")
            return src.read()
    finally:
        os.close(directory)


def version(source):
    values = [node.value for node in ast.parse(source).body
              if isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "VERSION"]
    if len(values) == 1:
        value = ast.literal_eval(values[0])
        if isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
            return value
    raise ValueError("expected one literal VERSION in X.Y.Z format")


def write_archive(path, prefix, sources):
    with path.open("xb") as raw, gzip.GzipFile(
        filename="", mode="wb", fileobj=raw, compresslevel=9, mtime=EPOCH
    ) as compressed, tarfile.open(
        fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT
    ) as archive:
        entries = {f"{prefix}/{name}": data for name, data in sources.items()}
        for name in sources:
            for parent in Path(name).parents:
                entries[str(Path(prefix) / parent) + "/"] = None
        for name, data in sorted(entries.items()):
            member = tarfile.TarInfo(name)
            member.mtime = EPOCH
            if data is None:
                member.type = tarfile.DIRTYPE
                member.mode = 0o755
                archive.addfile(member)
            else:
                member.size = len(data)
                member.mode = 0o755 if name in (prefix + "/install.sh", prefix + "/re_port.py") else 0o644
                archive.addfile(member, io.BytesIO(data))


def build(output):
    output = output.absolute()
    if ".." in output.parts or any(p.is_symlink() for p in (output, *output.parents)):
        raise ValueError(f"unsafe output path: {output}")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f"expected a new or empty directory: {output}")

    # Snapshot all bytes before creating any output. Never reopen a validated input.
    sources = {name: read_source(ROOT, name) for name in FILES}
    prefix = "re_port-" + version(sources["re_port.py"])
    # A sibling directory keeps publication on one filesystem. Linux rename
    # cannot replace a nonempty directory, even if another builder wins the race.
    with tempfile.TemporaryDirectory(dir=str(output.parent), prefix=".re_port-") as tmp:
        stage = Path(tmp)
        stage.chmod(0o700)
        archive = stage / (prefix + ".tar.gz")
        write_archive(archive, prefix, sources)
        archive.chmod(0o644)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sums = stage / "SHA256SUMS"
        with sums.open("xb") as stream:
            stream.write(f"{digest}  {archive.name}\n".encode("ascii"))
        sums.chmod(0o644)
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new or empty directory in an existing parent")
    try:
        build(parser.parse_args().output)
    except (OSError, ValueError, SyntaxError, tarfile.TarError) as error:
        parser.error(str(error))
