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

# Clean install/reinstall only. Old versions are intentionally NOT migrated.
python3 -I -B - <<'PYINSTALL'
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

ROOT = Path('/')
BIN = ROOT / 'usr/local/bin'
CONFIG = ROOT / 'etc/re-port'
STATE = ROOT / 'var/lib/re-port'
CONFIG_FILE = CONFIG / 're_port_config.json'
REGISTRY_FILE = STATE / 're_port_registry.json'
LOCK_FILE = STATE / 're_port_registry.json.lock'


def require(ok, message):
    if not ok:
        raise SystemExit('Installation stopped: ' + message)


def kind(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(mode):
        return 'directory'
    if stat.S_ISREG(mode):
        return 'file'
    raise SystemExit('Installation stopped: unexpected link or special file: ' + str(path))


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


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


def install():
    script = Path('re_port.py').read_bytes()
    defaults = Path('re_port_config.json').read_bytes()
    require(script and defaults, 'missing or empty source')
    app = {'__name__': 're_port'}
    exec(compile(script, 're_port.py', 'exec'), app)
    app['validate_config'](app['read_json'](Path('re_port_config.json')))
    require(isinstance(app.get('VERSION'), str), 'missing source version')
    os.umask(0o022)

    for folder, mode in ((BIN, 0o755), (CONFIG, 0o755), (STATE, 0o700)):
        require(kind(folder) in (None, 'directory'), 'invalid destination: ' + str(folder))
        if kind(folder) is None:
            folder.mkdir(parents=True, mode=mode)
            sync(folder.parent)

    bin_fd = os.open(BIN, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(bin_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in (BIN / 're.port', CONFIG_FILE, REGISTRY_FILE, LOCK_FILE):
            require(kind(path) in (None, 'file'), 'invalid destination file: ' + str(path))

        if kind(REGISTRY_FILE):
            require(kind(LOCK_FILE) == 'file',
                    'existing registry has no lock; manual recovery required')

        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if kind(LOCK_FILE) is None:
            try:
                lock_fd = os.open(LOCK_FILE, flags | os.O_CREAT | os.O_EXCL, 0o600)
                sync(STATE)
            except FileExistsError:
                raise SystemExit('Installation stopped: concurrent lock creation')
        else:
            lock_fd = os.open(LOCK_FILE, flags)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(os.path.samestat(os.fstat(lock_fd), LOCK_FILE.lstat()),
                    'registry lock identity changed')
            # Validate the current files while holding the registry lock.
            # A writer may have changed them before flock was acquired.
            if kind(REGISTRY_FILE):
                app['validate_registry'](app['read_json'](REGISTRY_FILE))
            if kind(CONFIG_FILE):
                app['validate_config'](app['read_json'](CONFIG_FILE))
            if kind(CONFIG_FILE) is None:
                publish(CONFIG_FILE, defaults, 0o644)
            # Never replace the registry or its lock during installation.
            publish(BIN / 're.port', script, 0o755, replace=True)
        finally:
            os.close(lock_fd)
    finally:
        os.close(bin_fd)


try:
    install()
except BlockingIOError:
    raise SystemExit('Installation stopped: re.port busy. Retry when idle.')
except (OSError, ValueError, TypeError, KeyError, SyntaxError) as exc:
    raise SystemExit('Installation stopped: ' + str(exc))
PYINSTALL

echo 'Installation completed.'
