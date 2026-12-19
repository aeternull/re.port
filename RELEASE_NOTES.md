# re.port v0.3.1

**Installation is now manual-migration-only.** v0.3.1 removes the installer’s
historical storage migration and the CLI’s dependency on retirement markers.
The CLI command remains `re.port`; registry schema stays at 1. No firewall
or forwarding rules are modified.

## What changed

- A clean install writes to `/etc/re-port/` and `/var/lib/re-port/` without
  creating or requiring historical marker files.
- Reinstalling into the current layout preserves the existing configuration,
  registry and lock file, rather than replacing them.
- Registry and configuration validation now occurs with the registry lock held.
- Expanded regression coverage for concurrent installs, failed executable
  publication, synchronization failures and clean reinstallation.

## Existing installations: read before installing

**v0.3.1 does not transfer older registry data automatically.** If the only
copy of your allocations is in `/var/lib/re.port/` (v0.1.0) or
`/var/lib/re_port/` (v0.2.0), installing v0.3.1 does not move it to the
current layout. Never assume an empty registry contains your old mappings.

1. Stop automation and running `re.port` processes; create a verified
   `sudo re.port backup` with the old CLI and keep an off-host copy.
2. Inventory configuration, allocations, registry and backups. If needed,
   initialize the new layout, then manually restore the verified registry and
   configuration under the new filenames. Do not copy the old lock into an
   active installation or overwrite an existing registry without reconciliation.
3. Run `sudo re.port info`, `sudo re.port list`, `sudo re.port check --json`
   and verify all assignments before resuming automation.

See the [manual upgrade procedure](https://github.com/aeternull/re.port/blob/v0.3.1/docs/USER_GUIDE.md#upgrades-and-uninstallation)
for details. A reinstall on an already populated current layout keeps its
existing data and lock.

## Current default paths

| File | Path |
| --- | --- |
| Configuration | `/etc/re-port/re_port_config.json` |
| Registry | `/var/lib/re-port/re_port_registry.json` |
| Registry lock | `/var/lib/re-port/re_port_registry.json.lock` |
| Backups | `/var/lib/re-port/backups/` |

## Release files

Download `re_port-0.3.1.tar.gz` and `SHA256SUMS` from the same trusted release.
Verify with `sha256sum -c SHA256SUMS` before extraction. A checksum verifies
integrity, not publisher identity if both files were replaced.

Requires Linux and Python 3.8+. CI covers Python 3.8–3.14. Official
reproducible source builds use Debian 12 amd64, CPython 3.11.2 and zlib 1.2.13.
