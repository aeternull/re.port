"""Regression tests for the standalone Linux allocator."""

import concurrent.futures
import contextlib
import copy
import datetime
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 're_port.py'
app = runpy.run_path(str(SCRIPT))['main'].__globals__
IP = '192.0.2.1'
OTHER = '192.0.2.2'
V6 = '2001:db8::1'
HOST = {'hostname': 'test', 'machine_id': None, 'addresses': []}


def legacy():
    return {'host': HOST.copy(), 'excluded': [10003],
            'machines': {IP: {'blocks': [[10000, 10002]],
                              'mappings': {'22': 10000}}}}


class AllocationTests(unittest.TestCase):
    def test_best_fit_and_lowest_tie(self):
        fit = app['best_fit']
        self.assertEqual(fit([(10, 20)], 2, {15, 18}), 16)

    def test_best_fit_at_port_limits(self):
        fit = app['best_fit']
        self.assertEqual(fit([(1, 65535)], 65535, set()), 1)
        self.assertEqual(fit([(65534, 65535)], 1, {65534}), 65535)
        self.assertEqual(fit([(20, 22), (10, 12)], 3, set()), 10)

    def test_exhaustion_diagnostics(self):
        for blocked, largest, total in [({1, 2, 3, 4, 5}, 0, 0), ({3}, 2, 4)]:
            with self.subTest(blocked=blocked), self.assertRaisesRegex(
                    ValueError, f'largest contiguous block: {largest}; total available: {total}'):
                app['best_fit']([(1, 5)], 3, blocked)

    def test_fragmentation(self):
        with self.assertRaises(ValueError):
            app['best_fit']([(10, 14)], 3, {12})

    def test_own_reservation_first(self):
        data = legacy()
        result = app['allocate'](data, IP, 80, 80, set(), {10003}, (9999, 10010))
        self.assertEqual(result, 10001)

    def test_skip_reservations_live_and_excluded(self):
        data = legacy()
        start = app['allocate'](data, OTHER, 80, 81, {10004}, {10003}, (10000, 10010))
        self.assertEqual(start, 10005)
        self.assertEqual(data['machines'][OTHER]['mappings'], {'80': 10005, '81': 10006})

    def test_partial_overlap_preserves_mappings(self):
        data = legacy()
        with self.assertRaises(ValueError):
            app['allocate'](data, IP, 22, 23, set(), set(), (10000, 10010))
        self.assertEqual(data, legacy())

    def test_adopt_rejects_foreign_reservation(self):
        data = legacy()
        with self.assertRaises(ValueError):
            app['adopt'](data, OTHER, 22, 22, 10001, 10001, set(), set(), (10000, 10010))
        self.assertEqual(data, legacy())


class RegistryTests(unittest.TestCase):
    def test_legacy_schema(self):
        data = legacy()
        app['validate_registry'](data)
        self.assertEqual(data, dict(legacy(), schema_version=1))

    def test_invalid_registry_fields(self):
        for field, value in [('schema_version', True), ('schema_version', 1.0),
                             ('machines', []), ('excluded', '22'), ('excluded', [False]),
                             ('host', []), ('host.hostname', 1), ('host.machine_id', 1),
                             ('host.addresses', ['invalid'])]:
            with self.subTest(field=field, value=value):
                data = legacy()
                if field.startswith('host.'):
                    data['host'][field.split('.')[1]] = value
                else:
                    data[field] = value
                with self.assertRaisesRegex(ValueError, field):
                    app['validate_registry'](data)

    def test_invalid_machine_fields(self):
        for field, value in [('blocks', {}), ('blocks', [['10000', '10002']]),
                             ('blocks', [[True, 2]]), ('blocks', [[2, 1]]),
                             ('blocks', [[1]]), ('mappings', []), ('mappings', {'22': True}),
                             ('mappings', {'022': 10000}), ('aliases', [1])]:
            with self.subTest(field=field, value=value):
                data = legacy()
                data['machines'][IP][field] = value
                with self.assertRaisesRegex(ValueError, field):
                    app['validate_registry'](data)

    def test_invalid_config_fields(self):
        for field, value in [('port_min', '12000'), ('port_min', 1024),
                             ('port_max', 65535.0), ('port_max', 9999),
                             ('block_size', True), ('excluded_ports', {}),
                             ('excluded_ports', '22'), ('excluded_ports', ['3-2'])]:
            with self.subTest(field=field, value=value):
                with self.assertRaisesRegex(ValueError, field):
                    app['validate_config']({field: value})

    def test_legacy_without_host(self):
        data = legacy()
        del data['host']
        app['validate_registry'](data)
        self.assertNotIn('host', data)

    def test_unknown_schema(self):
        with self.assertRaises(ValueError):
            app['validate_registry'](dict(legacy(), schema_version=999))

    def test_duplicate_and_reserved_ports(self):
        for port in (10000, 10002):
            with self.subTest(port=port):
                data = legacy()
                data['machines'][OTHER] = {'blocks': [], 'mappings': {'80': port}}
                with self.assertRaises(ValueError):
                    app['validate_registry'](data)

    def test_dual_stack_forward(self):
        data = legacy()
        app['link_address'](data, IP, V6)
        self.assertEqual(app['resolve_machine'](data, V6), IP)
        targets = {10000: {(V6, 22), (IP, 22)}}
        check = app['check_registry']
        self.assertEqual(check(data, set(), targets, set(), set())['matched'], [10000])
        targets[10000].add((OTHER, 22))
        self.assertEqual(check(data, set(), targets, set(), set())['potential_conflicts'], [10000])

    def test_conflict_sources(self):
        report = app['check_registry'](legacy(), {10000}, {}, {10001}, {10002})
        self.assertEqual(report['potential_conflicts'], [10000, 10001, 10002])


