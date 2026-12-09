"""Verify HG-Profiler hardware telemetry binding, normalization, and failure boundaries."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from hgkda.adapters.hg_profiler import collect, target_flags
from hgkda.cli import dispatch, parser

FAKE = r'''#!/usr/bin/env python3
import json, os, sys

MODE = os.environ.get('FAKE_HG_MODE', 'normal')
DEVICE = dict(index=0, name='Ascend 910B', uuid=None, detail='device')
METRICS = [
    dict(id='gpu.util', label='util', unit='%', category='utilization',
         description='', higher_is_better=None),
    dict(id='gpu.power', label='power', unit='W', category='power',
         description='', higher_is_better=None),
]

def emit(value):
    print(json.dumps(value), flush=True)

command = sys.argv[1]
if command == 'version':
    print('hg-profiler 0.1.0')
elif command == 'probe':
    if MODE == 'probeerror':
        emit(dict(schema='hg-profiler/v1', error='collector unavailable'))
        raise SystemExit(4)
    emit(dict(schema='hg-profiler/v1', vendor='ascend', vendor_label='Ascend NPU',
              collector='npu-smi', target_label='local', devices=[DEVICE], metrics=METRICS,
              meta=dict(tool='npu-smi'), sample=None, tools=[]))
elif command == 'sample':
    count = 2
    if '--count' in sys.argv:
        count = int(sys.argv[sys.argv.index('--count') + 1])
    emit(dict(schema='hg-profiler/v1', type='meta', id='job', interval_s=0.2,
              vendor='ascend', vendor_label='Ascend NPU',
              collector='other-smi' if MODE == 'metamismatch' else 'npu-smi',
              target_label='local', devices=[DEVICE], metrics=METRICS, meta=dict(tool='npu-smi')))
    if MODE == 'badjson':
        print('{not json', flush=True)
        raise SystemExit(0)
    if MODE == 'nosample':
        emit(dict(type='status', status='stopped', last_error=None))
        raise SystemExit(0)
    for index in range(count):
        emit(dict(type='sample', sample=dict(ts=100.0 + index, devices=[
            dict(index=0, name='Ascend 910B', metrics=dict(
                **{'gpu.util': 10.0 + index * 10, 'gpu.power': None if index == 0 else 100.0}))])))
    if MODE == 'error':
        emit(dict(type='error', message='collector unavailable', status='degraded'))
    emit(dict(type='status', status='stopped', last_error=None))
else:
    print('unexpected command', file=sys.stderr)
    raise SystemExit(2)
'''


class HardwareAdapterTests(unittest.TestCase):
    def prepare(self, root, mode='normal', target=None, sampling=None):
        source = root / 'candidate.py'
        source.write_text('def run(x):\n    return x\n', encoding='utf8')
        tool = root / 'hg-profiler'
        tool.write_text(FAKE, encoding='utf8')
        tool.chmod(0o755)
        config = dict(source=str(source),
                      source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                      operator='demo', case='case-0', tool=str(tool),
                      target=target or {'kind': 'local'})
        if sampling is not False:
            config['sampling'] = sampling or {'interval_seconds': 0.2,
                                               'duration_seconds': 1, 'count': 2}
        config['environment'] = {'FAKE_HG_MODE': mode}
        path = root / 'hardware.json'
        path.write_text(json.dumps(config), encoding='utf8')
        return path, root / 'run'

    def test_sample_normalizes_devices_metrics_and_raw_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config, run = self.prepare(root)
            result = collect(config, run)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual((result['device_count'], result['sample_count']), (1, 2))
            hardware = json.loads((run / 'hardware.json').read_bytes())
            self.assertEqual(hardware['schema'], 'hgkda.hardware/v1')
            self.assertEqual(hardware['vendor'], 'ascend')
            self.assertEqual(hardware['source']['sha256'], result['source']['sha256'])
            self.assertEqual([s['ts'] for s in hardware['samples']], [100.0, 101.0])
            summary = {(row['metric']): row for row in hardware['summary']}
            self.assertEqual(summary['gpu.util']['mean'], 15.0)
            self.assertEqual(summary['gpu.power']['count'], 1)
            self.assertEqual(summary['gpu.power']['missing'], 1)
            for key in ['probe', 'samples']:
                raw = result['raw'][key]
                self.assertEqual(hashlib.sha256(Path(raw['path']).read_bytes()).hexdigest(),
                                 raw['sha256'])
            request = json.loads((run / 'request.json').read_bytes())
            self.assertEqual(request['argv']['probe'][1:], ['probe', '--json'])
            self.assertEqual(request['argv']['sample'][1:3], ['sample', '--format'])
            self.assertEqual(request['environment'], ['FAKE_HG_MODE'])

    def test_transport_flags_are_explicit_and_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = {'kind': 'container', 'container': 'trainer-0', 'runtime': 'podman',
                      'ssh': {'host': '10.0.0.8', 'user': 'root', 'port': 2222,
                              'key': '~/.ssh/id_ed25519', 'strict_host_key': True}}
            config, run = self.prepare(root, target=target, sampling=False)
            result = collect(config, run)
            self.assertEqual(result['mode'], 'probe')
            self.assertEqual(result['sample_count'], 0)
            request = json.loads((run / 'request.json').read_bytes())
            self.assertEqual(request['argv']['sample'], None)
            flags = request['argv']['probe'][3:]
            self.assertEqual(flags, ['--ssh', 'root@10.0.0.8', '--port', '2222',
                                     '--key', '~/.ssh/id_ed25519', '--strict-host-key',
                                     '--container', 'trainer-0', '--runtime', 'podman'])
            hardware = json.loads((run / 'hardware.json').read_bytes())
            self.assertEqual(hardware['mode'], 'probe')
            self.assertEqual(hardware['samples'], [])

    def test_degraded_sample_keeps_samples_and_errors(self):
        with tempfile.TemporaryDirectory() as temporary:
            config, run = self.prepare(Path(temporary), mode='error')
            result = collect(config, run)
            self.assertEqual(result['status'], 'degraded')
            hardware = json.loads((run / 'hardware.json').read_bytes())
            self.assertEqual(hardware['sampling']['errors'][0]['message'], 'collector unavailable')
            self.assertEqual(len(hardware['samples']), 2)

    def test_missing_or_invalid_samples_fail_without_normalized_evidence(self):
        for mode in ['nosample', 'badjson']:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                config, run = self.prepare(Path(temporary), mode=mode)
                with self.assertRaises(ValueError):
                    collect(config, run)
                summary = json.loads((run / 'collection.json').read_bytes())
                self.assertEqual((summary['status'], summary['stage']), ('failed', 'sample'))
                self.assertTrue((run / 'samples.ndjson').is_file())
                self.assertFalse((run / 'hardware.json').exists())
                self.assertEqual(summary['raw']['samples']['path'],
                                 str((run / 'samples.ndjson').resolve()))

    def test_probe_failure_and_changed_identity_fail_without_normalized_evidence(self):
        for mode, stage in [('probeerror', 'probe'), ('metamismatch', 'sample')]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                config, run = self.prepare(Path(temporary), mode=mode)
                with self.assertRaises(ValueError):
                    collect(config, run)
                summary = json.loads((run / 'collection.json').read_bytes())
                self.assertEqual((summary['status'], summary['stage']), ('failed', stage))
                self.assertFalse((run / 'hardware.json').exists())

    def test_source_identity_and_existing_directory_are_enforced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config, run = self.prepare(root)
            value = json.loads(config.read_bytes())
            value['source_sha256'] = '0' * 64
            config.write_text(json.dumps(value), encoding='utf8')
            with self.assertRaises(ValueError):
                collect(config, run)
            self.assertFalse(run.exists())

            config, run = self.prepare(root)
            run.mkdir()
            with self.assertRaises(FileExistsError):
                collect(config, run)

    def test_cli_dispatch_binds_config_and_writes_envelope(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config, run = self.prepare(root)
            args = parser().parse_args(['hardware', '--config', str(config),
                                        '--run-directory', str(run)])
            result, inputs = dispatch(args)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(inputs[0]['sha256'], hashlib.sha256(config.read_bytes()).hexdigest())
            self.assertEqual(result['source']['path'], str(root / 'candidate.py'))

    def test_unknown_fields_and_invalid_sampling_are_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for change in [dict(extra=True), dict(sampling=dict(interval_seconds=0.1)),
                           dict(sampling=dict(count=0)),
                           dict(target={'kind': 'local', 'host': 'x'})]:
                with self.subTest(change=change):
                    config, run = self.prepare(root)
                    value = json.loads(config.read_bytes())
                    value.update(change)
                    config.write_text(json.dumps(value), encoding='utf8')
                    with self.assertRaises(ValueError):
                        collect(config, run)
                    self.assertFalse(run.exists())


if __name__ == '__main__':
    unittest.main()
