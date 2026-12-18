#!/usr/bin/env python3
import argparse
from contextlib import contextmanager, ExitStack, suppress
import fcntl
import ipaddress
import json
import math
import os
from pathlib import Path
import subprocess
import socket
import sys
import tempfile

VERSION = '0.3.0'
SCHEMA_VERSION = 1

DEFAULT_REGISTRY = Path('/var/lib/re-port/re_port_registry.json')
DEFAULT_CONFIG = Path('/etc/re-port/re_port_config.json')
PORT_MIN = 10000
PORT_MAX = 65535
BLOCK_SIZE = 512
COMMAND_TIMEOUT = 10


def interval(value):
    parts = str(value).split('-')
    if len(parts) not in (1, 2):
        raise ValueError('Invalid port or range')
    a, b = int(parts[0]), int(parts[-1])
    if not 1 <= a <= b <= 65535:
        raise ValueError('Invalid port or range')
    return a, b


def ports(a, b):
    return set(range(a, b + 1))


def run_tool(tool, *args):
    try:
        result = subprocess.run([tool, *args], capture_output=True, text=True,
                                check=True, timeout=COMMAND_TIMEOUT)
    except FileNotFoundError as exc:
        package = 'nftables' if tool == 'nft' else 'iproute2'
        raise ValueError(f'{tool} not found. Install {package} and check PATH') from exc
    except PermissionError as exc:
        raise ValueError(f'{tool}: permission denied when starting command') from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'{tool} timed out after {COMMAND_TIMEOUT} seconds') from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or '').strip() or 'no diagnostic output'
        raise ValueError(f'{tool} exited with status {exc.returncode}: {detail}') from exc
    # ss may exit successfully after failing to read part of the socket table.
    if tool == 'ss' and result.stderr.strip():
        raise ValueError(f'ss reported a possible incomplete scan: {result.stderr.strip()}')
    return result.stdout


def tool_json(tool, *args):
    output = run_tool(tool, *args)
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise ValueError(f'{tool}: invalid JSON output: {exc}') from exc


