#!/bin/bash

set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

if [[ $EUID -ne 0 ]]; then
    echo "Run this script as root." >&2
    exit 1
fi

missing=()
for tool in python3 ip ss nft install; do
    if ! command -v "$tool" >/dev/null; then
        missing+=("$tool")
    fi
done
if (( ${#missing[@]} )); then
    echo "Missing commands in PATH: ${missing[*]}" >&2
    echo "Check Python 3, iproute2, nftables and coreutils." >&2
    exit 1
fi

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
    echo "Python 3.8 or newer is required." >&2
    exit 1
fi

if [[ ! -d /usr/local/bin ]]; then
    install -d -m 755 /usr/local/bin
fi
if [[ ! -d /etc/re.port ]]; then
    install -d -m 755 /etc/re.port
fi
if [[ ! -d /var/lib/re.port ]]; then
    install -d -m 700 /var/lib/re.port
fi

if [[ ! -e /etc/re.port/config.json && ! -L /etc/re.port/config.json ]]; then
    install -m 644 config.json /etc/re.port/config.json
fi

install -m 755 re.port.py /usr/local/bin/re.port
echo "Installation completed."
