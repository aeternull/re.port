# Linux deployment checklist — re.port

Use this checklist on each host. Run the checks in the network namespace
that owns the sockets and forwarding rules. The automated tests use
simulated network data.

## Before installation

- [ ] For releases with [checksums](docs/USER_GUIDE.md#verifying-a-download),
      verify the source and archive before extracting it. Use a fresh directory.
- [ ] Identify the host, the intended registry and any scheduled commands.
      Confirm whether scripts use custom `--config` or `--registry` paths.
- [ ] Check Linux, Python 3.8 or newer, Bash, `dirname`, `ip`, `ss` and `nft`. Confirm that
      the account running re.port can read the ruleset and access its state.
- [ ] For an upgrade, pause scheduled calls and finish interactive sessions.
      Run `sudo re.port backup` with the old CLI. Copy the backup off the host
      and preserve a matching filesystem snapshot of the executable, configuration,
      state, markers and file metadata. Record device and inode numbers for
      both directories and the lock. Include external custom paths.
- [ ] For v0.3.0 check [filesystem support](docs/USER_GUIDE.md#filesystem-requirements-and-rollback)
      before clean installs and upgrades. Review [direct upgrades](docs/USER_GUIDE.md#upgrades-and-uninstallation)
      from v0.1.0 and v0.2.0. Inventory `re.port`, `re_port` and `re-port` under
      both `/etc` and `/var/lib`. Stop on competing trees or unknown markers.
      Never run an older installer against the new layout.

## Install and verify

- [ ] From the root of the trusted source tree, run `sudo ./install.sh`.
      Stop on errors. Keep the lock, markers and staging entries intact.
      For a busy lock, wait for the active command to finish and retry.
- [ ] Run the following checks and compare the version, host identity,
      paths and counts with the expected installation. Expect `re.port 0.3.0`
      and registry schema 1.

```sh
re.port --version
sudo re.port info
sudo re.port list
sudo re.port scan
sudo re.port check --json
```

- [ ] Verify ownership and permissions on the [configuration and registry
      paths](docs/USER_GUIDE.md#configuration-and-registry). After migration,
      compare the lock device and inode, backup contents and assignments with
      the snapshot. Confirm the new defaults in `/etc/re-port/` and
      `/var/lib/re-port/` and check both retired names under each parent.
      Update scripts with explicit paths. Test external paths separately.
- [ ] On interruption preserve `/var/lib/.re-port-install`, all staging
      entries, locks and markers. Follow [recovery instructions](docs/USER_GUIDE.md#interrupted-installation)
      before retrying. Do not repair marker inodes by hand.
- [ ] Investigate unexpected host changes before accepting them. Compare
      the socket, NAT, ephemeral and excluded ports with the host's policy.
- [ ] For existing forwards missing from the registry, confirm each target
      before using [adopt and link](docs/USER_GUIDE.md#bringing-existing-forwards-into-the-registry).
      Run `sudo re.port check --json` again after changes.
- [ ] Review `potential_conflicts` and unexpected `unused` entries even when
      the command exits successfully. Test service reachability separately
      over each address family in use. A match can cover just one family.

## Before resuming automation

- [ ] Run `sudo re.port backup`. Use the printed path in place of
      `backup.json` in `sudo re.port import backup.json --dry-run`.
      Resolve any conflicts before relying on the backup for recovery.
- [ ] Resume scheduled commands only after the results match expectations.
      Keep a protected backup outside the host.
- [ ] If verification fails, pause writes and preserve the current files.
      Consult [recovery](docs/USER_GUIDE.md#backup-and-recovery) and
      [rollback](docs/USER_GUIDE.md#filesystem-requirements-and-rollback)
      before restoring a snapshot.