def socket_ports():
    output = run_tool('ss', '-H', '-l', '-n', '-t', '-u')
    used = set()
    for number, line in enumerate(output.splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if (len(fields) < 6 or fields[0] not in ('tcp', 'udp')
                or not fields[2].isdecimal() or not fields[3].isdecimal()):
            raise ValueError(f'ss: unrecognized socket record on line {number}')
        address, _, port = fields[4].rpartition(':')
        if not address or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise ValueError(f'ss: invalid local endpoint on line {number}')
        used.add(int(port))
    return used


def nft_targets(document):
    result = {}
    def expand(value):
        if type(value) is int and 1 <= value <= 65535:
            return {value}
        if isinstance(value, dict) and 'range' in value:
            a, b = value['range']
            if type(a) is int and type(b) is int and 1 <= a <= b <= 65535:
                return ports(a, b)
        if isinstance(value, dict) and 'set' in value:
            return set().union(*(expand(v) for v in value['set']))
        raise ValueError(f'Unsupported NAT port expression: {value!r}')
    for item in document['nftables']:
        expr = item.get('rule', {}).get('expr', [])
        if not any('dnat' in e or 'redirect' in e for e in expr):
            continue
        matches = []
        for e in expr:
            m = e.get('match', {})
            payload = m.get('left', {}).get('payload', {})
            if payload.get('field') == 'dport':
                if m.get('op') not in ('==', 'in'):
                    raise ValueError('Unsupported NAT destination port operator')
                matches.append(expand(m['right']))
        if not matches:
            raise ValueError('NAT rule without explicit destination ports; manual review required')
        for port in set.intersection(*matches):
            targets = result.setdefault(port, set())
            for e in expr:
                if 'redirect' in e:
                    targets.add(None)
                if 'dnat' in e:
                    d = e['dnat']
                    try:
                        addr = str(ipaddress.ip_address(d['addr']))
                        target = d.get('port', port)
                        if type(target) is not int or not 1 <= target <= 65535:
                            raise ValueError('Unsupported target port')
                        targets.add((addr, target))
                    except (ValueError, KeyError, TypeError):
                        targets.add(None)
    return result


def nft_ports(document):
    return set(nft_targets(document))


def nat_targets():
    document = tool_json('nft', '-j', 'list', 'ruleset')
    if not isinstance(document, dict) or not isinstance(document.get('nftables'), list):
        raise ValueError('nft: expected a JSON ruleset with an nftables array')
    return nft_targets(document)


def nat_ports():
    return set(nat_targets())


def machine_addresses(ip, machine):
    return {ip, *machine.get('aliases', [])}


def resolve_machine(data, ip):
    return next((owner for owner, m in data['machines'].items()
                 if ip in machine_addresses(owner, m)), ip)


def link_address(data, ip, alias):
    ip = resolve_machine(data, ip)
    if ip not in data['machines']:
        raise ValueError('Unknown machine')
    if ipaddress.ip_address(ip).version == ipaddress.ip_address(alias).version:
        raise ValueError('Alias must use the other IP family')
    if resolve_machine(data, alias) != alias or alias in data['machines']:
        if alias in machine_addresses(ip, data['machines'][ip]):
            return
        raise ValueError('Address already belongs to a machine')
    data['machines'][ip].setdefault('aliases', []).append(alias)
    validate_registry(data)


def check_registry(data, sockets, targets, excluded, ephemeral):
    expected = {external: {(addr, int(internal)) for addr in machine_addresses(ip, machine)}
                for ip, machine in data['machines'].items()
                for internal, external in machine['mappings'].items()}
    blocked = global_blocked(data)
    conflicts = blocked & (sockets | excluded | ephemeral)
    for port in blocked & targets.keys():
        if port not in expected or not targets[port] <= expected[port]:
            conflicts.add(port)
    return {'potential_conflicts': sorted(conflicts),
            'matched': sorted((expected.keys() & targets.keys()) - conflicts),
            'unused': sorted(expected.keys() - targets.keys() - conflicts)}


def ephemeral_ports():
    a, b = map(int, Path('/proc/sys/net/ipv4/ip_local_port_range').read_text().split())
    reserved = set()
    for item in Path('/proc/sys/net/ipv4/ip_local_reserved_ports').read_text().strip().split(','):
        if item:
            reserved.update(ports(*interval(item)))
    return ports(a, b) - reserved


def compact(values):
    values = sorted(set(values))
    if not values:
        return '-'
    return ', '.join(str(a) if a == b else f'{a}-{b}'
                     for a,b in runs(values[0], values[-1], set(range(values[0], values[-1]+1))-set(values)))


def print_registry(data):
    print('HOST: ' + data['host']['hostname'])
    print(f'{"MACHINE":<40} {"INTERNAL":<15} EXTERNAL')
    for ip, m in data['machines'].items():
        if m.get('aliases'):
            print(f"{ip} aliases: {', '.join(m['aliases'])}")
        groups = []
        for a,b in sorted((int(k),v) for k,v in m['mappings'].items()):
            if groups and a == groups[-1][1]+1 and b == groups[-1][3]+1:
                groups[-1][1], groups[-1][3] = a,b
            else:
                groups.append([a,a,b,b])
        for a,b,c,d in groups:
            print(f'{ip:<40} {compact(range(a,b+1)):<15} {compact(range(c,d+1))}')
        for a,b in m['blocks']:
            print(f'{ip:<40} {"reserved":<15} {a}-{b}')
    print('Registry exclusions: ' + ', '.join(map(str,data['excluded'])))


def occupied():
    return socket_ports() | nat_ports()


def host_identity():
    interfaces = tool_json('ip', '-j', 'address', 'show', 'scope', 'global')
    if not isinstance(interfaces, list) or not all(isinstance(i, dict) for i in interfaces):
        raise ValueError('ip: expected a JSON array of interfaces')
    addresses = sorted({str(ipaddress.ip_address(a['local']))
                        for interface in interfaces
                        for a in interface.get('addr_info', [])
                        if a.get('scope') == 'global' and 'temporary' not in a.get('flags', [])
                        and not a.get('temporary', False)})
    machine_id = Path('/etc/machine-id')
    return {'hostname': socket.gethostname(),
            'machine_id': machine_id.read_text().strip() if machine_id.exists() else None,
            'addresses': addresses}


def verify_host(data, current, accept=False):
    previous = data.get('host')
    if previous is None and not data.get('machines'):
        data['host'] = current
        return
    if previous is not None and all(k in previous and previous[k] == v for k, v in current.items()):
        return
    print('Warning: host identity or IP addresses changed (or not recorded).', file=sys.stderr)
    print('Previous: ' + json.dumps(previous), file=sys.stderr)
    print('Current:  ' + json.dumps(current), file=sys.stderr)
    if not accept:
        raise ValueError('Registry unchanged. Review the differences and use --accept-host-change to confirm.')
    data['host'] = {**(previous or {}), **current}


def runs(lo, hi, blocked):
    start = lo
    for p in range(lo, hi + 1):
        if p in blocked:
            if start < p:
                yield start, p - 1
            start = p + 1
    if start <= hi:
        yield start, hi


def best_fit(bounds, size, blocked):
    free = [r for lo, hi in bounds for r in runs(lo, hi, blocked)]
    candidates = [r for r in free if r[1] - r[0] + 1 >= size]
    if not candidates:
        largest = max((b-a+1 for a,b in free), default=0)
        total = sum(b-a+1 for a,b in free)
        raise ValueError(f'Requested: {size}; largest contiguous block: {largest}; total available: {total}')
    return min(candidates, key=lambda r: (r[1]-r[0], r[0]))[0]


def global_blocked(data):
    blocked = set()
    for m in data['machines'].values():
        blocked.update(m['mappings'].values())
        for lo, hi in m['blocks']:
            blocked.update(ports(lo, hi))
    return blocked


def allocate(data, ip, a, b, used, excluded, bounds):
    machine = data['machines'].setdefault(ip, {'blocks': [], 'mappings': {}})
    mapping = machine['mappings']
    requested = list(range(a, b + 1))
    known = [(p, mapping[str(p)]) for p in requested if str(p) in mapping]
    if known:
        start = known[0][1] - (known[0][0] - a)
        if any(v != start + p - a for p,v in known):
            raise ValueError('Existing mappings are not contiguous')
        if len(known) != len(requested):
            raise ValueError('Partial overlap; release or request unmapped ports separately')
        if ports(start, start+b-a) & (used | excluded):
            print('Warning: existing mapping overlaps a live socket, NAT rule or exclusion', file=sys.stderr)
        return start
    size = b-a+1
    own = [(max(lo,bounds[0]), min(hi,bounds[1])) for lo,hi in machine['blocks']]
    try:
        start = best_fit(own, size, used | excluded | set(mapping.values()))
    except ValueError:
        start = best_fit([bounds], size, used | excluded | global_blocked(data))
    mapping.update({str(p): start+p-a for p in requested})
    return start


def adopt(data, ip, a, b, x, y, excluded, ephemeral, bounds):
    if b-a != y-x:
        raise ValueError('Internal and external ranges must have equal length')
    requested = dict(zip(map(str, range(a,b+1)), range(x,y+1)))
    target = data['machines'].get(ip, {'blocks': [], 'mappings': {}})
    for key, value in requested.items():
        if key in target['mappings'] and target['mappings'][key] != value:
            raise ValueError(f'Internal port {key} already has a different mapping')
    external = ports(x,y)
    for owner, machine in data['machines'].items():
        for key, value in machine['mappings'].items():
            if value in external and not (owner == ip and requested.get(key) == value):
                raise ValueError(f'External port {value} already allocated to {owner}:{key}')
        if owner != ip and any(external & ports(lo,hi) for lo,hi in machine['blocks']):
            raise ValueError('External range overlaps another machine reservation')
    if external & excluded:
        raise ValueError('External range overlaps an explicit exclusion')
    if external & ephemeral:
        print('Warning: adopted ports overlap ephemeral range: ' + compact(external & ephemeral), file=sys.stderr)
    if x < bounds[0] or y > bounds[1]:
        print('Warning: adopted ports outside automatic allocation bounds', file=sys.stderr)
    data['machines'].setdefault(ip, target)['mappings'].update(requested)


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def staged_file(path, content):
    try:
        previous = path.stat()
    except FileNotFoundError:
        previous = None
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
            f.flush()
            if previous is not None:
                current = os.fstat(fd)
                if (current.st_uid, current.st_gid) != (previous.st_uid, previous.st_gid):
                    os.fchown(fd, previous.st_uid, previous.st_gid)
                os.fchmod(fd, previous.st_mode & 0o777)
            os.fsync(fd)
        yield tmp
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp)


