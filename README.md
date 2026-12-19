# re.port

**Allocate. Reserve. Remember.**

[![CI](https://github.com/aeternull/re.port/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/aeternull/re.port/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/aeternull/re.port)](https://github.com/aeternull/re.port/releases)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-3776AB)](#requirements)
[![Linux](https://img.shields.io/badge/platform-Linux-333333)](#requirements)
[![MIT](https://img.shields.io/badge/license-MIT-2EA44F)](LICENSE)

**A persistent, conflict-aware port allocator for Linux hosts.**

Every container on your server can listen on port 22. Which port on the
host gets you to the right one?

Give re.port the guest's IP address and service port. It checks the host
for conflicts, picks an external port and remembers the assignment.
Ask again after a reboot and you get the same number.

[Quick start](#quick-start) · [User guide](docs/USER_GUIDE.md) · [Deployment checklist](DEPLOYMENT.md)

> [!IMPORTANT]
> re.port records port assignments. It never opens ports or changes your
> firewall or forwarding rules. Keep using your usual networking tools.

## How it works

```mermaid
flowchart TD
    A[Machine IP and service port] --> B{Already assigned?}
    B -->|Yes| C[Return saved port]
    B -->|No| D[Check host and registry]
    D --> E[Choose and save a free port]
```

For a new assignment, re.port checks listening sockets, nftables rules,
the kernel's ephemeral range and your exclusions. It tries the machine's
reserved blocks first, then the shared pool.

## Example

Two guests share one host. Both run SSH on port 22. One also runs a web
server. Here's one possible set of assignments.

| Guest | Service | Guest port | Host port |
| --- | --- | ---: | ---: |
| `192.0.2.10` | SSH | 22 | 10000 |
| `192.0.2.11` | SSH | 22 | 10001 |
| `192.0.2.10` | HTTP | 80 | 10002 |

## Requirements

- Linux with Python 3.8 or newer. CI covers Python 3.8–3.14.
- `ip` and `ss` from iproute2, and `nft` from nftables.
- Bash and `dirname` for installation; trusted writable system directories and Linux `flock`.
- Access to the host's network namespace, nftables ruleset and registry.

re.port is a single Python file. It uses only the standard library.

## Quick start

### 1. Install

For v0.3.1, download `re_port-0.3.1.tar.gz` and `SHA256SUMS`
from the same trusted [release](https://github.com/aeternull/re.port/releases)
into an empty directory. [Verify the download](docs/USER_GUIDE.md#verifying-a-download)
before running the installer. Stop if the checksum fails.

**Existing installation?** [Back up and transfer your state manually](docs/USER_GUIDE.md#upgrades-and-uninstallation).
The installer **does not migrate** older paths or copy registry data. Run it only
after preparing the intended layout; otherwise you may start with an empty registry.

```sh
sha256sum -c SHA256SUMS &&
    tar -xzf re_port-0.3.1.tar.gz &&
    cd re_port-0.3.1 &&
    sudo ./install.sh &&
    re.port --version &&
    sudo re.port info
```

### 2. Allocate a port

Replace the example addresses with your own. These commands save assignments
in the registry. If you already forward traffic to a guest, [record the
existing forward](#existing-port-forwards) first.

```console
$ sudo re.port allocate 192.0.2.10 22
External port(s): 10000
$ sudo re.port allocate 192.0.2.11 22
External port(s): 10001
$ sudo re.port allocate 192.0.2.10 22
External port(s): 10000
```

Your numbers may differ. The third request returns the first guest's saved
port. Use that number when you configure forwarding to the guest.

### 3. Check your mappings

```sh
sudo re.port list
sudo re.port check
```

Before you set up forwarding, a new assignment will usually appear under
`Unused`. After you add a matching DNAT rule, look for it under `Matched`.
Test the connection separately.

## CLI essentials

| Command | Purpose |
| --- | --- |
| `allocate` | Assign a port or range, or retrieve a saved assignment. |
| `reserve` | Set aside a block of ports for a machine. |
| `release` | Forget a mapping by its internal port. |
| `list` | Show saved mappings and reservations. |
| `scan` | See which ports are in use or excluded. |
| `check` | Compare the registry with the host. |
| `backup` | Save the registry and configuration together. |

Use `re.port --help` or `re.port allocate --help` for details.
See the [full command reference](docs/USER_GUIDE.md#command-reference) for all 15 commands.

## Existing port forwards

Already forwarding host port 22010 to SSH on a guest? Record the guest
port first and the host port second. If the guest also has an IPv6 address,
link it to the same entry.

```sh
sudo re.port adopt 192.0.2.10 22 22010
sudo re.port link 192.0.2.10 2001:db8::10
sudo re.port check
```

Use this example instead of allocating a new port for that service.
`adopt` skips live network checks, so review the results of `check`.

## Why I built re.port

I love Incus. On my VPS and my home server, I give almost every service
its own container. That means a lot of port forwarding.

I'd rather save my imagination for something more interesting than picking
yet another port number. And once I'd picked one, I had to remember which
container I'd given it to. So I wrote a little script to do both.

As my infrastructure grew, I decided it was time to turn that little script
into a proper tool. I figured if I was going to build it, I might as well
build it well and make it a pleasure to use.

I've tested re.port on my VPS with Incus containers and both IPv4 and IPv6
DNAT. You don't need Incus to use it.

## Documentation

[Full user guide](docs/USER_GUIDE.md) · [Configuration](docs/USER_GUIDE.md#configuration-and-registry) ·
[Upgrades](docs/USER_GUIDE.md#upgrades-and-uninstallation) · [Recovery](docs/USER_GUIDE.md#backup-and-recovery) ·
[Release notes](RELEASE_NOTES.md) · [Changelog](CHANGELOG.md) · [MIT License](LICENSE)