class HostTests(unittest.TestCase):
    def test_ephemeral_range_and_kernel_reservations(self):
        for reserved, expected in [('', set(range(10000, 10006))),
                                   ('22,10000,10002-10004,65535', {10001, 10005}),
                                   ('10000-10005', set())]:
            files = {'/proc/sys/net/ipv4/ip_local_port_range': '10000\t10005\n',
                     '/proc/sys/net/ipv4/ip_local_reserved_ports': reserved + '\n'}
            with self.subTest(reserved=reserved), patch.object(
                    Path, 'read_text', lambda path: files[str(path)]):
                self.assertEqual(app['ephemeral_ports'](), expected)

    def test_invalid_kernel_reservation(self):
        with patch.object(Path, 'read_text', side_effect=['10000 10005', '10003-10002']):
            with self.assertRaises(ValueError):
                app['ephemeral_ports']()

    def test_identity_filters_temporary_and_link_addresses(self):
        addresses = [{'scope': 'global', 'local': IP},
                     {'scope': 'global', 'local': '2001:0db8::1'},
                     {'scope': 'global', 'local': OTHER, 'temporary': True},
                     {'scope': 'global', 'local': '2001:db8::2', 'flags': ['temporary']},
                     {'scope': 'link', 'local': 'fe80::1'}]
        interfaces = [{'addr_info': addresses}, {'addr_info': addresses[:1]}]
        with patch.dict(app, tool_json=lambda *_: interfaces), \
                patch('socket.gethostname', return_value='test'), \
                patch.object(Path, 'exists', return_value=True), \
                patch.object(Path, 'read_text', return_value='test-id\n'):
            self.assertEqual(app['host_identity'](), dict(HOST, addresses=[IP, V6],
                                                        machine_id='test-id'))

    def test_missing_identity_requires_consent_for_populated_registry(self):
        empty = {'machines': {}, 'excluded': []}
        app['verify_host'](empty, HOST)
        self.assertEqual(empty['host'], HOST)
        data = legacy()
        del data['host']
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, 'accept-host-change'):
                app['verify_host'](data, HOST)
            self.assertNotIn('host', data)
            app['verify_host'](data, HOST, accept=True)
        self.assertEqual(data, legacy())

    def test_changed_machine_id_or_addresses(self):
        for current in (dict(HOST, machine_id='different'), dict(HOST, addresses=[V6])):
            data = legacy()
            with self.subTest(current=current), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(ValueError):
                    app['verify_host'](data, current)
                self.assertEqual(data, legacy())
                app['verify_host'](data, current, accept=True)
                self.assertEqual(data['host'], current)


class SystemToolTests(unittest.TestCase):
    def sockets(self, output, stderr=''):
        result = subprocess.CompletedProcess(['ss'], 0, output, stderr)
        with patch('subprocess.run', return_value=result):
            return app['socket_ports']()

    def test_socket_formats(self):
        rows = ['tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:*',
                'udp UNCONN 0 0 [fe80::1%eth0]:5353 [::]:*',
                'tcp LISTEN 0 4096 *:443 *:*',
                'tcp LISTEN 0 128 [::]:22 [::]:*']
        self.assertEqual(self.sockets('\n'.join(rows)), {22, 5353, 443})
        self.assertEqual(self.sockets(''), set())

    def test_reject_partial_socket_output(self):
        for row in ('truncated', 'tcp LISTEN 0 1 *:* *:*', 'tcp LISTEN 0 1 80 *:*',
                    'tcp LISTEN 0 1 *:65536 *:*', 'other LISTEN 0 1 *:80 *:*'):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, 'ss.*line 2'):
                self.sockets('tcp LISTEN 0 1 *:80 *:*\n' + row)
        with self.assertRaisesRegex(ValueError, 'netlink'):
            self.sockets('', 'Cannot open netlink socket')

    def test_probe_timeouts(self):
        for probe, tool in [('host_identity', 'ip'), ('socket_ports', 'ss'), ('nat_targets', 'nft')]:
            with self.subTest(tool=tool), patch('subprocess.run', side_effect=
                    subprocess.TimeoutExpired([tool], 10)) as run:
                with self.assertRaisesRegex(ValueError, tool + '.*timed out'):
                    app[probe]()
                self.assertEqual(run.call_args.kwargs['timeout'], app['COMMAND_TIMEOUT'])

    def test_tool_diagnostics(self):
        cases = [(FileNotFoundError(), 'nft.*not found'),
                 (PermissionError(), 'nft.*permission denied'),
                 (subprocess.CalledProcessError(1, ['nft'], stderr='Operation not permitted'),
                  'nft.*Operation not permitted')]
        for failure, message in cases:
            with patch('subprocess.run', side_effect=failure), self.assertRaisesRegex(ValueError, message):
                app['nat_targets']()

    def test_invalid_json_identifies_tool(self):
        for probe, tool in [('host_identity', 'ip'), ('nat_targets', 'nft')]:
            for output in ('truncated', '{}'):
                result = subprocess.CompletedProcess([tool], 0, output, '')
                with patch('subprocess.run', return_value=result), self.assertRaisesRegex(ValueError, tool):
                    app[probe]()