def json_bytes(data):
    return (json.dumps(data, indent=2) + '\n').encode('utf-8')


def save(path, data):
    with staged_file(path, json_bytes(data)) as tmp:
        os.replace(tmp, path)
        sync_directory(path.parent)


def save_import(path, data, config_path, cfg):
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        # Prepare recovery before replacing anything, even on a nearly full disk.
        restore = None
        if config_path.exists():
            restore = stack.enter_context(staged_file(config_path, config_path.read_bytes()))
        config_tmp = stack.enter_context(staged_file(config_path, json_bytes(cfg)))
        registry_tmp = stack.enter_context(staged_file(path, json_bytes(data)))
        os.replace(config_tmp, config_path)
        try:
            sync_directory(config_path.parent)
            os.replace(registry_tmp, path)
        except OSError as failure:
            try:
                if restore is None:
                    config_path.unlink()
                else:
                    os.replace(restore, config_path)
                sync_directory(config_path.parent)
            except OSError as rollback:
                raise OSError(f'{failure}. Config rollback failed: {rollback}. Check the backup') from rollback
            raise
        # Both files are now installed. Reverting only config would split the pair.
        try:
            sync_directory(path.parent)
        except OSError as exc:
            raise OSError(f'Both files replaced but registry directory sync failed: {exc}') from exc


