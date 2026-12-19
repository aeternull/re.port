# Linux deployment checklist — re.port

Use this checklist on each host. Run the checks in the network namespace
that owns the sockets and forwarding rules. The automated tests use
simulated network data.

## Before installation

- [ ] Verify `re_port-X.Y.Z.tar.gz` against `SHA256SUMS` from a trusted
      [release](docs/USER_GUIDE.md#verifying-a-download). Extract it in a fresh directory.
- [ ] Identify the host, registry, custom `--config`/`--registry` paths and any
      scheduled commands. Check Python 3.8+, Linux, Bash, `dirname`, `ip`, `ss`,
      `nft` and access to the intended network namespace and storage.
- [ ] For an existing installation, stop scheduled calls and finish all active
      invocations. Save `sudo re.port backup` and a protected off-host copy of
      the executable, configuration, registry, lock and backup directory.
- [ ] **No automatic migration.** If the current installation uses older paths,
      follow the [manual transfer procedure](docs/USER_GUIDE.md#upgrades-and-uninstallation)
      before switching. Never install over old paths expecting them to be moved.
- [ ] For an installed clean layout, retain the existing lock file. If a registry
      exists without its lock, stop and investigate; the installer must not
      create a replacement lock for a populated registry.

## Install and verify

- [ ] From the root of the trusted source tree run `sudo ./install.sh`.
      A normal reinstall preserves existing configuration, registry and lock.
      If installation reports an error, investigate before retrying.
- [ ] Check CLI version, host identity, registry path and mapping counts against
      the inventory taken before installation:

```sh
re.port --version
sudo re.port info
sudo re.port list
sudo re.port scan
sudo re.port check --json
```

- [ ] Confirm the active config and registry are below `/etc/re-port/` and
      `/var/lib/re-port/`. Compare assignment content and lock inode against
      the pre-install inventory where applicable. Update scripts using explicit
      old paths. Custom external registries remain independent.
- [ ] Do not delete a currently active registry or its lock. Historical markers
      and paths can be cleaned **only after** the new installed CLI is confirmed
      to work without them and no older processes are running.
- [ ] Investigate host changes, sockets, NAT, ephemeral and excluded ports.
      For known forwards missing from the registry, verify targets before
      [adopting](docs/USER_GUIDE.md#bringing-existing-forwards-into-the-registry).
      Inspect `potential_conflicts` and unexpected `unused` entries. Check
      service reachability separately across the address families in use.

## Before resuming automation

- [ ] Run `sudo re.port backup`. Use the printed path in place of
      `backup.json` in `sudo re.port import backup.json --dry-run`.
      Resolve any conflicts before relying on the backup for recovery.
- [ ] Resume scheduled commands only after the results match expectations.
      Keep a protected backup outside the host.
- [ ] If verification fails, pause writes and preserve the current files.
      Consult [backup and recovery](docs/USER_GUIDE.md#backup-and-recovery)
      and [manual upgrades](docs/USER_GUIDE.md#upgrades-and-uninstallation)
      before restoring saved state.