class NatTests(unittest.TestCase):
    def test_dnat_set_and_range(self):
        for address in (IP, V6):
            with self.subTest(address=address):
                expr = [{'match': {'left': {'payload': {'protocol': 'tcp', 'field': 'dport'}},
                                   'op': 'in', 'right': {'set': [80, {'range': [82, 83]}]}}},
                        {'dnat': {'addr': address, 'port': 8080}}]
                result = app['nft_targets']({'nftables': [{'rule': {'expr': expr}}]})
                self.assertEqual(result, {p: {(address, 8080)} for p in (80, 82, 83)})

    @staticmethod
    def rule(family, protocol, ports, action, op='=='):
        match = {'left': {'payload': {'protocol': protocol, 'field': 'dport'}},
                 'op': op, 'right': ports}
        return {'rule': {'family': family, 'table': 'nat', 'chain': 'prerouting',
                         'expr': [{'match': match}, {'counter': {}}, action]}}

    def test_dual_stack_rules_match_only_linked_machine(self):
        rules = [self.rule('ip', 'tcp', 10000, {'dnat': {'addr': IP, 'port': 22}}),
                 self.rule('ip6', 'tcp', 10000, {'dnat': {'addr': '2001:0db8::1', 'port': 22}})]
        targets = app['nft_targets']({'nftables': rules})
        self.assertEqual(targets, {10000: {(IP, 22), (V6, 22)}})
        data = legacy()
        def report():
            return app['check_registry'](data, set(), targets, set(), set())
        self.assertEqual(report()['potential_conflicts'], [10000])
        app['link_address'](data, IP, V6)
        self.assertEqual(report()['matched'], [10000])
        rules.append(self.rule('ip', 'udp', 10000, {'dnat': {'addr': OTHER, 'port': 22}}))
        targets = app['nft_targets']({'nftables': rules})
        self.assertEqual(report()['potential_conflicts'], [10000])

    def test_port_preserving_dnat_redirect_and_unknown_target(self):
        rules = [self.rule('ip6', 'udp', {'range': [65534, 65535]}, {'dnat': {'addr': V6}}),
                 self.rule('ip', 'tcp', 8080, {'redirect': {'port': 80}}),
                 self.rule('ip', 'tcp', 9000, {'dnat': {'addr': {'map': {}}}}),
                 self.rule('ip', 'tcp', 1234, {'accept': None})]
        self.assertEqual(app['nft_targets']({'nftables': rules}),
                         {65534: {(V6, 65534)}, 65535: {(V6, 65535)}, 8080: {None}, 9000: {None}})

    def test_unsupported_nat_matches_stop_scan(self):
        for op, ports in [('!=', 80), ('in', '@named_ports'), ('==', 65536)]:
            rule = self.rule('ip', 'tcp', ports, {'dnat': {'addr': IP}}, op)
            with self.subTest(op=op, ports=ports), self.assertRaises(ValueError):
                app['nft_targets']({'nftables': [rule]})

    def test_ambiguous_redirect_stops_scan(self):
        with self.assertRaises(ValueError):
            app['nft_targets']({'nftables': [{'rule': {'expr': [{'redirect': {}}]}}]})


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.registry = Path(tmp.name) / 're_port_registry.json'
        self.config = Path(tmp.name) / 're_port_config.json'
        self.registry.write_text(json.dumps(legacy()))
        self.config.write_text(json.dumps({'port_max': 10010}))

    def cli(self, *args, status=0, error=None, socket_probe=set):
        argv = ['re.port', '--registry', str(self.registry), '--config', str(self.config), *args]
        out, err = io.StringIO(), io.StringIO()
        probes = dict(host_identity=lambda: copy.deepcopy(HOST), socket_ports=socket_probe,
                      nat_targets=dict, ephemeral_ports=set)
        with patch.dict(app, probes), patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                app['main']()
            except SystemExit as exc:
                self.assertEqual(exc.code, status, err.getvalue())
            else:
                self.assertEqual(status, 0)
        if error:
            self.assertIn(error, err.getvalue())
        return out.getvalue()

    def test_default_paths_refuse_parallel_store_during_migration(self):
        root = self.registry.parent
        self.registry = root / 'var/lib/re-port/re_port_registry.json'
        self.config = root / 'etc/re-port/re_port_config.json'
        with patch.dict(app, DEFAULT_REGISTRY=self.registry, DEFAULT_CONFIG=self.config):
            for parent in (self.registry.parent, self.config.parent):
                for name in ('re.port', 're_port', '.re_port_migration', '.re-port-migration'):
                    with self.subTest(parent=parent, name=name):
                        pending = parent.with_name(name)
                        pending.mkdir(parents=True)
                        self.cli('allocate', IP, '22', status=1, error='install.sh')
                        self.assertFalse(self.registry.parent.exists())
                        pending.rmdir()
            for parent in (self.config.parent, self.registry.parent):
                parent.with_name('re.port').write_text('retired')
                self.cli('allocate', IP, '22', status=1, error='install.sh')
                self.assertFalse(self.registry.exists())
                parent.mkdir()
            self.cli('allocate', IP, '22', status=1, error='install.sh')
            for parent in (self.config.parent, self.registry.parent):
                for old in ('re.port', 're_port'):
                    parent.with_name(old).write_bytes(
                        app['retirement_marker'](parent, old, 'fresh', parent.stat().st_ino))
            plan = self.registry.parent.with_name('.re-port-install')
            plan.touch()
            self.cli('allocate', IP, '22', status=1, error='install.sh')
            self.assertFalse(self.registry.exists())
            plan.unlink()
            self.cli('allocate', IP, '22', status=1)
            lock = Path(str(self.registry) + '.lock')
            self.assertFalse(lock.exists())
            lock.touch()
            self.cli('allocate', IP, '22')
            self.assertTrue(self.registry.is_file())
            for name in ('re.port', 're_port', '.re-port-install', '.re-port-migration'):
                with self.assertRaises(ValueError):
                    app['check_installation'](self.registry.parent.with_name(name), self.config)

    @contextlib.contextmanager
    def linked_defaults(self):
        base = self.registry.parent
        for parent in ('etc', 'var'):
            physical = base / ('real-' + parent)
            physical.mkdir()
            (base / parent).symlink_to(physical, target_is_directory=True)
        registry = base / 'var/lib/re-port/re_port_registry.json'
        config = base / 'etc/re-port/re_port_config.json'
        for root in (registry.parent, config.parent):
            root.mkdir(parents=True)
            for old in ('re.port', 're_port'):
                root.with_name(old).write_bytes(
                    app['retirement_marker'](root, old, 'chain', root.stat().st_ino))
        lock = Path(str(registry) + '.lock')
        lock.touch()
        with patch.dict(app, DEFAULT_REGISTRY=registry, DEFAULT_CONFIG=config):
            yield registry, config, lock

    def test_linked_parents_missing_lock_never_created(self):
        with self.linked_defaults() as (registry, config, lock):
            alias = self.registry.parent / 'alias'
            alias.symlink_to(registry.parent.resolve())
            lock.unlink()
            for selected in (registry, registry.resolve(), alias / registry.name):
                with self.subTest(path=selected):
                    self.registry = selected
                    self.cli('allocate', IP, '22', status=1)
                    self.assertFalse(lock.exists())
                    self.assertFalse(registry.exists())

    def test_linked_parents_lock_removed_between_check_and_open(self):
        with self.linked_defaults() as (registry, config, lock):
            self.registry, self.config = registry.resolve(), config.resolve()
            original = Path.open

            def remove_before_open(path, *args, **kwargs):
                if path == lock.resolve():
                    lock.unlink()
                return original(path, *args, **kwargs)

            with patch.object(Path, 'open', remove_before_open):
                self.cli('allocate', IP, '22', status=1)
            self.assertFalse(lock.exists())
            self.assertFalse(registry.exists())

    def test_linked_parents_reserved_paths_and_default_lock_as_data(self):
        with self.linked_defaults() as (registry, _, lock):
            for selected in (lock.resolve(), registry.parent.resolve().with_name('re.port'),
                             registry.parent.resolve().with_name('re_port')):
                with self.subTest(path=selected):
                    self.registry = selected
                    self.cli('info', status=1, error='install.sh')
                    self.assertFalse(Path(str(selected) + '.lock').exists())

    def test_external_registry_needs_lock_for_standard_config(self):
        with self.linked_defaults() as (_, config, lock):
            lock.unlink()
            for selected in (config, config.resolve()):
                with self.subTest(path=selected):
                    self.config = selected
                    self.cli('info', status=1)
                    self.assertFalse(lock.exists())
                    self.assertFalse(Path(str(self.registry) + '.lock').exists())
            lock.touch()
            self.cli('info')
            self.assertTrue(Path(str(self.registry) + '.lock').is_file())

    def test_linked_parents_pending_and_external_storage(self):
        with self.linked_defaults() as (registry, config, lock):
            external = self.registry, self.config
            alias = self.registry.parent / 'alias'
            alias.symlink_to(registry.parent.resolve())
            for pending in (registry.parent.with_name('.re-port-install'),
                            config.parent.with_name('.re_port_migration'),
                            registry.parent.with_name('.re-port-migration')):
                pending.touch()
                for pair in ((registry.resolve(), external[1]), (external[0], config.resolve()),
                             (alias / registry.name, config.resolve())):
                    with self.subTest(pending=pending, paths=pair):
                        self.registry, self.config = pair
                        self.cli('allocate', IP, '22', status=1, error='install.sh')
                        self.assertFalse(registry.exists())
                self.registry, self.config = external
                self.cli('info')
                pending.unlink()

    def test_linked_parents_keep_historical_marker_spelling(self):
        with self.linked_defaults() as (registry, config, lock):
            self.registry, self.config = registry.resolve(), config.resolve()
            before = lock.stat()
            self.cli('allocate', IP, '22')
            self.assertTrue(os.path.samestat(before, lock.stat()))
            registry.parent.with_name('re.port').write_text('unknown history')
            self.cli('info', status=1, error='install.sh')

    def test_linked_parents_recheck_pending_after_flock(self):
        with self.linked_defaults() as (registry, config, _):
            self.registry, self.config = registry, config
            flock = app['fcntl'].flock

            def interrupt(fd, mode):
                flock(fd, mode)
                registry.parent.with_name('.re-port-install').touch()

            with patch.object(app['fcntl'], 'flock', interrupt):
                self.cli('allocate', IP, '22', status=1, error='install.sh')
            self.assertFalse(registry.exists())

    def test_external_lock_alias_cannot_recreate_default_lock(self):
        with self.linked_defaults() as (_, _, lock):
            lock.unlink()
            Path(str(self.registry) + '.lock').symlink_to(lock.resolve())
            self.cli('info', status=1)
            self.assertFalse(lock.exists())

    def test_exhausted_pool_preserves_registry(self):
        self.config.write_text(json.dumps({'port_max': 10003}))
        before = self.registry.read_bytes()
        for args in [('allocate', OTHER, '80'), ('reserve', OTHER, '--size', '1')]:
            with self.subTest(args=args):
                self.cli(*args, status=1, error='total available: 0')
                self.assertEqual(self.registry.read_bytes(), before)

    def test_incomplete_scan_blocks_allocation(self):
        before = self.registry.read_bytes()
        result = subprocess.CompletedProcess(['ss'], 0, 'tcp LISTEN 0 1 *:80 *:*\n', 'netlink failed')
        with patch('subprocess.run', return_value=result):
            out = self.cli('allocate', IP, '80', status=1, error='netlink failed',
                           socket_probe=app['socket_ports'])
        self.assertEqual(out, '')
        self.assertEqual(self.registry.read_bytes(), before)

    def test_help_and_version_without_storage(self):
        commands = ('allocate reserve release unreserve list scan check exclude export '
                    'import backup info prune adopt link').split()
        with patch.dict(app, storage_paths=lambda *_: self.fail('unexpected storage access')):
            self.assertEqual(self.cli('--version'), 're.port ' + app['VERSION'] + '\n')
            help_text = self.cli('--help')
            for cmd in commands:
                with self.subTest(cmd=cmd):
                    self.assertIn(cmd, help_text)
                    self.assertIn('re.port ' + cmd + ' ', self.cli(cmd, '--help'))

    def test_info_versions(self):
        report = json.loads(self.cli('info'))
        self.assertEqual(report['version'], app['VERSION'])
        self.assertEqual(report['schema_version'], 1)

    def test_options_before_and_after_command(self):
        self.assertEqual(self.cli('--json', 'list'), self.cli('list', '--json'))
        self.assertIn('Reserved:', self.cli('--size', '2', 'reserve', IP))
        self.assertIn('validation passed', self.cli('--dry-run', 'import', self.import_source()))
        report = json.loads(self.cli('info', '--config', str(self.config.parent / 'other')))
        self.assertFalse(report['config_exists'])

    def test_invalid_cli_before_storage(self):
        cases = [('list', IP), ('reserve', IP, '1234'), ('--size', '2', 'allocate', IP, '80'),
                 ('reserve', '--size', '0'), ('backup', '--json'), ('--json', 'prune'),
                 ('--dry-run', 'scan'), ('adopt', IP, '22'), ('link', IP), ('import',),
                 ('exclude', '65536'), ('allocate', 'bad-ip', '80')]
        with patch.dict(app, storage_paths=lambda *_: self.fail('unexpected storage access')):
            for args in cases:
                with self.subTest(args=args):
                    self.cli(*args, status=2, error='error:')

    def test_reserve_size_hint(self):
        self.cli('reserve', IP, '64', status=2, error='Use --size 64')

    def test_range_commands(self):
        self.cli('exclude', '10004-10005')
        self.cli('unreserve', IP, '10000-10002', status=1, error='still contains')
        self.cli('release', IP, '22')
        self.cli('unreserve', IP, '10000-10002')
        self.cli('adopt', IP, '80-81', '10000-10001')
        data = json.loads(self.cli('list', '--json'))
        self.assertIn('10004-10005', data['excluded'])
        self.assertEqual(data['machines'][IP]['blocks'], [])
        self.assertEqual(data['machines'][IP]['mappings'], {'80': 10000, '81': 10001})

    def test_interactive_allocation_and_eof(self):
        with patch('builtins.input', side_effect=[IP, '80']):
            self.assertIn('10001', self.cli('allocate'))
        with patch('builtins.input', side_effect=EOFError):
            self.cli('release', IP, status=1, error='input')

    def import_source(self):
        source = self.registry.with_name('import.json')
        source.write_text(json.dumps(app['bundle'](legacy(), {'port_max': 20000})))
        return str(source)

    def test_atomic_concurrent_backup_collision(self):
        class Fixed(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2020, 1, 1, tzinfo=tz)

        directory = self.registry.parent / 'backups'
        directory.mkdir()
        original = directory / '20200101T000000.000000Z.json'
        original.write_bytes(b'preserve this backup')

        def create(n):
            return app['backup'](self.registry, legacy(), {'block_size': n})

        with patch.object(datetime, 'datetime', Fixed), concurrent.futures.ThreadPoolExecutor(6) as pool:
            paths = list(pool.map(create, range(1, 13)))
        self.assertEqual(len(set(paths)), 12)
        self.assertEqual(len(list(directory.iterdir())), 13)
        self.assertEqual(original.read_bytes(), b'preserve this backup')
        for n, path in enumerate(paths, 1):
            self.assertEqual(json.loads(path.read_bytes())['config']['block_size'], n)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_backup_collision_exhaustion_blocks_import(self):
        before = [p.read_bytes() for p in (self.config, self.registry)]
        with patch('os.link', side_effect=FileExistsError) as link:
            self.cli('import', self.import_source(), status=1, error='No unused backup name')
        self.assertEqual(link.call_count, 1000)
        self.assertEqual(before, [p.read_bytes() for p in (self.config, self.registry)])
        self.assertFalse(any((self.registry.parent / 'backups').iterdir()))

    def test_failed_backup_blocks_import(self):
        before = [p.read_bytes() for p in (self.config, self.registry)]
        for op in ('os.link', 'os.fsync'):
            with self.subTest(op=op), patch(op, side_effect=OSError('backup failure')):
                out = self.cli('import', self.import_source(), status=1, error='backup failure')
                self.assertNotIn('Import completed', out)
                self.assertEqual(before, [p.read_bytes() for p in (self.config, self.registry)])
                self.assertFalse(any((self.registry.parent / 'backups').iterdir()))

    def test_external_custom_paths_ignore_default_migration(self):
        root = self.registry.parent / 'defaults'
        root.mkdir()
        (root / '.re-port-install').touch()
        with patch.dict(app, DEFAULT_REGISTRY=root / 're-port/reg', DEFAULT_CONFIG=root / 're-port/cfg'):
            self.cli('allocate', IP, '80')
        self.assertFalse((root / 're-port').exists())

    def test_registry_replace_failure_restores_config(self):
        replace = os.replace
        before = self.registry.read_bytes()

        def fail_registry(src, dst):
            if dst == self.registry:
                self.assertEqual(json.loads(self.config.read_text())['port_max'], 20000)
                raise OSError('registry failure')
            replace(src, dst)

        for existing in (True, False):
            with self.subTest(existing=existing):
                if existing:
                    self.config.chmod(0o640)
                    original = self.config.read_bytes()
                else:
                    self.config.unlink(missing_ok=True)
                with patch('os.replace', side_effect=fail_registry):
                    out = self.cli('import', self.import_source(), status=1, error='registry failure')
                self.assertNotIn('Import completed', out)
                self.assertEqual(self.registry.read_bytes(), before)
                self.assertEqual(self.config.exists(), existing)
                if existing:
                    self.assertEqual(self.config.read_bytes(), original)
                    self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
                self.assertEqual(list(self.config.parent.glob('re_port_config.json.*')), [])

    def test_staging_failure_precedes_config_replacement(self):
        make_temp = tempfile.mkstemp
        before = self.config.stat().st_ino

        def fail_registry(**kwargs):
            if kwargs['prefix'] == 're_port_registry.json.':
                raise OSError('staging failed')
            return make_temp(**kwargs)

        with patch('tempfile.mkstemp', side_effect=fail_registry):
            self.cli('import', self.import_source(), status=1, error='staging failed')
        self.assertEqual(self.config.stat().st_ino, before)
        self.assertEqual(list(self.config.parent.glob('re_port_config.json.*')), [])

    def test_rollback_failure_reports_backup(self):
        replace = os.replace
        original = self.config.read_bytes()

        def fail_after_config(src, dst):
            if self.config.read_bytes() != original:
                raise OSError('replace failed')
            replace(src, dst)

        with patch('os.replace', side_effect=fail_after_config):
            out = self.cli('import', self.import_source(), status=1, error='rollback failed')
        self.assertNotIn('Import completed', out)
        backup, = (self.registry.parent / 'backups').glob('*.json')
        self.assertEqual(json.loads(backup.read_text())['config']['port_max'], 10010)

    def test_final_sync_failure_keeps_both_replacements(self):
        sync = app['sync_directory']
        self.cli('release', IP, '22')

        def fail_after_registry(directory):
            if json.loads(self.registry.read_text())['machines'][IP]['mappings']:
                raise OSError('sync failed')
            sync(directory)

        with patch.dict(app, sync_directory=fail_after_registry):
            out = self.cli('import', self.import_source(), status=1, error='Both files replaced')
        self.assertNotIn('Import completed', out)
        self.assertEqual(json.loads(self.config.read_text())['port_max'], 20000)
        self.assertEqual(json.loads(self.registry.read_text())['machines'], legacy()['machines'])

    def test_config_sync_failure_restores_original(self):
        sync = app['sync_directory']
        original = self.config.read_bytes()

        def fail_after_config(directory):
            if self.config.read_bytes() != original:
                raise OSError('config sync failed')
            sync(directory)

        with patch.dict(app, sync_directory=fail_after_config):
            self.cli('import', self.import_source(), status=1, error='config sync failed')
        self.assertEqual(self.config.read_bytes(), original)

    def test_import_metadata_and_original_backup_host(self):
        data = legacy()
        data['host']['hostname'] = 'previous'
        self.registry.write_text(json.dumps(data))
        self.config.chmod(0o644)
        self.registry.chmod(0o640)
        def metadata(path):
            st = path.stat()
            return st.st_mode, st.st_uid, st.st_gid
        paths = (self.config, self.registry)
        before = list(map(metadata, paths))
        self.cli('import', self.import_source(), '--accept-host-change')
        self.assertEqual(list(map(metadata, paths)), before)
        backup, = (self.registry.parent / 'backups').glob('*.json')
        self.assertEqual(json.loads(backup.read_text())['registry']['host'], data['host'])
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_mutations_do_not_report_success_on_write_error(self):
        for args in [('allocate', IP, '80'), ('reserve', IP, '--size', '2'),
                     ('link', IP, V6), ('adopt', IP, '80', '10005'), ('prune',)]:
            with self.subTest(args=args), patch('os.replace', side_effect=OSError('write failed')):
                self.assertEqual(self.cli(*args, status=1, error='write failed'), '')

    def test_duplicate_keys_in_data_files(self):
        for path in (self.config, self.registry):
            with self.subTest(path=path):
                original = path.read_text()
                invalid = original[:-1] + ', "extra": {"x":1,"x":2}}'
                path.write_text(invalid)
                self.cli('release', IP, '22', status=1, error="Duplicate key 'x'")
                self.assertEqual(path.read_text(), invalid)
                path.write_text(original)

    def test_invalid_import_leaves_state_untouched(self):
        source = self.registry.with_name('import.json')
        bundle = app['bundle'](legacy(), {})
        before = (self.registry.read_bytes(), self.config.read_bytes())
        for raw, field in [('[]', 'export'), ('{}', 'schema_version'),
                           ('{"config": {}, "config": {}}', "Duplicate key 'config'"),
                           (json.dumps(dict(bundle, schema_version=True)), 'schema_version'),
                           (json.dumps(dict(bundle, config=[])), 'config'),
                           (json.dumps(dict(bundle, registry={})), 'registry'),
                           (json.dumps(dict(bundle, config={'port_min': '12000'})), 'port_min')]:
            source.write_text(raw)
            for flags in ([], ['--dry-run']):
                with self.subTest(raw=raw, flags=flags):
                    self.cli('import', str(source), *flags, status=1, error=field)
                    self.assertEqual((self.registry.read_bytes(), self.config.read_bytes()), before)
                    self.assertFalse((source.parent / 'backups').exists())

    def test_extra_fields_survive_round_trip(self):
        data = legacy()
        data['extra'] = {'note': 'keep'}
        data['machines'][IP]['label'] = 'guest'
        data['host']['extra'] = 42
        cfg = {'extra': ['keep'], 'excluded_ports': [22, '30-40']}
        self.registry.write_text(json.dumps(data))
        self.config.write_text(json.dumps(cfg))
        exported = json.loads(self.cli('export'))
        self.assertEqual(exported['registry'], dict(data, schema_version=1))
        self.assertEqual(exported['config']['extra'], cfg['extra'])
        source = self.registry.with_name('import.json')
        exported['registry']['host']['hostname'] = 'previous'
        source.write_text(json.dumps(exported))
        self.cli('import', str(source), '--accept-host-change')
        self.assertEqual(json.loads(self.registry.read_text()), dict(data, schema_version=1))
        self.assertEqual(json.loads(self.config.read_text()), exported['config'])

    def test_nonfinite_json_numbers(self):
        for number in ('NaN', 'Infinity', '-Infinity', '1e9999'):
            with self.subTest(number=number):
                self.config.write_text('{"extra": ' + number + '}')
                self.cli('info', status=1, error='Invalid JSON number')

    def test_same_missing_path_rejected_before_creation(self):
        self.registry = self.config = self.registry.parent / 'new' / 'state'
        for args in [('info',), ('allocate', IP, '22'), ('import', 'missing'),
                     ('import', 'missing', '--dry-run')]:
            with self.subTest(args=args):
                self.cli(*args, status=1, error='must differ')
                self.assertFalse(self.registry.parent.exists())

    def test_config_aliases_registry(self):
        for kind in ('symlink', 'hardlink'):
            with self.subTest(kind=kind):
                self.config.unlink()
                if kind == 'symlink':
                    self.config.symlink_to(self.registry.name)
                else:
                    os.link(self.registry, self.config)
                self.cli('list', status=1, error='must differ')
                self.assertFalse(Path(str(self.registry) + '.lock').exists())

    def test_lock_aliases_data_file(self):
        lock = Path(str(self.registry) + '.lock')
        for target in (self.registry, self.config):
            with self.subTest(target=target):
                lock.symlink_to(target)
                self.cli('check', status=1, error='must differ')
                lock.unlink()
        self.config = lock
        self.cli('info', status=1, error='must differ')
        self.assertFalse(lock.exists())

    def test_config_home_and_distinct_symlinks(self):
        home = self.registry.parent
        (home / 'settings').symlink_to(self.config.name)
        (home / 'state').symlink_to(self.registry.name)
        self.config = Path('~/settings')
        self.registry = Path('~/state')
        with patch.dict(os.environ, HOME=str(home)):
            report = json.loads(self.cli('info'))
            self.assertEqual(report['config'], str(home / 're_port_config.json'))
            self.assertEqual(report['registry'], str(home / 're_port_registry.json'))
            self.assertEqual(json.loads(self.cli('export'))['config']['port_max'], 10010)

    def test_read_commands_preserve_legacy_registry(self):
        for cmd in ('list', 'scan', 'check', 'info'):
            with self.subTest(cmd=cmd):
                self.registry.write_text(json.dumps(legacy()))
                before = self.registry.stat()
                self.cli(cmd)
                self.assertEqual(self.registry.stat().st_ino, before.st_ino)
                self.assertEqual(self.registry.read_text(), json.dumps(legacy()))

    def test_read_commands_without_registry(self):
        for cmd, key, empty in [('list', 'machines', {}), ('scan', 'allocated', []),
                                ('check', 'matched', []), ('info', 'machines', 0)]:
            with self.subTest(cmd=cmd):
                self.registry.unlink(missing_ok=True)
                report = json.loads(self.cli(cmd, '--json'))
                self.assertEqual(report[key], empty)
                self.assertFalse(self.registry.exists())

    def test_accept_host_change_only_persists_on_mutation(self):
        old = legacy()
        old['host']['hostname'] = 'previous'
        for cmd in ('list', 'scan', 'check', 'info'):
            with self.subTest(cmd=cmd):
                self.registry.write_text(json.dumps(old))
                self.cli(cmd, status=1)
                self.cli(cmd, '--accept-host-change')
                self.assertEqual(json.loads(self.registry.read_text()), old)
        self.cli('release', IP, '22', '--accept-host-change')
        self.assertEqual(json.loads(self.registry.read_text())['host'], HOST)

    def test_config_updated_while_waiting_for_registry_lock(self):
        flock = app['fcntl'].flock

        def finish_import_then_lock(fd, operation):
            self.config.write_text(json.dumps({'port_max': 10010, 'excluded_ports': [10001]}))
            flock(fd, operation)

        with patch.object(app['fcntl'], 'flock', side_effect=finish_import_then_lock):
            self.cli('allocate', IP, '80')
        machine = json.loads(self.registry.read_text())['machines'][IP]
        self.assertEqual(machine['mappings']['80'], 10002)

    def test_repeated_allocation_via_alias(self):
        self.cli('link', IP, V6)
        self.cli('allocate', V6, '80')
        before = self.registry.read_bytes()
        self.cli('allocate', IP, '80')
        self.assertEqual(self.registry.read_bytes(), before)
        machines = json.loads(before)['machines']
        self.assertEqual(set(machines), {IP})
        self.assertEqual(machines[IP]['mappings'], {'22': 10000, '80': 10001})

    def test_failed_release_leaves_file_intact(self):
        before = self.registry.read_bytes()
        self.cli('release', IP, '22-23', status=1)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_export_dry_run_import_and_backup(self):
        export = self.registry.with_name('export.json')
        export.write_text(self.cli('export'))
        self.cli('release', IP, '22')
        paths = (self.registry, self.config)
        before = [p.read_bytes() for p in paths]
        self.cli('import', str(export), '--dry-run')
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertFalse((self.registry.parent / 'backups').exists())
        self.cli('import', str(export))
        bundle = json.loads(export.read_text())
        self.assertEqual(json.loads(self.registry.read_text()), bundle['registry'])
        self.assertEqual(json.loads(self.config.read_text()), bundle['config'])
        backup, = (self.registry.parent / 'backups').glob('*.json')
        self.assertEqual(json.loads(backup.read_text())['registry'], json.loads(before[0]))


if __name__ == '__main__':
    unittest.main()