def read_json(path):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate key {key!r}')
            result[key] = value
        return result

    def invalid_number(value):
        raise ValueError(f'Invalid JSON number {value}')

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            invalid_number(value)
        return number

    try:
        return json.loads(path.read_text(), object_pairs_hook=unique_keys,
                          parse_constant=invalid_number, parse_float=finite_float)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'{path}: {exc}') from exc


def require_type(value, expected, field):
    if type(value) is not expected:
        raise ValueError(f'{field}: expected {expected.__name__}')
    return value


def validate_schema(data, name):
    require_type(data, dict, name)
    # Registries predating schema_version always use the original format.
    version = data.get('schema_version', 1 if name == 'registry' else None)
    if type(version) is not int or version != SCHEMA_VERSION:
        raise ValueError(f'{name}.schema_version: expected {SCHEMA_VERSION}')


def validate_exclusions(values, field):
    for index, item in enumerate(require_type(values, list, field)):
        try:
            interval(item)
        except ValueError as exc:
            raise ValueError(f'{field}[{index}]: invalid port or range') from exc


def validate_host(host):
    if host is None:
        return
    require_type(host, dict, 'registry.host')
    if 'hostname' in host:
        require_type(host['hostname'], str, 'registry.host.hostname')
    if host.get('machine_id') is not None:
        require_type(host['machine_id'], str, 'registry.host.machine_id')
    field = 'registry.host.addresses'
    for index, addr in enumerate(require_type(host.get('addresses', []), list, field)):
        try:
            ipaddress.ip_address(require_type(addr, str, field))
        except ValueError as exc:
            raise ValueError(f'{field}[{index}]: invalid IP address') from exc


def canonical_address(value, field):
    try:
        addr = ipaddress.ip_address(require_type(value, str, field))
    except ValueError as exc:
        raise ValueError(f'{field}: invalid IP address') from exc
    if str(addr) != value:
        raise ValueError(f'{field}: noncanonical IP address')
    return addr


def validate_registry(data):
    validate_schema(data, 'registry')
    validate_host(data.get('host'))
    validate_exclusions(data.get('excluded'), 'registry.excluded')
    machines = require_type(data.get('machines'), dict, 'registry.machines')
    seen, blocks = {}, {}
    addresses = set(machines)
    for ip, m in machines.items():
        field = f'registry.machines[{ip!r}]'
        primary = canonical_address(ip, field)
        require_type(m, dict, field)
        aliases = require_type(m.get('aliases', []), list, field + '.aliases')
        if len(aliases) > 1:
            raise ValueError(f'{field}.aliases: expected at most one alias')
        for alias in aliases:
            addr = canonical_address(alias, field + '.aliases[0]')
            if alias in addresses or addr.version == primary.version:
                raise ValueError(f'{field}.aliases: duplicate address or same IP family')
            addresses.add(alias)
        for index, block in enumerate(require_type(m.get('blocks'), list, field + '.blocks')):
            label = f'{field}.blocks[{index}]'
            if (not isinstance(block, list) or len(block) != 2
                    or any(type(p) is not int for p in block)
                    or not 1 <= block[0] <= block[1] <= 65535):
                raise ValueError(f'{label}: expected [start, end] within 1-65535')
            for port in range(block[0], block[1] + 1):
                if port in blocks:
                    raise ValueError(f'{label}: overlapping reservation at {port}')
                blocks[port] = ip
        mappings = require_type(m.get('mappings'), dict, field + '.mappings')
        for k, v in mappings.items():
            label = f'{field}.mappings[{k!r}]'
            if (not isinstance(k, str) or not 1 <= len(k) <= 5 or not k.isascii()
                    or not k.isdecimal() or k.startswith('0') or int(k) > 65535
                    or type(v) is not int or not 1 <= v <= 65535 or v in seen):
                raise ValueError(f'{label}: invalid or duplicate mapping')
            seen[v] = ip
    for port, ip in seen.items():
        if port in blocks and blocks[port] != ip:
            raise ValueError(f'registry.machines[{ip!r}].mappings: port {port} reserved by another machine')
    data['schema_version'] = SCHEMA_VERSION


