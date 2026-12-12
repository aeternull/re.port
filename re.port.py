#!/usr/bin/env python3
import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import socket
import sys
import tempfile

PORT_MIN, PORT_MAX = 10000, 65535
BLOCK_SIZE = 512
EXCLUDED = []  # e.g. [16509, '50000-50100']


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


def socket_ports():
    result = subprocess.run(['ss', '-H', '-l', '-n', '-t', '-u'],
                            capture_output=True, text=True, check=True)
    used = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 5:
            port = fields[4].rsplit(':', 1)[-1]
            if port.isdecimal():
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
    result = subprocess.run(['nft', '-j', 'list', 'ruleset'],
                            capture_output=True, text=True, check=True)
    return nft_targets(json.loads(result.stdout))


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
    result = subprocess.run(['ip', '-j', 'address', 'show', 'scope', 'global'],
                            capture_output=True, text=True, check=True)
    addresses = sorted({str(ipaddress.ip_address(a['local']))
                        for interface in json.loads(result.stdout)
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
    if previous == current:
        return
    print('Warning: host identity or IP addresses changed (or not recorded).', file=sys.stderr)
    print('Previous: ' + json.dumps(previous), file=sys.stderr)
    print('Current:  ' + json.dumps(current), file=sys.stderr)
    if not accept:
        raise ValueError('Registry unchanged. Review the differences and use --accept-host-change to confirm.')
    data['host'] = current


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


def save(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


SCHEMA_VERSION = 1


def validate_registry(data):
    if not isinstance(data, dict) or data.get('schema_version', 1) != 1:
        raise ValueError('Unsupported registry schema')
    seen, blocks = {}, {}
    addresses = set(data['machines'])
    for ip, m in data['machines'].items():
        if str(ipaddress.ip_address(ip)) != ip:
            raise ValueError('Noncanonical machine address')
        aliases = m.get('aliases', [])
        if not isinstance(aliases, list) or len(aliases) > 1:
            raise ValueError('Expected at most one address alias')
        for alias in aliases:
            if (str(ipaddress.ip_address(alias)) != alias or alias in addresses
                    or ipaddress.ip_address(alias).version == ipaddress.ip_address(ip).version):
                raise ValueError('Invalid or duplicate address alias')
            addresses.add(alias)
        for a,b in m['blocks']:
            for port in ports(*interval(f'{a}-{b}')):
                if port in blocks:
                    raise ValueError('Overlapping reserved blocks')
                blocks[port] = ip
        for k,v in m['mappings'].items():
            if str(int(k)) != k or not 1 <= int(k) <= 65535 or type(v) is not int or not 1 <= v <= 65535 or v in seen:
                raise ValueError('Invalid or duplicate mapping')
            seen[v] = ip
    if any(p in blocks and blocks[p] != ip for p,ip in seen.items()):
        raise ValueError('Mapping overlaps another machine reservation')
    for item in data['excluded']:
        interval(item)
    data['schema_version'] = 1


def validate_config(cfg):
    if not isinstance(cfg, dict):
        raise ValueError('Invalid configuration')
    a,b = interval(f"{cfg.get('port_min', PORT_MIN)}-{cfg.get('port_max', PORT_MAX)}")
    if a < 1025 or type(cfg.get('block_size', BLOCK_SIZE)) is not int or not 1 <= cfg.get('block_size', BLOCK_SIZE) <= 65535:
        raise ValueError('Invalid configuration bounds or block size')
    for item in cfg.get('excluded_ports', []):
        interval(item)


def bundle(data, cfg):
    effective = {'port_min': PORT_MIN, 'port_max': PORT_MAX,
                 'block_size': BLOCK_SIZE, 'excluded_ports': []}
    effective.update(cfg)
    return {'schema_version': 1, 'config': effective, 'registry': data}


def backup(path, data, cfg):
    from datetime import datetime, timezone
    directory = path.parent / 'backups'
    directory.mkdir(mode=0o700, exist_ok=True)
    dest = directory / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '.json')
    save(dest, bundle(data, cfg))
    return dest


def main():
    parser = argparse.ArgumentParser(description='Persistent port allocator (Linux)')
    parser.add_argument('command', choices=['allocate','reserve','release','unreserve','list','scan','check','exclude','export','import','backup','info','prune','adopt','link'])
    parser.add_argument('ip', nargs='?')
    parser.add_argument('ports', nargs='?')
    parser.add_argument('external', nargs='?')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--size', type=int)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--registry', type=Path, default=Path('/var/lib/re.port/registry.json'))
    parser.add_argument('--config', type=Path, default=Path('/etc/re.port/config.json'))
    parser.add_argument('--accept-host-change', action='store_true')
    if len(sys.argv) == 1:
        parser.print_help()
        return
    args = parser.parse_args()
    path = args.registry.expanduser().resolve()
    try:
        cfg = json.loads(args.config.read_text()) if args.config.exists() else {}
        validate_config(cfg)
        bounds = interval(f"{cfg.get('port_min', PORT_MIN)}-{cfg.get('port_max', PORT_MAX)}")
        if bounds[0] < 1025:
            raise ValueError('External ports must be above 1024')
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path)+'.lock','a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = json.loads(path.read_text()) if path.exists() else {'machines': {}, 'excluded': []}
            validate_registry(data)
            current = host_identity()
            verify_host(data, current, args.accept_host_change)
            excluded = set()
            for item in data['excluded'] + cfg.get('excluded_ports', []):
                excluded.update(ports(*interval(item)))
            cmd = args.command
            if args.external is not None and cmd != 'adopt':
                raise ValueError('External port argument is only supported for adopt')
            ephemeral = ephemeral_ports() if cmd in ('scan','check','allocate','reserve') else set()
            if args.dry_run and cmd != 'import':
                raise ValueError('--dry-run is only supported for import')
            if cmd == 'export':
                print(json.dumps(bundle(data, cfg), indent=2))
                return
            elif cmd == 'backup':
                print(backup(path, data, cfg))
                return
            elif cmd == 'info':
                print(json.dumps({'registry': str(path), 'config': str(args.config.resolve()), 'config_exists': args.config.exists(), 'schema_version': 1, 'host': data['host'], 'machines': len(data['machines']), 'allocated': sum(len(m['mappings']) for m in data['machines'].values()), 'reserved_blocks': sum(len(m['blocks']) for m in data['machines'].values())}, indent=2))
                return
            elif cmd == 'prune':
                empty = [ip for ip,m in data['machines'].items() if not m['blocks'] and not m['mappings']]
                for ip in empty:
                    del data['machines'][ip]
                print(f'Removed {len(empty)} empty machine records')
            elif cmd == 'import':
                if not args.ip:
                    raise ValueError('Specify backup file')
                incoming = json.loads(Path(args.ip).read_text())
                if incoming.get('schema_version') != 1:
                    raise ValueError('Unsupported export schema')
                new, new_cfg = incoming['registry'], incoming['config']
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
                config_path = args.config.expanduser().resolve()
                if config_path == path:
                    raise ValueError('Config and registry must differ')
                print('Backup: ' + str(backup(path, data, cfg)))
                config_path.parent.mkdir(parents=True, exist_ok=True)
                save(config_path, new_cfg)
                save(path, new)
                print('Import completed')
                return
            elif cmd == 'list':
                print(json.dumps(data, indent=2)) if args.json else print_registry(data)
            elif cmd == 'link':
                link_address(data, str(ipaddress.ip_address(args.ip)), str(ipaddress.ip_address(args.ports)))
                print('Address linked')
            elif cmd == 'exclude':
                a,b = interval(args.ip)
                if ports(a,b) & global_blocked(data):
                    raise ValueError('Exclusion overlaps existing allocation or reservation')
                data['excluded'].append(args.ip)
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
            else:
                ip = str(ipaddress.ip_address(args.ip or input('Machine IP: ')))
                ip = resolve_machine(data, ip)
                m = data['machines'].setdefault(ip, {'blocks': [], 'mappings': {}})
                if cmd == 'reserve':
                    size = args.size if args.size is not None else cfg.get('block_size', BLOCK_SIZE)
                    if not isinstance(size,int) or not 1 <= size <= 65535:
                        raise ValueError('Invalid block size')
                    start = best_fit([bounds], size, occupied() | excluded | ephemeral | global_blocked(data))
                    m['blocks'].append([start,start+size-1])
                    print(f'Reserved: {start}-{start+size-1}')
                else:
                    a,b = interval(args.ports or input('Port or range: '))
                    if cmd == 'allocate':
                        targets = nat_targets()
                        own = {v for k,v in m['mappings'].items()
                               if v in targets and targets[v] <= {(addr, int(k)) for addr in machine_addresses(ip, m)}}
                        start = allocate(data,ip,a,b,socket_ports() | (set(targets) - own),excluded | ephemeral,bounds)
                        print(f'External port(s): {start}' + (f'-{start+b-a}' if b != a else ''))
                    elif cmd == 'adopt':
                        if args.external is None:
                            raise ValueError('Specify external port or range')
                        x,y = interval(args.external)
                        adopt(data,ip,a,b,x,y,excluded,ephemeral_ports(),bounds)
                        print('Adopted: ' + compact(range(x,y+1)))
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
            save(path,data)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.CalledProcessError) as e:
        parser.exit(1,f'Error: {e}\n')


if __name__ == '__main__':
    main()
