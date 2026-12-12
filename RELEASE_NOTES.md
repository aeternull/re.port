# re.port v0.1.0

The first public release of re.port gives Linux hosts a persistent record of
which external port belongs to each service. Ask for the same machine and
internal port again and you'll get the same assignment, even after a reboot.

I started with a small script for the Incus containers on my VPS and home
server. These days, re.port checks what the host is already using before
picking a port. It works independently of the tools you use to run your
services and leaves forwarding and firewall rules in your hands.

## Highlights

- Allocate single ports or contiguous ranges. Reserve a block for a machine
  or exclude ports you want to manage separately.
- Bring existing forwards into the registry with `adopt`. Link a machine's
  IPv4 and IPv6 addresses so both share the same assignments.
- Compare assignments with listening sockets, nftables DNAT and redirect
  rules, exclusions and the kernel's ephemeral range. Use `check --json` in
  scripts and inspect `potential_conflicts`.
- Back up the registry and effective configuration together. Preview a
  restore with `import FILE --dry-run`.

## Getting started

On the Linux host, install Python 3.8 or newer, iproute2 and nftables. The
installer also needs Bash and coreutils. Extract the release source archive
and run the following commands from its root directory.

```sh
sudo ./install.sh
re.port --version
sudo re.port info
sudo re.port scan
```

For a new service, try `sudo re.port allocate 192.0.2.10 22` with your own
machine's IP. If the service already has an external port, use `adopt`
instead. See the [README](https://github.com/aeternull/re.port/blob/v0.1.0/README.md)
for examples and recovery instructions.

## Upgrading from a development copy

Back up your current registry and configuration before installing. The
installer keeps existing files. Registry schema 1 remains in use, including
support for older registries without a version field or address aliases.
Validation now rejects duplicate JSON keys and incorrectly typed fields.

Use full option names in scripts. The CLI rejects misplaced arguments that
earlier copies could silently ignore. Use `reserve IP --size N` to specify a
block size.

## Known limitations

- An external port number is shared across protocols and address families.
  A reservation coordinates re.port users but cannot stop other processes
  from binding the port.
- A scan reflects the visible ruleset at that moment. Complex NAT expressions
  may stop a scan. A matching rule alone cannot confirm service reachability.
- `adopt` skips live network checks. Run `check` afterwards. An adopted
  ephemeral port can prevent a later import.
- Import attempts to roll back a failed registry replacement. A crash between
  the two file replacements can still leave the files out of sync. Keep the
  automatic backup until you've verified the result.