def validate_config(cfg):
    require_type(cfg, dict, 'config')
    lo = require_type(cfg.get('port_min', PORT_MIN), int, 'config.port_min')
    hi = require_type(cfg.get('port_max', PORT_MAX), int, 'config.port_max')
    size = require_type(cfg.get('block_size', BLOCK_SIZE), int, 'config.block_size')
    if not 1025 <= lo <= hi <= 65535:
        raise ValueError('config: expected 1025 <= port_min <= port_max <= 65535')
    if not 1 <= size <= 65535:
        raise ValueError('config.block_size: expected 1-65535')
    validate_exclusions(cfg.get('excluded_ports', []), 'config.excluded_ports')
    return lo, hi


def bundle(data, cfg):
    effective = {'port_min': PORT_MIN, 'port_max': PORT_MAX,
                 'block_size': BLOCK_SIZE, 'excluded_ports': []}
    effective.update(cfg)
    return {'schema_version': SCHEMA_VERSION, 'config': effective, 'registry': data}


def backup(path, data, cfg):
    from datetime import datetime, timezone
    directory = path.parent / 'backups'
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError(f'Unexpected backup directory link: {directory}')
    sync_directory(directory.parent)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    content = json_bytes(bundle(data, cfg))
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
            for index in range(1000):
                suffix = f'-{index}' if index else ''
                dest = directory / f'{stamp}{suffix}.json'
                try:
                    os.link(tmp, dest)
                except FileExistsError:
                    continue
                sync_directory(directory)
                return dest
            raise FileExistsError(f'No unused backup name for {stamp}')
        finally:
            tmp.unlink(missing_ok=True)


def retirement_marker(target, old, origin, inode):
    if old == 're.port' and origin == 'chain':
        return f're.port data moved to {target.with_name("re_port")} (inode {inode})\n'.encode()
    moved = old == origin or (origin == 'chain' and old == 're_port')
    action = 'data moved' if moved else 'name reserved'
    return f'{old} {action} for {target} (inode {inode})\n'.encode()


def installed_origin(target):
    inode = target.lstat().st_ino
    if target.is_symlink() or not target.is_dir():
        raise ValueError(f'Unexpected directory at {target}')
    markers = {}
    for old in ('re.port', 're_port'):
        marker = target.with_name(old)
        if marker.is_symlink() or not marker.is_file():
            raise ValueError(f'Expected retirement marker at {marker}')
        markers[old] = marker.read_bytes()
    for origin in ('fresh', 're.port', 're_port', 'chain'):
        if all(data == retirement_marker(target, old, origin, inode)
               for old, data in markers.items()):
            return origin
    raise ValueError(f'Unverified retirement markers for {target}')


def check_installation(path, config_path, lock_path=None, requested=()):
    """Validate managed storage and report whether the lock must already exist."""
    # Match both the caller's spelling and the resolved storage paths. Marker
    # contents use the original installation names, even on a symlinked /var.
    defaults = (DEFAULT_REGISTRY.parent, DEFAULT_CONFIG.parent)
    try:
        canonical = tuple(root.parent.resolve() / root.name for root in defaults)
        resolved = tuple(root.resolve() for root in canonical)
    except RuntimeError as exc:
        raise ValueError(f'Cannot resolve system storage: {exc}') from exc
    if lock_path is None:
        requested = (path, config_path)
        path, config_path, lock_path = storage_paths(*requested)
    selected_paths = (*requested, path, config_path, lock_path)
    managed = False
    for root in set(defaults + canonical + resolved):
        for selected in selected_paths:
            if selected == root:
                raise ValueError(f'Expected a file below {root}')
            if root.parent in selected.parents:
                first = selected.relative_to(root.parent).parts[0]
                if first in ('re.port', 're_port', '.re-port-install', '.re_port_migration',
                             '.re-port-migration') or first.startswith('.re-port-new.'):
                    raise ValueError(f'Retired or reserved path {selected}. Check install.sh')
                if first == root.name:
                    managed = True
    if not managed:
        return False
    try:
        if os.path.lexists(defaults[0].with_name('.re-port-install')):
            raise ValueError('Pending installation')
        for root in defaults:
            for name in ('.re_port_migration', '.re-port-migration'):
                if os.path.lexists(root.with_name(name)):
                    raise ValueError('Pending migration')
            installed_origin(root)
        default_lock = Path(str(DEFAULT_REGISTRY) + '.lock')
        for entry in (DEFAULT_CONFIG, DEFAULT_REGISTRY, default_lock):
            if entry.is_symlink():
                raise ValueError(f'Unexpected link at {entry}')
        if not default_lock.is_file():
            raise ValueError(f'Missing or invalid registry lock at {default_lock}')
        canonical_lock = canonical[0] / default_lock.name
        if canonical_lock in (path, config_path):
            raise ValueError('The default registry lock cannot be used as data')
        if path == canonical[0] / DEFAULT_REGISTRY.name and lock_path != canonical_lock:
            raise ValueError('Unexpected system registry lock path')
        return lock_path == canonical_lock
    except (OSError, ValueError) as exc:
        raise ValueError(f'Unverified default storage. Check paths and run install.sh: {exc}') from exc


