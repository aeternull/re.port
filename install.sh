#!/bin/bash

set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run this script as root." >&2
    exit 1
fi

missing=()
for tool in dirname python3 ip ss nft; do
    if ! command -v "$tool" >/dev/null; then
        missing+=("$tool")
    fi
done
if (( ${#missing[@]} )); then
    echo "Missing commands in PATH: ${missing[*]}" >&2
    echo "Check coreutils, Python 3, iproute2 and nftables." >&2
    exit 1
fi

if [[ -L ${BASH_SOURCE[0]} ]]; then
    echo "Run install.sh directly from the trusted source tree, not via a symbolic link." >&2
    exit 1
fi
source_dir=$(dirname -- "${BASH_SOURCE[0]}")
[[ -n $source_dir ]] || exit 1
CDPATH= cd -P -- "$source_dir"

if ! python3 -I -B -c 'import sys; sys.exit(sys.platform != "linux" or sys.version_info < (3, 8))'; then
    echo "Python 3.8 or newer is required on Linux." >&2
    exit 1
fi

# Keep migration and executable replacement under the same locks.
python3 -I -B - <<'PY'
import ctypes
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import tempfile

ROOT = Path('/')
BIN = ROOT / 'usr/local/bin'
CONFIG = ROOT / 'etc/re-port'
STATE = ROOT / 'var/lib/re-port'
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
    if layout.current == layout.target:
        return
    require(not layout.current or not layout.current.is_mount(),
            f'cannot migrate a mount point: {layout.current}')
    # Probe both parents before retiring either legacy directory. Actual
    # directories can still have mount or filesystem-specific restrictions.
    with tempfile.TemporaryDirectory(dir=layout.target.parent) as tmp:
        folder = Path(tmp) / 'directory'
        marker = Path(tmp) / 'marker'
        folder.mkdir()
        if layout.origin != 'fresh':
            marker.touch()
            rename_atomic(folder, marker, EXCHANGE)
            folder = marker
        rename_atomic(folder, Path(tmp) / 'target', NOREPLACE)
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


PLAN = STATE.with_name('.re-port-install')
OLD = ('re.port', 're_port')


def identity(path):
    st = path.lstat()
    return [st.st_dev, st.st_ino]


class Layout:
    """Track one directory across exchange, in-place renames and publication."""

    def __init__(self, target, names, mode, record=None):
        self.target, self.names, self.mode = target, names, mode
        self.stage = target.with_name('.re-port-migration')
        previous = target.with_name('.re_port_migration')
        require(kind(previous) is None, f'finish the v0.2.0 migration first: {previous}')
        paths = [target.with_name(n) for n in OLD] + [target, self.stage]
        if record:
            source = record['source']
            require(source in OLD or re.fullmatch(r'\.re-port-new\.[a-z0-9_]+', source),
                    'invalid migration source')
            if source not in OLD:
                paths.append(target.with_name(source))
        dirs = [p for p in paths if kind(p) == 'directory']
        require(len(dirs) <= 1, f'conflicting directories {dirs}. No automatic merge')
        require(kind(target) != 'file', f'expected directory at {target}')
        self.current = dirs[0] if dirs else None
        self.old = None
        self.origin = 'fresh'
        if record:
            self.origin = record['origin']
            self.old = target.with_name(source)
            require(self.current in (self.old, self.stage, target)
                    and identity(self.current) == record['directory'],
                    f'unverified migration tree for {target}')
            require((self.origin == 'fresh' and source not in OLD and self.current != self.stage)
                    or (source in OLD and self.origin == source)
                    or (source == 're_port' and self.origin == 'chain'), 'invalid migration record')
        else:
            require(kind(self.stage) is None, f'unverified staging entry {self.stage}')
            if self.current == target:
                self.origin = app['installed_origin'](target)
            elif self.current:
                self.old = self.current
                self.origin = self.old.name
                if self.origin == 're_port' and kind(paths[0]) == 'file':
                    self.origin = 'chain'
        for path in paths[:2]:
            if kind(path) == 'file':
                require(self.current and (record or self.current == target or
                        (self.origin == 'chain' and path == paths[0]))
                        and path.read_bytes() == self.marker(path.name),
                        f'unrecognized migration state at {path}')
            elif (self.origin == 'chain' and path == paths[0]) or (
                    self.current != self.old and path == self.old) or self.current == target:
                require(False, f'missing retirement marker at {path}')
        if kind(self.stage) == 'file':
            require(self.current == self.old and self.origin != 'fresh'
                    and self.stage.read_bytes() == self.marker(self.old.name),
                    f'invalid exchange marker {self.stage}')
        if self.current:
            for src, dst in names.items():
                a, b = kind(self.current / src), kind(self.current / dst)
                require('directory' not in (a, b) and not (a and b),
                        f'conflicting or invalid files {src}, {dst}')
                if self.origin == 're.port' and self.current != target:
                    require(not (self.current == self.old and b), f'unexpected file {dst}')
                else:
                    require(not a, f'unexpected file {src}')
            if target == STATE:
                require(kind(self.current / 'backups') != 'file', 'invalid backups directory')

    def marker(self, name):
        return app['retirement_marker'](self.target, name, self.origin, self.current.stat().st_ino)

    def prepare(self):
        if not self.current:
            self.old = self.current = Path(tempfile.mkdtemp(prefix='.re-port-new.',
                                                           dir=self.target.parent))
            self.current.chmod(self.mode)
            sync(self.target.parent)

    def file(self, name):
        for src, dst in self.names.items():
            if dst == name and kind(self.current / src):
                return self.current / src
        if self.origin == 're.port' and self.current == self.old:
            return self.current / next(src for src, dst in self.names.items() if dst == name)
        return self.current / name

    def record(self):
        files = {}
        for name in self.names.values():
            path = self.file(name)
            files[name] = identity(path) if kind(path) else None
        return dict(source=self.old.name, directory=identity(self.current),
                    origin=self.origin, files=files)

    def stage_old(self):
        # Reserve absent names before retiring the active generation.
        for name in OLD:
            path = self.target.with_name(name)
            if path == self.old:
                continue
            if kind(path) is None:
                publish(path, self.marker(name), 0o600)
            require(kind(path) == 'file' and path.read_bytes() == self.marker(name),
                    f'conflict at {path}')
        if self.current == self.old and self.origin != 'fresh':
            if kind(self.stage) is None:
                publish(self.stage, self.marker(self.old.name), 0o600)
            move(self.old, self.stage, EXCHANGE)
            self.current = self.stage

    def finish(self):
        if self.current == self.target:
            return
        if self.current == self.stage and self.origin == 're.port':
            for src, dst in self.names.items():
                if kind(self.stage / src):
                    move(self.stage / src, self.stage / dst)
        move(self.current, self.target)
        self.current = self.target


def layouts(plan):
    config = Layout(CONFIG, {'config.json': CONFIG_NAME}, 0o755, plan.get('config'))
    state = Layout(STATE, {'registry.json': REGISTRY_NAME,
                           'registry.json.lock': REGISTRY_NAME + '.lock'}, 0o700, plan.get('state'))
    if not plan:
        require((config.current == CONFIG) == (state.current == STATE),
                'incomplete installation or mixed generations')
    origins = {x.origin for x in (config, state)} - {'fresh'}
    require('re.port' not in origins or len(origins) == 1, 'mixed legacy generations')
    managed = [layout.file(name) for layout in (config, state) if layout.current
               for name in layout.names.values()]
    existing = [tuple(identity(path)) for path in managed if kind(path)]
    require(len(existing) == len(set(existing)), 'configuration, registry and lock must be distinct')
    return config, state


def install():
    global app
    for name in ('re_port.py', CONFIG_NAME):
        require(kind(Path(name)) == 'file', f'missing installer input {name}')
    script = Path('re_port.py').read_bytes()
    defaults = Path(CONFIG_NAME).read_bytes()
    require(script and defaults, 'empty installer input')
    # Load the trusted release source without invoking main. Reuse its exact
    # marker grammar and configuration validation before touching host paths.
    app = {'__name__': 're_port'}
    exec(compile(script, 're_port.py', 'exec'), app)
    app['validate_config'](app['read_json'](Path(CONFIG_NAME)))
    require(callable(app.get('main')) and callable(app.get('installed_origin')),
            'invalid CLI source')
    os.umask(0o022)
    BIN.mkdir(parents=True, exist_ok=True)
    directory_fd = os.open(BIN, os.O_DIRECTORY | os.O_RDONLY)
    fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    require(kind(BIN / 're.port') != 'directory', 'expected a regular CLI executable')
    for parent in (CONFIG.parent, STATE.parent):
        parent.mkdir(parents=True, exist_ok=True)
    plan = {}
    if kind(PLAN):
        require(kind(PLAN) == 'file', f'invalid installation record {PLAN}')
        plan = app['read_json'](PLAN)
        require(isinstance(plan, dict) and set(plan) == {'config', 'state'}
                and all(isinstance(x, dict) and x for x in plan.values()),
                f'invalid installation record {PLAN}')
    config, state = layouts(plan)
    migrating = bool(plan) or state.current != STATE
    for layout in (state, config):
        check_migration_support(layout)
    state.prepare()

    lock = state.file(REGISTRY_NAME + '.lock')
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if not plan and migrating:
        flags |= os.O_CREAT
    lock_fd = os.open(lock, flags, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    require(os.path.samestat(os.fstat(lock_fd), lock.lstat()), 'registry lock changed')
    sync(state.current)
    config.prepare()
    if migrating:
        # Seed absent configuration before recording its inode. Never overwrite.
        cfg = config.file(CONFIG_NAME)
        if not plan and not kind(cfg):
            publish(cfg, defaults, 0o644)
        actual = dict(config=config.record(), state=state.record())
        if plan:
            require(plan == actual and plan['config']['files'][CONFIG_NAME],
                    'migration inputs changed. Check the original snapshot')
        else:
            plan = actual
            publish(PLAN, json.dumps(plan, sort_keys=True).encode(), 0o600)
        config, state = layouts(plan)
        require(plan == dict(config=config.record(), state=state.record()),
                'migration inputs changed before exchange')
        state.stage_old()
        config.stage_old()
        config.finish()
        state.finish()
        require(plan == dict(config=config.record(), state=state.record()),
                'migration verification failed')
    for layout in (state, config):
        require(app['installed_origin'](layout.target) == layout.origin, 'marker mismatch')
    final_lock = STATE / (REGISTRY_NAME + '.lock')
    require(os.path.samestat(os.fstat(lock_fd), final_lock.lstat()), 'registry lock changed')
    if not kind(CONFIG / CONFIG_NAME):
        publish(CONFIG / CONFIG_NAME, defaults, 0o644)
    if plan:
        PLAN.unlink()
        sync(PLAN.parent)
    publish(BIN / 're.port', script, 0o755, replace=True)


try:
    install()
except BlockingIOError:
    raise SystemExit('Installation stopped: re.port is busy. Retry when idle.')
except (OSError, ValueError, TypeError, KeyError, SyntaxError) as exc:
    raise SystemExit(f'Installation stopped: {exc}. Resolve the error and rerun install.sh.')
PY

echo "Installation completed."
