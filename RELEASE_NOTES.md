# re.port v0.3.0

**Back up before upgrading.** This release moves the default storage directories
and protects both previous locations against accidental reuse. The command
remains `re.port` and the registry stays on schema 1. No network rules change.

| File | v0.3.0 location |
| --- | --- |
| Configuration | `/etc/re-port/re_port_config.json` |
| Registry | `/var/lib/re-port/re_port_registry.json` |
| Registry lock | `/var/lib/re-port/re_port_registry.json.lock` |
| Backups | `/var/lib/re-port/backups/` |

## Upgrading from v0.1.0 or v0.2.0

1. Stop scheduled calls and all writers. Run `sudo re.port backup` with the
   old CLI. Keep a verified off-host copy and a filesystem snapshot of the
   executable, configuration, state, markers and metadata.
2. Check [filesystem support](https://github.com/aeternull/re.port/blob/v0.3.0/docs/USER_GUIDE.md#filesystem-requirements-and-rollback).
   New directories require Linux `renameat2` with `RENAME_NOREPLACE`.
   Moving existing trees also requires `RENAME_EXCHANGE`.
3. Run `sudo ./install.sh` from the verified v0.3.0 tree. Both releases can
   upgrade directly, including hosts already upgraded from v0.1.0 to v0.2.0.
   The installer moves whole trees without rewriting existing JSON. It
   preserves the lock device and inode, backups and historical markers.
4. Update scripts that specify old paths. External custom files stay in place.
   Check `re.port --version`, `sudo re.port info`, `sudo re.port list` and
   `sudo re.port check` before restarting automation.

Keep the regular files named `re.port` and `re_port` under both `/etc` and
`/var/lib`. They protect retired names even on fresh installations.

## Reliability fixes

- The installer checks dependencies and its source directory before writing.
  It refuses conflicting trees instead of merging registries.
- Alternate paths through symlinked parents now receive the same migration
  checks. The CLI refuses to recreate a missing system lock, including when
  an external registry uses the default configuration.
- Concurrent backups cannot overwrite each other. A failed backup stops
  import before either data file is replaced. Import still replaces the
  two JSON files separately, so a crash between replacements can split them.

## Recovery

If interrupted, keep the lock, markers, staging entries and
`/var/lib/.re-port-install`. Resolve the error and retry the same installer.
If copying a snapshot changed inode identities, stop and follow the
[offline recovery procedure](https://github.com/aeternull/re.port/blob/v0.3.0/docs/USER_GUIDE.md#filesystem-requirements-and-rollback).
**Automatic downgrade is unsupported.** Never run an older installer over
v0.3.0 or delete markers to force a downgrade.

## Release files

Download `re_port-0.3.0.tar.gz` and `SHA256SUMS` from the same trusted release.
Run `sha256sum -c SHA256SUMS` before extraction. A checksum verifies integrity
but cannot authenticate the publisher. GitHub's automatic source archives
have different checksums.

The CLI requires Linux and Python 3.8 or newer. CI covers Python 3.8–3.14.
The reproducible source build uses Debian 12 amd64, CPython 3.11.2 and
zlib 1.2.13. No Python packages are required.