def storage_paths(registry, config):
    try:
        path = registry.expanduser().resolve()
        config_path = config.expanduser().resolve()
        lock_path = Path(str(path) + '.lock').resolve()
    except RuntimeError as exc:
        raise ValueError(f'Cannot resolve storage paths: {exc}') from exc

    # Compare resolved names even for missing files, and inodes for hard links.
    seen = {}
    for label, candidate in [('Registry', path), ('Config', config_path), ('Lock', lock_path)]:
        if candidate in seen:
            raise ValueError(f'{seen[candidate]} and {label} paths must differ: {candidate}')
        seen[candidate] = label
        try:
            stat = candidate.stat()
        except FileNotFoundError:
            continue
        key = (stat.st_dev, stat.st_ino)
        if key in seen:
            raise ValueError(f'{seen[key]} and {label} paths must differ: {candidate}')
        seen[key] = label
    return path, config_path, lock_path


def port_argument(value):
    try:
        interval(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('expected PORT or START-END within 1-65535') from exc
    return value


def block_size(value):
    size = int(value)
    if not 1 <= size <= 65535:
        raise argparse.ArgumentTypeError('expected a size within 1-65535')
    return size


def build_parser():
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False,
                                     argument_default=argparse.SUPPRESS)
    common.add_argument('--registry', type=Path, metavar='FILE',
                        help=f'registry file (default {DEFAULT_REGISTRY})')
    common.add_argument('--config', type=Path, metavar='FILE',
                        help=f'configuration file (default {DEFAULT_CONFIG})')
    common.add_argument('--accept-host-change', action='store_true',
                        help='accept a changed host identity for this operation')
    parser = argparse.ArgumentParser(
        prog='re.port', parents=[common], allow_abbrev=False,
        description='Allocate persistent ports on Linux without changing network rules.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Examples\n  re.port allocate 192.0.2.1 22\n  re.port check --json'
               '\n  re.port import backup.json --dry-run\n\nRun re.port COMMAND --help for details.')
    parser.add_argument('--version', action='version', version=f're.port {VERSION}')
    commands = parser.add_subparsers(dest='command', title='commands', metavar='COMMAND',
                                    required=True)
    specs = {
        'allocate': ('Allocate external ports for a machine.', '192.0.2.1 8000-8003'),
        'reserve': ('Reserve a contiguous external block for a machine.', '192.0.2.1 --size 64'),
        'release': ('Remove mappings by internal port.', '192.0.2.1 22'),
        'unreserve': ('Remove an exact reservation with no allocations.', '192.0.2.1 10000-10063'),
        'adopt': ('Record an existing mapping with equal-length ranges.', '192.0.2.1 22 10000'),
        'link': ('Link an IPv4 and IPv6 address to one machine.', '192.0.2.1 2001:db8::1'),
        'exclude': ('Exclude external ports from allocation.', '15000-15100'),
        'list': ('Show machines, mappings and reservations.', '--json'),
        'scan': ('Report host port usage, exclusions and reservations.', '--json'),
        'check': ('Compare the registry with sockets and NAT rules.', '--json'),
        'info': ('Show versions, paths and registry statistics as JSON.', ''),
        'prune': ('Remove machines with no mappings or reservations.', ''),
        'export': ('Write the registry and effective configuration as JSON.', '> backup.json'),
        'backup': ('Save a timestamped export beside the registry.', ''),
        'import': ('Validate and restore a JSON export after backing up current data.',
                   'backup.json --dry-run'),
    }
    options = {
        '--json': (('list', 'scan', 'check', 'info'), dict(action='store_true'),
                   'show JSON output'),
        '--size': (('reserve',), dict(type=block_size, metavar='N'),
                   'reserve N ports (default from configuration)'),
        '--dry-run': (('import',), dict(action='store_true'),
                      'validate without replacing files or creating a backup'),
    }
    # Accept legacy options before COMMAND as well as on the owning subparser.
    for flag, (_, kwargs, _) in options.items():
        parser.add_argument(flag, default=None, help=argparse.SUPPRESS, **kwargs)
    for name, (description, example) in specs.items():
        sub = commands.add_parser(name, parents=[common], help=description,
                                  description=description, allow_abbrev=False,
                                  epilog=f'Example: re.port {name} {example}'.rstrip())
        for flag, (owners, kwargs, help_text) in options.items():
            if name in owners:
                sub.add_argument(flag, default=argparse.SUPPRESS, help=help_text, **kwargs)
        interactive = name in ('allocate', 'reserve', 'release', 'unreserve')
        optional = {'nargs': '?'} if interactive else {}
        prompt = ' (prompt if omitted)' if interactive else ''
        if interactive or name in ('adopt', 'link'):
            sub.add_argument('ip', metavar='IP', type=ipaddress.ip_address,
                             help='machine IPv4 or IPv6 address' + prompt, **optional)
        if name in ('allocate', 'release', 'unreserve', 'adopt', 'exclude'):
            kind = 'external' if name in ('unreserve', 'exclude') else 'internal'
            sub.add_argument('ports', metavar='PORTS', type=port_argument,
                             help=f'{kind} port or inclusive START-END range' + prompt, **optional)
        if name == 'adopt':
            sub.add_argument('external', metavar='EXTERNAL', type=port_argument,
                             help='external port or inclusive START-END range')
        elif name == 'link':
            sub.add_argument('alias', metavar='ALIAS', type=ipaddress.ip_address,
                             help='address from the other IP family')
        elif name == 'import':
            sub.add_argument('source', metavar='FILE', type=Path, help='JSON export or backup')
    return parser, options


