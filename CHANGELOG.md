# re.port changelog

## [Unreleased]

## [0.3.1] - 2026-12-19

### Changed

- Simplified installation and reinstallation. The installer no longer
  automatically migrates `/etc/re.port`, `/etc/re_port`, `/var/lib/re.port`
  or `/var/lib/re_port`; old state must be transferred manually after backup.
- Removed the installed CLI's dependency on historical retirement marker files.
  Existing clean-layout registry, configuration and lock remain in place on
  reinstallation. Registry schema stays at 1.
- Updated the deployment checklist, user guide and installation tests to
  describe and verify the clean-layout behavior.

### Fixed

- Validate existing registry and configuration after acquiring the registry
  lock, preventing validation against concurrently changed state.
- Restore regression coverage for concurrent installation, failed executable
  publication and filesystem synchronization failures.

### Upgrade requirements

Stop all writers, export a verified backup and inventory current allocations.
The v0.3.1 installer does **not** move data from older storage paths. If your
installation uses them, follow the manual procedure in
[Upgrades and uninstallation](docs/USER_GUIDE.md#upgrades-and-uninstallation)
before starting automation. A reinstall with the current paths preserves the
existing registry, configuration and lock. Do not remove a lock while another
process may be using it.

## [0.3.0] - 2026-12-18

### Added

- A [source release builder](docs/USER_GUIDE.md#release-preparation) and
  CI checks for archive contents, reproducibility, checksums and installation.
- Explicit directory entries with mode 0755 in source archives.
- Regression checks for previous CLI versions, installed execution, manual
  removal and reinstallation. CI treats Python test warnings as errors.

### Changed

- Moved default storage to `/etc/re-port/` and `/var/lib/re-port/`.
  [Direct upgrades](docs/USER_GUIDE.md#upgrades-and-uninstallation) from
  v0.1.0 and v0.2.0 preserve schema 1, the lock inode and historical markers.
  Both retired names are reserved even on new installations. Use the installer
  before accessing managed paths. Check the filesystem and recovery requirements.
- Standardized the documentation and CI workflow across the re.* series.

### Fixed

- Stop installation if dependencies, source location or inputs cannot be verified.
- Publish backups without overwriting existing names, including concurrent
  collisions. A failed backup prevents import from replacing either file.
- Reject ambiguous storage generations and unexpected changes during recovery.
- Check both requested and resolved paths before and after locking. Aliases
  through symlinked parents can no longer bypass migration checks or recreate
  a missing system lock. Using the default configuration with a separate
  registry also requires an intact system lock.

### Upgrade requirements

Stop all writers and take a verified snapshot before upgrading. Keep both
generations of markers and any staging entries after an interruption.
Follow the [recovery procedure](docs/USER_GUIDE.md#interrupted-installation)
if the installer stops. Automatic downgrade is unsupported.

## [0.2.0] - 2026-12-15

### Changed

- Renamed the Python source to `re_port.py` and the configuration template
  to `re_port_config.json`. The CLI is still `re.port`.
- Moved the default configuration to `/etc/re_port/re_port_config.json` and
  the registry to `/var/lib/re_port/re_port_registry.json`. Schema 1 is unchanged.

### Added

- [Resumable upgrades from v0.1.0](docs/USER_GUIDE.md#upgrading-from-v010) preserve
  ownership, permissions, locks, backups and other files. The installer
  refuses conflicting directories and busy locks.
- The CLI blocks creation of a parallel default store when migration is
  incomplete. Marker files prevent old clients from recreating retired paths.

### Upgrade requirements

Migration requires Linux `renameat2` support in libc and on both filesystems.
Update scripts that pass the old paths explicitly. Automatic downgrade is
unsupported.

## [0.1.0] - 2026-12-12

First public release of re.port for Linux.

### Added

- Persistent JSON registry with file locking and atomic file replacement.
- Best-fit allocation of individual ports and contiguous ranges.
- Optional port block reservations for individual machines.
- Detection of listening sockets and nftables DNAT and redirect rules.
- Ephemeral port range awareness.
- Manual port exclusions.
- IPv4 and IPv6 address linking.
- Adoption of existing port mappings.
- Conflict detection and mapping verification.
- Host identity verification.
- Registry and configuration backup, export, and import with `--dry-run` validation.
- Command-specific help, JSON reports, and `--version`.
- An installation script that preserves existing configuration and registry data.

### Compatibility

Registry schema 1 supports older registries without a `schema_version` field
and machine records without `aliases`.

[Unreleased]: https://github.com/aeternull/re.port/compare/v0.3.1...main
[0.3.1]: https://github.com/aeternull/re.port/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/aeternull/re.port/releases/tag/v0.3.0
[0.2.0]: https://github.com/aeternull/re.port/releases/tag/v0.2.0
[0.1.0]: https://github.com/aeternull/re.port/releases/tag/v0.1.0
