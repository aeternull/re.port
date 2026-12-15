"""Linux process-level tests of the CLI's actual registry lock."""

import contextlib
import fcntl
import io
import json
import multiprocessing
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 're_port.py'


def allocate(registry, config, ip, waiting):
    app = runpy.run_path(str(SCRIPT))['main'].__globals__
    flock = fcntl.flock

    def observe_lock(fd, operation):
        # The parent holds the same lock until every worker encounters contention.
        if operation != fcntl.LOCK_EX:
            raise AssertionError('Expected an exclusive lock')
        try:
            flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            waiting.set()
        else:
            raise AssertionError('Worker did not contend for the registry lock')
        flock(fd, operation)

    argv = ['re.port', '--registry', str(registry), '--config', str(config),
            'allocate', ip, '80']
    host = {'hostname': 'test', 'machine_id': None, 'addresses': []}
    with patch.dict(app, host_identity=lambda: host, ephemeral_ports=set,
                    socket_ports=set, nat_targets=dict), patch.object(sys, 'argv', argv), \
            patch.object(fcntl, 'flock', observe_lock), contextlib.redirect_stdout(io.StringIO()):
        app['main']()


class ConcurrencyTests(unittest.TestCase):
    def run_workers(self, addresses):
        ctx = multiprocessing.get_context('spawn')
        with tempfile.TemporaryDirectory() as tmp:
            registry = Path(tmp) / 're_port_registry.json'
            config = Path(tmp) / 're_port_config.json'
            config.write_text(json.dumps({'port_max': 10003}))
            workers = []
            try:
                with Path(str(registry) + '.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    for ip in addresses:
                        waiting = ctx.Event()
                        worker = ctx.Process(target=allocate, args=(registry, config, ip, waiting))
                        worker.start()
                        workers.append((worker, waiting))
                    for worker, waiting in workers:
                        self.assertTrue(waiting.wait(15), f'{worker.pid} did not reach lock')
                    self.assertFalse(registry.exists())
                for worker, _ in workers:
                    worker.join(15)
                    self.assertEqual(worker.exitcode, 0)
                return json.loads(registry.read_text())['machines']
            finally:
                for worker, _ in workers:
                    if worker.is_alive():
                        worker.kill()
                    worker.join()
                    worker.close()

    def test_competing_machines_fill_pool_without_lost_updates(self):
        addresses = [f'192.0.2.{i}' for i in range(1, 5)]
        machines = self.run_workers(addresses)
        self.assertEqual(set(machines), set(addresses))
        ports = [machine['mappings']['80'] for machine in machines.values()]
        self.assertEqual(sorted(ports), list(range(10000, 10004)))

    def test_simultaneous_retries_share_one_mapping(self):
        machines = self.run_workers(['192.0.2.1'] * 3)
        self.assertEqual(machines, {'192.0.2.1': {'blocks': [], 'mappings': {'80': 10000}}})
