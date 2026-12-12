# Changelog

## [Unreleased]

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

[Unreleased]: https://github.com/aeternull/re.port/compare/v0.1.0...main
[0.1.0]: https://github.com/aeternull/re.port/releases/tag/v0.1.0
