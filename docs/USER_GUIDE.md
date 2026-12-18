# re.port user guide

[Quick start](../README.md#quick-start) · [Commands](#command-reference) ·
[Configuration](#configuration-and-registry) · [Recovery](#backup-and-recovery) ·
[Upgrades](#upgrades-and-uninstallation) · [Deployment checklist](../DEPLOYMENT.md)

## Names and distribution files

The repository and installed command are called `re.port`. The executable
comes from `re_port.py`. The installer uses [re_port_config.json](../re_port_config.json)
as the initial configuration. You can run `python3 re_port.py --help` from
the source directory before installing.

This guide describes the development tree. Its paths and migration procedure
are unreleased. The published [v0.2.0 instructions](https://github.com/aeternull/re.port/blob/v0.2.0/README.md)
still use underscore directories. Check the source revision as well as the
version string during development.

Use the source archive for the [release](https://github.com/aeternull/re.port/releases)
you intend to deploy or a trusted checkout. The commands below use the
default system paths. Replace the documentation addresses with your own.
The allocation, reservation and adoption examples are independent.

### Verifying a download

The published v0.2.0 release has GitHub source downloads only. For releases
that include `re_port-X.Y.Z.tar.gz` and `SHA256SUMS`, download both assets
from the same trusted release into an empty directory. Check that the file
listed in `SHA256SUMS` is the archive you chose, then run the check.

```sh
sha256sum -c SHA256SUMS
```

Stop if the check fails. A matching checksum verifies integrity. It cannot
authenticate the publisher if someone replaced both files. Verify the source
independently before running any code. GitHub's automatic source downloads
have different checksums.

Extract the verified archive in a fresh directory and enter the source tree.
Replace `X.Y.Z` with the release version.

```sh
tar -xzf re_port-X.Y.Z.tar.gz
cd re_port-X.Y.Z
```

## Installation

For an existing installation, read [Upgrades and uninstallation](#upgrades-and-uninstallation) first.

Run re.port on the Linux host whose ports you want to manage. You'll need
Python 3.8 or newer, `ip` and `ss` from iproute2, and `nft` from nftables.
CI targets Python 3.8–3.14. The [release toolchain](#release-preparation)
is a separate requirement for official builds.
The installer also uses Bash and `dirname` from coreutils. The program is one
Python file and uses only the standard library. No pip or virtual environment
is needed. Review [filesystem requirements](#filesystem-requirements-and-rollback)
and use a trusted source tree. The installer loads the supplied Python
module as root to share its marker and configuration checks. From the
root of that tree, run the following commands.

```sh
sudo ./install.sh
re.port --version
re.port --help
sudo re.port info
```

The installer puts the executable in `/usr/local/bin/re.port`. The examples
use `sudo` for access to the private registry and the host's nftables ruleset.
Run in the host network namespace so the scan sees the intended network.

## Command reference

Run `re.port allocate --help` or replace `allocate` with another command. Use a single port such as `22` or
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

Use full option names. The global options `--registry FILE`, `--config FILE`
and `--accept-host-change` work before or after a command. Only `reserve`
accepts `--size`. Only `import` accepts `--dry-run`. `info` and `export` always
emit JSON. Run the examples with the privileges described in [Installation](#installation).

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

A request for several known ports also requires the recorded external ports
to be contiguous and in the same order. `release` checks the whole range
before removing any mapping. Releasing a mapping keeps any reservation.
Neither action changes forwarding rules.

### Reserving space for a machine

In this example the host has a suitable block starting at 12000. Your
numbers may differ.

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

## Reading a scan

A port can look free in `ss` while a DNAT rule still sends it to a guest.
Use both the listener and forwarding information before assigning it.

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

A redirect or a DNAT target that cannot be identified can count as a
conflict. A forwarding rule on an unassigned port inside a reservation can
also conflict. The `dnat` field in `scan --json` includes redirect ports.

A scan is a snapshot. A service can start listening immediately afterwards.

## Configuration and registry

| Default path | Purpose |
| --- | --- |
| `/etc/re-port/re_port_config.json` | Allocation policy, overridable with `--config FILE`. |
| `/var/lib/re-port/re_port_registry.json` | Persistent assignments, overridable with `--registry FILE`. |
| `/var/lib/re-port/re_port_registry.json.lock` | Exclusive lock shared by processes using this registry. |
| `/var/lib/re-port/backups/` | Backups beside the registry. |

### Configuration

The [default configuration](../re_port_config.json) is also used when the file is absent.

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
file for exclusions you expect to change. There is no `unexclude` command. Changing the allocation policy leaves existing mappings in place.

An exclusion added with `exclude` must not overlap a saved mapping or a
reserved block. Choose an integer from 1 to 65535 for `block_size`. An
otherwise valid size can still exceed the largest available span.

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
Mappings use decimal strings for internal ports and integers for external
ports. Duplicate JSON keys and unsupported schemas are rejected.

### Concurrent access

Use the CLI for changes so validation and locking apply. Commands sharing a
registry serialize their work with `flock`. Separate registries have independent
locks, even if they share a config file. Use one registry for a host and
keep the registry, lock and config at distinct paths in trusted directories.
The lock is held during interactive prompts. Supply all arguments in scripts.

`list`, `info`, `scan` and `check` leave the registry unchanged. They can still
create a custom registry directory and lock file. The default installation
requires both verified directory trees and an existing registry lock. Never delete or replace the lock
to work around a blocked command.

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
Run the example in a private directory with no existing `backup.json`.
The shell creates the export file as your current user.

```sh
sudo re.port backup
umask 077
sudo re.port export > backup.json
sudo re.port import backup.json --dry-run
```

The `backup` command prints the path of a timestamped JSON file. It writes
and syncs a private temporary file, then publishes it by hard link without
replacing any existing file. Collisions use suffixes `-1` through `-999`.
If publication or sync fails, import stops before replacing data. Inspect
the backup directory after an error, since a complete file can already
exist if the last sync failed. Both
`backup` and `export` include the effective configuration with defaults.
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

## Upgrades and uninstallation

### Upgrading from v0.1.0

Upgrade directly from dotted directories. You do not need to install
v0.2.0 first. Follow the shared procedure below.

### Upgrading from v0.2.0

The same procedure covers underscore directories with or without historical
markers. The two releases share registry schema 1.

### Preparing and running the upgrade

Stop scheduled calls, finish interactive sessions and stop all writers,
including scripts with custom paths. Discard output from any stale process.
Run `sudo re.port backup` with the old CLI and store a verified copy off-host.
Also take a consistent filesystem snapshot of the executable, both directory
trees, retirement markers, backups and metadata. Record device and inode
numbers of the directories and registry lock. A JSON export alone cannot
restore that filesystem state.

| Component | v0.1.0 | v0.2.0 | Development tree |
| --- | --- | --- | --- |
| Configuration | `/etc/re.port/config.json` | `/etc/re_port/re_port_config.json` | `/etc/re-port/re_port_config.json` |
| Registry | `/var/lib/re.port/registry.json` | `/var/lib/re_port/re_port_registry.json` | `/var/lib/re-port/re_port_registry.json` |

The lock appends `.lock` to the registry path. Backups stay in `backups/`
beside it. Both previous releases can upgrade directly. A completed
v0.1.0 → v0.2.0 upgrade is also supported. Use `sudo ./install.sh` from
the new source tree. It moves whole trees, including hidden files and
backups, without rewriting existing JSON or changing schema 1. Only the
v0.1.0 managed filenames need renaming. File owners, modes, hard links and
extended attributes travel with the original objects. Directory timestamps
and inode change times can change during renames. Check relative symlinks
and scripts referencing old paths.

The installer locks the executable directory and the registry, checks the
lock device and inode, then replaces `/usr/local/bin/re.port` last. Repeating
installation keeps existing configuration and state. A missing configuration
is initialized from the template. The registry need not exist before first use.
Verify `sudo re.port info`, `sudo re.port list` and `sudo re.port check`
against your snapshot before restarting automation.

### Retirement markers and custom paths

Keep the regular files named `re.port` and `re_port` in both `/etc` and
`/var/lib`. They prevent old default-path clients from recreating a parallel
store, including writers that opened the lock before the upgrade. A moved
tree has a migration marker. Previously unused paths get reservation markers,
including both older names on a clean installation. Existing v0.2.0 markers
still refer to the intermediate path and its directory inode. This is expected.
The CLI checks markers before and after locking. Use the installer to prepare
default storage. Never delete a marker or replace a missing lock by hand.

External `--config` and `--registry` files are left untouched. Pass both
external paths to work independently of the managed installation. Anything
inside a moved tree travels with it. Update explicit paths in every caller.
Retired names and migration work paths are reserved. A separate registry
does not lock a shared configuration. Coordinate all such writers yourself.

### Interrupted installation

- **Busy lock.** Let the process finish and retry. Never bypass its lock.
- **Earlier interrupted upgrade.** An existing `.re_port_migration` belongs
  to v0.2.0. Preserve the entire state. If this is a verified unfinished
  v0.2.0 upgrade, complete it with that installer before starting the new one.
  Never run it against an active or pending third-generation installation.
- **Current interruption.** Keep `/var/lib/.re-port-install`, all markers
  and any `.re-port-migration` or `.re-port-new.*` entries under either parent.
  The temporary installation record binds both sources to their device and
  inode identities, including the managed files. The CLI blocks default
  storage while the record exists. Correct the reported problem and rerun
  the same installer. Only matching trees can resume. A crash before record
  publication can leave unused private preparation directories. Preserve
  them for inspection. If only executable publication failed, rerun normally.
- **Conflict.** Multiple candidate trees, mixed unverified generations,
  conflicting filenames, unexpected links, mismatched identities or unknown
  markers require operator review. Keep all copies and stop writers. Compare
  them against the snapshot on an isolated host. No automatic merge occurs.

### Filesystem requirements and rollback

Use trusted parents with Linux `flock`, hard links, directory sync and a C
library exposing [renameat2](https://man7.org/linux/man-pages/man2/rename.2.html).
New tree publication requires `RENAME_NOREPLACE`. Moving a legacy tree also
requires `RENAME_EXCHANGE` between a file and directory. The installer probes
the parents first. Direct mount points and some overlays can still refuse a
move. Separate filesystems for `/etc` and `/var/lib` are fine. Each move stays
in its parent. There is no copy-and-delete fallback or single transaction
across both trees. Keep the host quiescent throughout recovery.

**Automatic downgrade is unsupported.** Never run an old installer over a
new installation. For rollback, stop every writer, preserve the current
state and restore a matched pre-upgrade snapshot of executable, directories
and markers together. Reconcile later allocations before resuming service.

**Changed inodes after copying or restoring**

Keep the rejected trees and
original markers intact. First try restoring the identity-preserving filesystem
snapshot in isolation. If unavailable, provision a clean isolated target with
the intended installer. Verify the saved files against a trusted inventory,
including hashes, owners, permissions, aliases and assignments. With writers
stopped, restore verified data and backups into the newly initialized
directories, preserving the new directories, lock and marker set. Never copy
the old lock or transplant marker files onto different directories. Validate
the host identity, registry counts, network conflicts and a new backup on
the recovery target before cutover. This is a separate offline restore with
a new lock identity. If the inventory cannot establish provenance, stop and
retain both copies for manual review.

### Uninstallation

Pause scheduled calls, wait for running commands and save a backup with
`sudo re.port backup`. Verify that `/usr/local/bin/re.port` is the copy
installed from this project. Remove only that executable if you want to
uninstall the CLI. Remove references to it from your own automation.

Leave the configuration, registry, backups, lock file and retirement markers
in place. Reinstalling with the same paths reuses that data. Removing the CLI
does not change network rules or stop services.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| A tool is missing or cannot read the ruleset | Run on the host with the intended privileges. Check that `ip`, `ss` and `nft` are on the executing user's PATH. |
| A command appears to wait | Check for another invocation holding the lock, including one waiting for keyboard input. |
| A range fails despite enough free ports | Compare the requested size with the largest contiguous block in the error. |
| A known port triggers a warning | Review `sudo re.port check` and compare the saved IP, alias and internal port with the live forwarding targets. |
| The host identity changed | Review the recorded and current values before [accepting the change](#when-the-host-changes). |
| Migration is incomplete | Preserve both trees and follow the [upgrade procedure](#upgrading-from-v010). |

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The command completed. Inspect `potential_conflicts` separately for `check`. |
| 1 | An operational error, such as a failed probe, invalid registry or unavailable port range. |
| 2 | Invalid CLI syntax or argument combination. |

Diagnostics and warnings go to standard error.

## Tests

From the repository root, run the tests without root privileges.

```sh
python3 -B -W error -m unittest discover -s tests -v
bash -n install.sh
```

The tests use temporary storage, synthetic network data and real Linux file
locks. The [CI workflow](../.github/workflows/ci.yml) covers Python 3.8–3.14.

In a full Git checkout, set `RE_PORT_TEST_HISTORY=1` for the same test
command to exercise the published v0.1.0 and v0.2.0 CLI sources. The
Python 3.11 matrix job enables this check. Archive tests need no Git history.

## Release preparation

The [builder](../tools/build_release.py) runs offline on Linux with Python
3.8–3.14 and the standard library. Official builds use Debian 12 amd64,
CPython 3.11.2 and zlib 1.2.13 (build and runtime). CI rejects other versions
in the artifacts job. Compare bytes within this environment. Other Python
or compression library builds may produce different bytes.

From a clean source tree, check `VERSION` in `re_port.py`, the
[changelog](../CHANGELOG.md) and [release notes](../RELEASE_NOTES.md).
Run the full tests above, then build and check the archive.

```sh
python3 -B tools/build_release.py dist
(cd dist && sha256sum -c SHA256SUMS)
```

The builder locates sources relative to its script. The destination is
relative to your working directory unless absolute. Use a new or empty
directory under an existing trusted parent, without symlinks or `..`.
The builder reads every listed regular file before writing. It publishes
the archive and checksum together by renaming a private sibling directory.
An empty destination is replaced with a directory of mode 0700. A forced
termination can leave a hidden `.re_port-*` staging directory. Inspect it
before cleanup and never publish its contents.

The USTAR archive includes the program, configuration template, installer,
license, documentation, tests and builder. Sorted entries have numeric
owners 0/0, empty owner names and mode 0644 for regular data files. The CLI,
installer and explicit directory entries have mode 0755.
Tar and gzip timestamps are fixed at 2000-01-01 UTC. Gzip uses level 9
and omits the original filename.

The [archive tests](../tests/test_build_release.py) verify the exact file list,
contents and metadata before rebuilding from the unpacked sources. They
compare both output files byte for byte and run an isolated installation
and upgrade, execute the installed CLI, remove it manually and reinstall it.
No live system paths are used.

Verify all seven Python jobs and the artifacts job for the exact release
commit. Dispatch CI manually for documentation-only branch pushes. After
approval, create an annotated `vX.Y.Z` tag on that commit. Check the tag SHA,
tag CI and the checksum printed by the artifacts job against the local build.
Publish the reviewed notes manually with only `re_port-X.Y.Z.tar.gz` and
`SHA256SUMS` as attached assets. Download both again, compare them with
the local files and [verify the checksum](#verifying-a-download).

## License

[MIT](../LICENSE)
