#!/bin/bash

set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ $EUID -ne 0 ]]; then
    echo "Run this script as root." >&2
    exit 1
fi

missing=()
for tool in python3 ip ss nft; do
    if ! command -v "$tool" >/dev/null; then
        missing+=("$tool")
    fi
done
if (( ${#missing[@]} )); then
    echo "Missing commands in PATH: ${missing[*]}" >&2
    echo "Check Python 3, iproute2 and nftables." >&2
    exit 1
fi

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
    echo "Python 3.8 or newer is required." >&2
    exit 1
fi

# Keep migration and executable replacement under the same locks.
python3 -I -B - <<'PY'
import ctypes
import fcntl
import os
from pathlib import Path
import stat
import tempfile

ROOT = Path('/')
BIN = ROOT / 'usr/local/bin'
CONFIG = ROOT / 'etc/re_port'
STATE = ROOT / 'var/lib/re_port'
CONFIG_NAME = 're_port_config.json'
REGISTRY_NAME = 're_port_registry.json'
NOREPLACE, EXCHANGE = 1, 2  # Linux renameat2 flags


def require(condition, message):
    if not condition:
        raise SystemExit(f'Installation stopped: {message}')


def kind(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(mode):
        return 'directory'
    if stat.S_ISREG(mode):
        return 'file'
    raise SystemExit(f'Installation stopped: unexpected link or special file at {path}')


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def rename_atomic(source, target, flags):
    # A check followed by os.rename could overwrite a concurrently created file.
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    require(rename is not None, 'migration requires Linux renameat2 support')
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), f'{source} -> {target}')


def move(source, target, flags=NOREPLACE):
    rename_atomic(source, target, flags)
    sync(target.parent)


def check_migration_support(layout):
    if layout.current != layout.old:
        return
    require(not layout.old.is_mount(), f'cannot migrate a mount point: {layout.old}')
    # Probe both parents before retiring either legacy directory. Actual
    # directories can still have mount or filesystem-specific restrictions.
    with tempfile.TemporaryDirectory(dir=layout.target.parent) as tmp:
        folder = Path(tmp) / 'directory'
        marker = Path(tmp) / 'marker'
        folder.mkdir()
        marker.touch()
        rename_atomic(folder, marker, EXCHANGE)
        rename_atomic(marker, Path(tmp) / 'target', NOREPLACE)
        sync(Path(tmp))


def publish(path, content, mode, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            if replace:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
            sync(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


class Layout:
    def __init__(self, target, names, mode):
        self.target, self.names, self.mode = target, names, mode
        self.old = target.with_name('re.port')
        self.stage = target.with_name('.re_port_migration')
        old, stage, new = map(kind, (self.old, self.stage, target))
        dirs = [p for p, k in ((self.old, old), (self.stage, stage), (target, new))
                if k == 'directory']
        require(len(dirs) <= 1, f'conflicting directories {dirs}. No automatic merge')
        require(new != 'file', f'expected a directory at {target}')
        self.current = dirs[0] if dirs else None
        # The marker identifies the exact directory swapped into staging.
        if old == 'file':
            require(self.current in (self.stage, target) and stage != 'file'
                    and self.old.read_bytes() == self.marker(),
                    f'unrecognized migration state at {self.old}')
        elif stage == 'file':
            require(self.current == self.old and self.stage.read_bytes() == self.marker(),
                    f'unrecognized migration state at {self.stage}')
        require(stage != 'directory' or old == 'file', f'unverified staging directory {self.stage}')
        if self.current:
            for src, dst in names.items():
                previous, final = self.current / src, self.current / dst
                a, b = kind(previous), kind(final)
                require('directory' not in (a, b), f'expected regular files at {previous}, {final}')
                require(not (a and b), f'conflicting files {previous} and {final}')
                require(not (self.current == self.old and b), f'unexpected file {final}')
                require(not (self.current == target and a), f'unexpected file {previous}')
            if target == STATE:
                backups = self.current / 'backups'
                require(kind(backups) != 'file', f'expected a directory at {backups}')

    def marker(self):
        st = self.current.stat()
        return f're.port data moved to {self.target} (inode {st.st_ino})\n'.encode()

    def stage_old(self):
        if self.current == self.old:
            if kind(self.stage) is None:
                publish(self.stage, self.marker(), 0o600)
            # Even an old CLI already waiting on flock must never recreate its registry.
            move(self.old, self.stage, EXCHANGE)
            self.current = self.stage

    def finish(self):
        if self.current == self.stage:
            for src, dst in self.names.items():
                if kind(self.stage / src):
                    move(self.stage / src, self.stage / dst)
            move(self.stage, self.target)
        elif self.current is None:
            self.target.mkdir(mode=self.mode, parents=True)
            sync(self.target.parent)


def install():
    script = Path('re_port.py').read_bytes()
    defaults = Path(CONFIG_NAME).read_bytes()
    require(script and defaults, 'empty installer input')
    os.umask(0o022)
    BIN.mkdir(parents=True, exist_ok=True)
    # A directory lock serializes installers without creating a second CLI lock.
    directory_fd = os.open(BIN, os.O_DIRECTORY | os.O_RDONLY)
    fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    require(kind(BIN / 're.port') != 'directory', 'expected a regular CLI executable')
    config = Layout(CONFIG, {'config.json': CONFIG_NAME}, 0o755)
    state = Layout(STATE, {'registry.json': REGISTRY_NAME,
                           'registry.json.lock': REGISTRY_NAME + '.lock'}, 0o700)
    # A config-only legacy installation may never have written a registry.
    if not state.current and config.current == config.old:
        state.old.mkdir(mode=0o700, parents=True, exist_ok=True)
        state.current = state.old
    if state.current:
        lock = state.current / (REGISTRY_NAME + '.lock')
        if state.current == state.old or (state.current == state.stage and not lock.exists()):
            lock = state.current / 'registry.json.lock'
        lock_fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    check_migration_support(state)
    check_migration_support(config)
    state.stage_old()
    config.stage_old()
    config.finish()
    if kind(CONFIG / CONFIG_NAME) is None:
        publish(CONFIG / CONFIG_NAME, defaults, 0o644)
    state.finish()
    publish(BIN / 're.port', script, 0o755, replace=True)


try:
    install()
except BlockingIOError:
    raise SystemExit('Installation stopped: re.port is busy. Retry when idle.')
except OSError as exc:
    raise SystemExit(f'Installation stopped: {exc}. Resolve the error and rerun install.sh.')
PY

echo "Installation completed."
