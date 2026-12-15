# re.port

A persistent, conflict-aware port allocator for Linux hosts.

## Why re.port exists

I love Incus. On my VPS and my home server, I give almost every service
its own container. That means a lot of port forwarding.

I'd rather save my imagination for something more interesting than picking
yet another port number. And once I'd picked one, I had to remember which
container I'd given it to. So I wrote a little script to do both.

As my infrastructure grew, I decided it was time to turn that little script
into a proper tool. I figured if I was going to build it, I might as well
build it well and make it a pleasure to use.

That's how re.port came about. It remembers which ports I've assigned and
checks the host for conflicts. A port can look free in `ss` even when a
DNAT rule already forwards it to another container.

I've tested re.port on my VPS with Incus containers and both IPv4 and IPv6
DNAT. You don't need Incus to use it. All re.port needs to know about a
machine is its IP address and the ports you want to forward.

## Quick start

After [installation](#installation), try allocating a host port for SSH on a
machine at `192.0.2.10`. Replace the example address with your machine's IP.

```console
$ sudo re.port allocate 192.0.2.10 22
External port(s): 10000
$ sudo re.port allocate 192.0.2.10 22
External port(s): 10000
```

Your number may differ. The important part is that the second request returns
the same number. You can close the terminal, reboot the host and ask again.

At this point, re.port has saved a mapping. **It hasn't opened a port or
created a forwarding rule.** Configure forwarding with the tools you already
use. Then compare the live host with the registry.

```sh
sudo re.port list
sudo re.port check
```

Already have forwarding rules? [Record those first](#bringing-existing-forwards-into-the-registry)
so re.port knows which ports belong to which machines.

## Installation

Run re.port on the Linux host whose ports you want to manage. You'll need
Python 3.8 or newer, `ip` and `ss` from iproute2, and `nft` from nftables.
The installer also uses Bash and `dirname` from coreutils. The program is one
Python file and uses only the standard library. No pip or virtual environment
is needed.

```sh
git clone https://github.com/aeternull/re.port.git
cd re.port
sudo ./install.sh
re.port --version
re.port --help
sudo re.port info
```

The installer puts the executable in `/usr/local/bin/re.port`. The examples
use `sudo` for access to the private registry and the host's nftables ruleset.
Run in the host network namespace so the scan sees the intended network.

### Upgrading from v0.1.0

Pause scheduled re.port commands and finish interactive sessions. Run
`sudo re.port backup` with the old CLI and keep a copy outside the data
directory. From the new checkout, run `sudo ./install.sh`. Verify the paths
with `sudo re.port info` and review `sudo re.port check` before resuming jobs.

The executable stays at `/usr/local/bin/re.port`. The installer moves both
default directories, including hidden files, backups and any other contents.
It renames the following files without rewriting their contents.

| v0.1.0 | v0.2.0 |
| --- | --- |
| `/etc/re.port/config.json` | `/etc/re_port/re_port_config.json` |
| `/var/lib/re.port/registry.json` | `/var/lib/re_port/re_port_registry.json` |
| `/var/lib/re.port/registry.json.lock` | `/var/lib/re_port/re_port_registry.json.lock` |
| `/var/lib/re.port/backups/` | `/var/lib/re_port/backups/` |

Ownership, permissions, the lock inode and registry schema 1 are preserved.
Update any scripts that pass the old paths explicitly. Custom paths outside
these directories are left alone. Check relative symlinks in extra files
after the move. Keep the small marker files at the former directory paths.
During migration, the installer atomically exchanges each old directory
with a regular file. It records the target path and directory inode so a
retry can identify the staged tree. The file also blocks old processes from
recreating the directory, even if they opened the lock before the upgrade.
Discard output from any v0.1.0 command still running during migration.

- **Busy.** Another installer or CLI holds the lock. Retry when it exits.
- **Conflict.** If both directories exist for either location, the installer
  stops, even if one is empty. It also rejects symlinks at managed paths.
  Back up both trees and compare them before moving the unwanted tree aside.
  Never delete a lock file to bypass a conflict.
- **Interrupted upgrade.** Leave the markers and any `.re_port_migration`
  entries under `/etc` or `/var/lib` in place. Correct the reported error and
  rerun the same installer. It resumes the move and replaces the executable
  last. The old CLI may be unavailable until this completes.

### Filesystem requirements and rollback

Upgrades use [Linux renameat2](https://man7.org/linux/man-pages/man2/rename.2.html)
through the C library (Linux 3.15 or later, glibc 2.28 or another libc exposing
the function). Both filesystems must support `RENAME_EXCHANGE` between a file
and directory and `RENAME_NOREPLACE`. The installer probes these operations
before moving either legacy tree. Fresh installs skip the probes. Separate
filesystems for `/etc` and `/var/lib` are fine. Each move stays in its own
parent directory. Direct mount points and some overlay directories may still
refuse renames. The two trees do not move in a single transaction.

**There is no automatic downgrade.** On a migrated host the marker files
block the v0.1.0 installer. A fresh v0.2.0 installation has no legacy
directories to retire, so running v0.1.0 can create a separate empty registry.
Do not remove markers or run the old installer over v0.2.0. If rollback is
necessary, stop all writers, preserve the current trees and restore a
consistent pre-upgrade snapshot of the executable and both directories.
Reconcile assignments made after that snapshot before resuming service.

## Bringing existing forwards into the registry

Suppose port `22010` on your VPS already forwards to port `22` on a guest.
Use `adopt` to record that choice. The **internal port comes first**.

```sh
sudo re.port adopt 192.0.2.10 22 22010
sudo re.port link 192.0.2.10 2001:db8::10
sudo re.port check
```

Here the guest has two addresses. Both DNAT rules forward to the same SSH
service.

| Host endpoint | Guest endpoint |
| --- | --- |
| `198.51.100.5:22010` | `192.0.2.10:22` |
| `[2001:db8::5]:22010` | `[2001:db8::10]:22` |

Once linked, either address refers to the same machine. Asking for
`sudo re.port allocate 2001:db8::10 22` returns `22010`. Each machine can have
one alias from the other IP family.

`adopt` checks the registry and explicit exclusions. It warns about ephemeral
ports and ports outside the configured allocation range. It skips live socket
and NAT checks, so run `check` afterwards. For ranges, supply equal lengths,
for example `sudo re.port adopt 192.0.2.10 8000-8003 22020-22023`.

## How allocation works

An internal port belongs to a machine. An external port belongs to the host.
re.port treats one external number as a single resource across TCP, UDP,
IPv4, IPv6 and all host addresses.

1. For a known mapping, return the recorded number. A new conflict produces a
   warning and leaves the mapping in place.
2. For a new request, look inside the machine's reserved blocks first. If none
   can fit the request, search the shared pool.
3. Skip occupied sockets, detected NAT ports, exclusions, the effective
   ephemeral range and ports claimed by other allocations or reservations.
4. Pick the smallest free span that fits. For equal spans, use the lowest
   starting port.

Ranges are inclusive and contiguous. A request that overlaps only part of an
existing mapping fails. Request the unmapped ports separately or review the
existing assignments before releasing them.

### Reserving space for a machine

```console
$ sudo re.port reserve 192.0.2.20 --size 64
Reserved: 12000-12063
$ sudo re.port allocate 192.0.2.20 8000-8003
External port(s): 12000-12003
```

To return that space, release the **internal** ports, then remove the exact
**external** block printed by `reserve`. Remove any corresponding network rules
separately.

```sh
sudo re.port release 192.0.2.20 8000-8003
sudo re.port unreserve 192.0.2.20 12000-12063
```

A reservation only coordinates users of the same registry. Other programs
can still bind those ports.

## Reading a scan

`sudo re.port scan` shows sockets, NAT ports, ephemeral ports, exclusions,
allocations and reservations. `sudo re.port check --json` compares the registry
with that live state.

| Result | Meaning |
| --- | --- |
| `matched` | The observed NAT targets agree with the machine's address or alias and internal port. |
| `unused` | No matching NAT rule or other detected conflict was found for this mapping. Check the service before releasing it. |
| `potential_conflicts` | A mapping or reservation overlaps a socket, exclusion, ephemeral port or unexpected NAT target. |

A match can come from just one address family. It doesn't verify connectivity
or every protocol. For automation, inspect `potential_conflicts` directly.
A successful check can report conflicts and still exit with status 0.

The scan reads `ss`, the nftables JSON ruleset and Linux's
`ip_local_port_range` minus `ip_local_reserved_ports`. It understands explicit
destination ports, ranges and inline sets on DNAT and redirect rules. Complex
rules, named sets and forwarding outside the visible ruleset can limit
coverage. Unsupported destination port expressions can stop a scan.
Each system command has a 10-second timeout. If `ss` reports a warning or
returns an unrecognized record, re.port stops the scan.

A scan is a snapshot. A service can start listening immediately afterwards.

## Command reference

Run `re.port COMMAND --help` for examples. Use a single port such as `22` or
a range such as `8000-8003`. The examples below are independent.

| Example | What it does |
| --- | --- |
| `re.port allocate 192.0.2.10 22` | Get a persistent external port. |
| `re.port reserve 192.0.2.10 --size 64` | Set aside a contiguous block. |
| `re.port release 192.0.2.10 22` | Forget a mapping by internal port. |
| `re.port unreserve 192.0.2.10 12000-12063` | Free an empty reservation. |
| `re.port adopt 192.0.2.10 22 22010` | Register a known external port. |
| `re.port link 192.0.2.10 2001:db8::10` | Associate two addresses with one machine. |
| `re.port exclude 15000-15100` | Persist an exclusion in the registry. |
| `re.port list --json` | Print the registry. |
| `re.port scan --json` | Show host and registry port usage. |
| `re.port check --json` | Compare recorded and observed assignments. |
| `re.port info` | Show versions, paths, host identity and counts as JSON. |
| `re.port prune` | Remove machines with no allocations or reservations, including their aliases. |
| `re.port export` | Write the registry and effective configuration to standard output. |
| `re.port backup` | Save a timestamped export and print its path. |
| `re.port import backup.json --dry-run` | Validate a backup against the current host. |

`allocate`, `reserve`, `release` and `unreserve` prompt for missing IP or port
arguments. Omit `--json` on `list`, `scan` and `check` for human-readable output.
CLI syntax errors exit with status 2. Operational errors normally exit with
status 1 and print diagnostics to standard error.

## Configuration and registry

| Default path | Purpose |
| --- | --- |
| `/etc/re_port/re_port_config.json` | Allocation policy, overridable with `--config FILE`. |
| `/var/lib/re_port/re_port_registry.json` | Persistent assignments, overridable with `--registry FILE`. |
| `/var/lib/re_port/re_port_registry.json.lock` | Exclusive lock shared by processes using this registry. |
| `/var/lib/re_port/backups/` | Backups beside the registry. |

### Configuration

The [default configuration](re_port_config.json) is also used when the file is absent.

```json
{
    "port_min": 10000,
    "port_max": 65535,
    "block_size": 512,
    "excluded_ports": []
}
```

Automatic allocation uses the inclusive bounds, from a minimum of 1025 to a
maximum of 65535. `block_size` is the default for `reserve`. For example, set
`"excluded_ports": [16509, "50000-50100"]` to leave space for other services.

Configuration exclusions and registry exclusions are combined. Use the config
file for exclusions you expect to change. There is no `unexclude` command in
v0.2.0. Changing the allocation policy leaves existing mappings in place.

### Registry format

The first successful registry write creates the file. This abbreviated example
shows how one machine's internal ports map to external numbers.

```json
{
    "schema_version": 1,
    "machines": {
        "192.0.2.10": {
            "aliases": ["2001:db8::10"],
            "blocks": [[22000, 22063]],
            "mappings": {"22": 22010}
        }
    },
    "excluded": []
}
```

A live registry also records the host identity. Legacy registries without
`schema_version` are read as schema 1. Machines without `aliases` are supported.
Use the CLI for changes so validation and locking apply. Commands sharing a
registry serialize their work with `flock`. Separate registries have independent
locks, even if they share a config file.

### When the host changes

re.port compares the hostname, machine ID and global, non-temporary addresses
with the saved identity. If they differ, review the previous and current values.
A populated legacy registry with no identity also requires confirmation.

After verifying the change, add `--accept-host-change` to the intended command.
For example, `sudo re.port check --accept-host-change` checks the current host
without updating the registry. Repeat the flag on your next registry write to
persist the new identity.

## Backup and recovery

Backups and exports can contain host identifiers and private addresses. Use
trusted directories and protect exported files. Keep a copy off the host.

```sh
sudo re.port backup
umask 077
sudo re.port export > backup.json
sudo re.port import backup.json --dry-run
```

The import file must be a complete export. A raw registry from `list --json`
lacks the configuration. A dry run validates the incoming data and checks live
conflicts without replacing either file or creating a backup. It can create
the lock file and its directory.

An adopted port inside the ephemeral range can cause import to fail even if
`adopt` previously succeeded. Review `scan` and `check` before proceeding.

**A real import replaces both the registry and configuration.** Once you've
reviewed the dry run, run `sudo re.port import backup.json`. re.port prints
the path of an automatic backup before replacing either file. Run
`sudo re.port check` afterwards.

Each file is replaced atomically. If registry replacement fails, re.port
attempts to restore the previous configuration. A crash between replacements
can leave the two files out of sync. If import is interrupted or rollback
fails, pause other writes, preserve both files and compare them with the
printed backup. Validate the chosen backup with `--dry-run` before retrying.
The current files must also pass validation for import to run.

## Release history

See the [changelog](CHANGELOG.md) for changes in each release.

## Development

From the repository root, run the tests without root privileges.

```sh
python3 -B -m unittest discover -s tests -v
bash -n install.sh
```

The tests use temporary storage, synthetic network data and real Linux file
locks. The [CI workflow](.github/workflows/tests.yml) covers Python 3.8–3.14.

## License

[MIT](LICENSE)
