# re.port v0.2.0

**The command stays `re.port`. The default storage paths change.** The
installer moves existing data to the new locations without rewriting JSON.
Registry schema 1 remains unchanged.

| File | Previous path | New path |
| --- | --- | --- |
| Configuration | `/etc/re.port/config.json` | `/etc/re_port/re_port_config.json` |
| Registry | `/var/lib/re.port/registry.json` | `/var/lib/re_port/re_port_registry.json` |

The registry lock, backups and other files move with their directories.
Ownership and permissions are preserved. If you run the source directly,
use `re_port.py`. The configuration template is now `re_port_config.json`.

## Upgrading

1. Pause scheduled commands and let running commands finish. Run
   `sudo re.port backup` with the old CLI and keep a copy outside the data directory.
2. Run `sudo ./install.sh` from the v0.2.0 source directory.
3. Update scripts that specify the previous paths. Run `sudo re.port info`
   and `sudo re.port check` before resuming scheduled commands.

If the lock is busy, retry when the CLI is idle. If both old and new
directories exist, the installer stops. Back up and compare both trees
before resolving the conflict. After an interruption, leave staging entries
and markers in place and rerun the installer.

## Compatibility and recovery

Migration requires a C library exposing Linux `renameat2` and filesystems
supporting atomic exchange and no-replace operations. The installer probes
both locations before moving legacy data.

Keep the small files at the former directory paths. They prevent old clients
from recreating a separate registry. There is no automatic downgrade.
See the [upgrade and rollback guide](https://github.com/aeternull/re.port/blob/v0.2.0/README.md#upgrading-from-v010)
before reverting.

## Verification

A live VPS migration from a pre-release build using schema 1 preserved all
five machines and twelve port mappings, along with the configuration,
registry, backups and lock file. The post-upgrade check found no conflicts.

[Compare v0.1.0 with v0.2.0](https://github.com/aeternull/re.port/compare/v0.1.0...v0.2.0)