def main():
    parser, options = build_parser()
    if len(sys.argv) == 1:
        parser.print_help()
        return
    args, extra = parser.parse_known_args(namespace=argparse.Namespace(
        registry=DEFAULT_REGISTRY, config=DEFAULT_CONFIG,
        accept_host_change=False))
    if extra:
        hint = f'Run re.port {args.command} --help for usage.'
        if args.command == 'reserve' and len(extra) == 1 and extra[0].isdecimal():
            hint = f'Use --size {extra[0]} to specify the block size.'
        parser.error(f"{args.command}: unrecognized arguments: {' '.join(extra)}. {hint}")
    for flag, (owners, _, _) in options.items():
        if getattr(args, flag[2:].replace('-', '_')) is not None and args.command not in owners:
            parser.error(f"{flag} is only supported by {', '.join(owners)}")
    try:
        path, config_path, lock_path = storage_paths(args.registry, args.config)
        requested = (args.registry.expanduser().absolute(), args.config.expanduser().absolute())
        system_lock = check_installation(path, config_path, lock_path, requested)
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = 'r+' if system_lock else 'a'
        with lock_path.open(mode) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            check_installation(path, config_path, lock_path, requested)
            if not os.path.samestat(os.fstat(lock.fileno()), lock_path.stat()):
                raise ValueError('Registry lock changed while waiting')
            cfg = read_json(config_path) if config_path.exists() else {}
            bounds = validate_config(cfg)
            data = read_json(path) if path.exists() else {'machines': {}, 'excluded': []}
            validate_registry(data)
            # Host verification can replace the host record before an import.
            snapshot = data.copy() if args.command in ('backup', 'import') else None
            current = host_identity()
            verify_host(data, current, args.accept_host_change)
            excluded = set()
            for item in data['excluded'] + cfg.get('excluded_ports', []):
                excluded.update(ports(*interval(item)))
            cmd = args.command
            message = None
            ephemeral = ephemeral_ports() if cmd in ('scan','check','allocate','reserve') else set()
            if cmd == 'export':
                print(json.dumps(bundle(data, cfg), indent=2))
                return
            elif cmd == 'backup':
                print(backup(path, snapshot, cfg))
                return
            elif cmd == 'info':
                machines = data['machines']
                print(json.dumps({
                    'version': VERSION, 'schema_version': SCHEMA_VERSION,
                    'registry': str(path), 'config': str(config_path),
                    'config_exists': config_path.exists(), 'host': data['host'],
                    'machines': len(machines),
                    'allocated': sum(len(m['mappings']) for m in machines.values()),
                    'reserved_blocks': sum(len(m['blocks']) for m in machines.values()),
                }, indent=2))
                return
            elif cmd == 'prune':
                empty = [ip for ip,m in data['machines'].items() if not m['blocks'] and not m['mappings']]
                for ip in empty:
                    del data['machines'][ip]
                message = f'Removed {len(empty)} empty machine records'
            elif cmd == 'import':
                incoming = read_json(args.source)
                validate_schema(incoming, 'export')
                new, new_cfg = incoming.get('registry'), incoming.get('config')
                validate_registry(new)
                validate_config(new_cfg)
                verify_host(new, current, args.accept_host_change)
                exclusions = set().union(*(ports(*interval(i)) for i in new['excluded'] + new_cfg.get('excluded_ports', [])))
                conflicts = check_registry(new, socket_ports(), nat_targets(), exclusions, ephemeral_ports())['potential_conflicts']
                if conflicts:
                    raise ValueError('Import conflicts (including existing forwards): ' + compact(conflicts))
                if args.dry_run:
                    print('Import validation passed; no data files changed')
                    return
                print('Backup: ' + str(backup(path, snapshot, cfg)), flush=True)
                save_import(path, new, config_path, new_cfg)
                print('Import completed')
                return
            elif cmd == 'list':
                print(json.dumps(data, indent=2)) if args.json else print_registry(data)
                return
            elif cmd == 'link':
                link_address(data, str(args.ip), str(args.alias))
                message = 'Address linked'
            elif cmd == 'exclude':
                a,b = interval(args.ports)
                if ports(a,b) & global_blocked(data):
                    raise ValueError('Exclusion overlaps existing allocation or reservation')
                data['excluded'].append(args.ports)
            elif cmd in ('scan','check'):
                sockets, targets = socket_ports(), nat_targets()
                dnat = set(targets)
                if cmd == 'scan':
                    report = {"sockets": sorted(sockets), "dnat": sorted(dnat),
                                      "ephemeral": sorted(ephemeral),
                                      "excluded": sorted(excluded),
                                      "allocated": sorted({v for m in data["machines"].values() for v in m["mappings"].values()}),
                                      "reserved": sorted({tuple(b) for m in data["machines"].values() for b in m["blocks"]})}
                    if args.json:
                        print(json.dumps(report, indent=2))
                    else:
                        for key, values in report.items():
                            print(f"{key}: " + (", ".join(f"{a}-{b}" for a,b in values) if key == "reserved" else compact(values)))
                else:
                    report = check_registry(data, sockets, targets, excluded, ephemeral)
                    if args.json:
                        print(json.dumps(report, indent=2))
                    else:
                        print('Matched: ' + compact(report['matched']))
                        print('Unused: ' + compact(report['unused']))
                        print('Potential conflicts: ' + compact(report['potential_conflicts']))
                return
            else:
                ip = str(args.ip or ipaddress.ip_address(input('Machine IP: ')))
                ip = resolve_machine(data, ip)
                m = data['machines'].setdefault(ip, {'blocks': [], 'mappings': {}})
                if cmd == 'reserve':
                    size = args.size if args.size is not None else cfg.get('block_size', BLOCK_SIZE)
                    start = best_fit([bounds], size, occupied() | excluded | ephemeral | global_blocked(data))
                    m['blocks'].append([start,start+size-1])
                    message = f'Reserved: {start}-{start+size-1}'
                else:
                    a,b = interval(args.ports or input('Port or range: '))
                    if cmd == 'allocate':
                        targets = nat_targets()
                        own = {v for k,v in m['mappings'].items()
                               if v in targets and targets[v] <= {(addr, int(k)) for addr in machine_addresses(ip, m)}}
                        start = allocate(data,ip,a,b,socket_ports() | (set(targets) - own),excluded | ephemeral,bounds)
                        message = f'External port(s): {start}' + (f'-{start+b-a}' if b != a else '')
                    elif cmd == 'adopt':
                        x,y = interval(args.external)
                        adopt(data,ip,a,b,x,y,excluded,ephemeral_ports(),bounds)
                        message = 'Adopted: ' + compact(range(x,y+1))
                    elif cmd == 'release':
                        if any(str(p) not in m['mappings'] for p in range(a,b+1)):
                            raise ValueError('Not all requested ports are allocated')
                        for p in range(a,b+1):
                            del m['mappings'][str(p)]
                    elif cmd == 'unreserve':
                        if [a,b] not in m['blocks']:
                            raise ValueError('Exact reserved block required')
                        if ports(a,b) & set(m['mappings'].values()):
                            raise ValueError('Block still contains allocations')
                        m['blocks'].remove([a,b])
            save(path, data)
            if message:
                print(message)
    except EOFError:
        parser.exit(1, 'Error: missing interactive input. Supply the IP and ports on the command line.\n')
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as e:
        parser.exit(1,f'Error: {e}\n')


if __name__ == '__main__':
    main()
