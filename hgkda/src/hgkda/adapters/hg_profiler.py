"""Collect device telemetry through the HG-Profiler CLI; raw vendor output stays authoritative."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from ..artifacts import emit, identity, read_json

SCHEMA = "hgkda.hardware/v1"
TOOL_SCHEMA = "hg-profiler/v1"
SCOPE = ("Device-level telemetry from vendor SMI tools: utilization, memory, temperature, "
         "power, clocks, and bandwidth as reported. Sampling does not prove a workload was "
         "running, does not pair kernels, and is not formal latency, a counter total, or a "
         "speedup. Timestamps are the collection host's wall clock.")


def _number(value):
    root = float(value)
    return str(int(root)) if root.is_integer() else repr(root)


def _positive(value, name, *, minimum, maximum=None, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(name + ' must be a number')
    if integer and float(value) != int(value):
        raise ValueError(name + ' must be an integer')
    number = int(value) if integer else float(value)
    if number < minimum or (maximum is not None and number > maximum):
        bound = '>=' + str(minimum) if maximum is None else str(minimum) + '..' + str(maximum)
        raise ValueError(name + ' must be ' + bound)
    return number


def _ssh_flags(target, allowed):
    extra = sorted(set(target) - allowed)
    if extra:
        raise ValueError('Unknown SSH target fields: ' + ', '.join(extra))
    host = target.get('host')
    if not isinstance(host, str) or not host or any(ch.isspace() for ch in host):
        raise ValueError('SSH target requires a host without whitespace')
    user = target.get('user')
    if user is not None and (not isinstance(user, str) or not user or any(ch.isspace() for ch in user)):
        raise ValueError('SSH user must be a nonempty string without whitespace')
    flags = ['--ssh', user + '@' + host if user else host]
    port = target.get('port')
    if port is not None:
        flags += ['--port', str(_positive(port, 'SSH port', minimum=1, maximum=65535, integer=True))]
    key = target.get('key')
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError('SSH key must be a nonempty string')
        flags += ['--key', key]
    strict = target.get('strict_host_key')
    if strict is not None and not isinstance(strict, bool):
        raise ValueError('SSH strict_host_key must be a boolean')
    if strict:
        flags.append('--strict-host-key')
    return flags


def target_flags(target):
    """Map one explicit target to HG-Profiler CLI arguments; local is the default."""
    if not isinstance(target, dict):
        raise ValueError('target must be an object')
    kind = target.get('kind')
    if kind == 'local':
        if set(target) != {'kind'}:
            raise ValueError('Local target accepts only kind')
        return []
    if kind == 'ssh':
        return _ssh_flags(target, {'kind', 'host', 'user', 'port', 'key', 'strict_host_key'})
    if kind == 'container':
        extra = sorted(set(target) - {'kind', 'container', 'runtime', 'ssh'})
        if extra:
            raise ValueError('Unknown container target fields: ' + ', '.join(extra))
        container = target.get('container')
        if not isinstance(container, str) or not container:
            raise ValueError('Container target requires a nonempty container name')
        flags = []
        ssh = target.get('ssh')
        if ssh is not None:
            if not isinstance(ssh, dict):
                raise ValueError('Container ssh must be an object')
            flags += _ssh_flags(ssh, {'host', 'user', 'port', 'key', 'strict_host_key'})
        flags += ['--container', container]
        runtime = target.get('runtime')
        if runtime is not None:
            if runtime not in {'docker', 'podman'}:
                raise ValueError('Container runtime must be docker or podman')
            flags += ['--runtime', runtime]
        return flags
    raise ValueError('target.kind must be local, ssh, or container')


def _tool(command):
    if not isinstance(command, str) or not command:
        raise ValueError('tool must be a nonempty executable name or path')
    path = Path(command)
    if path.parent != Path('.'):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError('HG-Profiler executable is missing or not executable: ' + command)
        return str(path.resolve())
    found = shutil.which(command)
    if not found:
        raise ValueError('HG-Profiler CLI not found on PATH: ' + command
                         + ' (build cli/ from penley277/HG-Profiler or set "tool")')
    return found


def _sampling(config):
    extra = sorted(set(config) - {'interval_seconds', 'duration_seconds', 'count'})
    if extra:
        raise ValueError('Unknown sampling fields: ' + ', '.join(extra))
    interval = _positive(config.get('interval_seconds', 1), 'sampling.interval_seconds',
                         minimum=0.2, maximum=60)
    duration = _positive(config.get('duration_seconds', 10), 'sampling.duration_seconds',
                         minimum=1, maximum=3600)
    count = config.get('count')
    if count is not None:
        count = _positive(count, 'sampling.count', minimum=1, integer=True)
    return {'interval_seconds': interval, 'duration_seconds': duration, 'count': count}


def _environment(config):
    value = config.get('environment', {})
    if not isinstance(value, dict):
        raise ValueError('environment must be an object of string values')
    extra = dict(os.environ)
    for key, item in value.items():
        if not isinstance(key, str) or not key or not isinstance(item, str):
            raise ValueError('environment must map nonempty string names to string values')
        extra[key] = item
    return extra


def _run(argv, stdout_path, stderr_path, timeout, env):
    with Path(stdout_path).open('xb') as stdout, Path(stderr_path).open('xb') as stderr:
        try:
            process = subprocess.run(argv, env=env, stdout=stdout, stderr=stderr,
                                     timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return None
    return process


def _write_json(path, value):
    emit(value, path)


def _failure(output, stage, message, **fields):
    _write_json(output / 'collection.json', dict(status='failed', stage=stage, error=message, **fields))
    raise ValueError(message)


def _load_probe(path, process):
    raw = Path(path).read_bytes()
    if process.returncode != 0:
        detail = ''
        try:
            payload = json.loads(raw)
            detail = payload.get('error', '') if isinstance(payload, dict) else ''
        except (ValueError, UnicodeDecodeError):
            pass
        return None, (detail or 'exit code ' + str(process.returncode))
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as error:
        return None, 'probe output is not valid JSON: ' + str(error)
    if not isinstance(payload, dict):
        return None, 'probe output must be a JSON object'
    if payload.get('schema') != TOOL_SCHEMA:
        return None, 'probe schema must be ' + TOOL_SCHEMA
    for key in ['vendor', 'collector']:
        if not isinstance(payload.get(key), str) or not payload.get(key):
            return None, 'probe is missing ' + key
    if not isinstance(payload.get('devices'), list) or not payload['devices']:
        return None, 'probe returned no devices'
    if not isinstance(payload.get('metrics'), list):
        return None, 'probe is missing the metric catalog'
    return payload, None


def _check_device(device, number):
    if not isinstance(device, dict):
        raise ValueError('sample device must be an object on line ' + str(number))
    index = device.get('index')
    if isinstance(index, bool) or not isinstance(index, int):
        raise ValueError('sample device index must be an integer on line ' + str(number))
    if not isinstance(device.get('name'), str):
        raise ValueError('sample device name must be a string on line ' + str(number))
    metrics = device.get('metrics')
    if not isinstance(metrics, dict):
        raise ValueError('sample device metrics must be an object on line ' + str(number))
    for key, value in metrics.items():
        if not isinstance(key, str) or not key:
            raise ValueError('sample metric names must be nonempty strings on line ' + str(number))
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError('sample metric ' + key + ' must be a number or null on line ' + str(number))


def _parse_samples(raw, probe, output, raw_paths):
    try:
        text = raw.decode('utf8')
    except UnicodeDecodeError as error:
        _failure(output, 'sample', 'sample output is not UTF-8: ' + str(error), raw=raw_paths)
    events, samples, errors, statuses = [], [], [], []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError as error:
            _failure(output, 'sample', 'sample NDJSON line ' + str(number) + ' is not valid JSON: ' + str(error),
                     raw=raw_paths)
        if not isinstance(event, dict) or not isinstance(event.get('type'), str):
            _failure(output, 'sample', 'sample NDJSON line ' + str(number) + ' is not a typed event',
                     raw=raw_paths)
        events.append((number, event))
    if not events or events[0][1].get('type') != 'meta':
        _failure(output, 'sample', 'sample stream must start with one meta event', raw=raw_paths)
    meta = events[0][1]
    if meta.get('schema') != TOOL_SCHEMA:
        _failure(output, 'sample', 'sample meta schema must be ' + TOOL_SCHEMA, raw=raw_paths)
    for key in ['vendor', 'collector', 'target_label']:
        if meta.get(key) != probe.get(key):
            _failure(output, 'sample', 'sample meta ' + key + ' differs from probe; device identity changed',
                     raw=raw_paths)
    for number, event in events[1:]:
        kind = event['type']
        if kind == 'sample':
            sample = event.get('sample')
            if not isinstance(sample, dict) or not isinstance(sample.get('ts'), (int, float)) \
                    or isinstance(sample.get('ts'), bool) or not isinstance(sample.get('devices'), list):
                _failure(output, 'sample', 'sample event has no timestamp or device list on line ' + str(number),
                         raw=raw_paths)
            for device in sample['devices']:
                _check_device(device, number)
            samples.append({'ts': sample['ts'], 'devices': sample['devices']})
        elif kind == 'error':
            if not isinstance(event.get('message'), str):
                _failure(output, 'sample', 'error event has no message on line ' + str(number), raw=raw_paths)
            errors.append(dict(message=event['message'], status=event.get('status')))
        elif kind == 'status':
            if not isinstance(event.get('status'), str):
                _failure(output, 'sample', 'status event has no status on line ' + str(number), raw=raw_paths)
            statuses.append(event['status'])
        else:
            _failure(output, 'sample', 'unknown sample event type on line ' + str(number) + ': ' + str(kind),
                     raw=raw_paths)
    if not samples:
        _failure(output, 'sample', 'sample stream contains no samples', raw=raw_paths)
    return samples, errors, statuses


def _summarize(samples, metrics):
    units = {item.get('id'): item.get('unit') for item in metrics if isinstance(item, dict)}
    devices, rows = {}, []
    for sample in samples:
        for device in sample['devices']:
            entry = devices.setdefault(device['index'], {'name': device['name'], 'metrics': {}})
            entry['name'] = device['name']
            for metric, value in device['metrics'].items():
                stats = entry['metrics'].setdefault(metric, {'count': 0, 'nulls': 0,
                                                             'min': value, 'max': value, 'total': 0.0})
                if value is None:
                    stats['nulls'] += 1
                    continue
                stats['count'] += 1
                stats['total'] += value
                stats['min'] = min(stats['min'], value) if stats['min'] is not None else value
                stats['max'] = max(stats['max'], value) if stats['max'] is not None else value
    for index in sorted(devices):
        entry = devices[index]
        for metric in sorted(entry['metrics']):
            stats = entry['metrics'][metric]
            rows.append(dict(device_index=index, device_name=entry['name'], metric=metric,
                             unit=units.get(metric), count=stats['count'], missing=stats['nulls'],
                             min=stats['min'], max=stats['max'],
                             mean=stats['total'] / stats['count'] if stats['count'] else None,
                             aggregation='mean_of_numeric_samples'))
    return rows


def _digest(path):
    raw = Path(path).read_bytes()
    return {'path': str(Path(path).resolve()), 'sha256': hashlib.sha256(raw).hexdigest(),
            'bytes': len(raw)}


def collect(config_path, output_directory):
    """Probe one target, optionally sample it, and write raw plus normalized telemetry."""
    config = read_json(config_path)
    extra = sorted(set(config) - {'source', 'source_sha256', 'operator', 'case', 'target',
                                  'tool', 'sampling', 'environment', 'timeout_seconds'})
    if extra:
        raise ValueError('Unknown hardware capture fields: ' + ', '.join(extra))
    source = identity(config['source'], kind='candidate_source')
    if source['sha256'] != config['source_sha256']:
        raise ValueError('Hardware capture belongs to a different source')
    tool = _tool(config.get('tool', 'hg-profiler'))
    target = config.get('target', {'kind': 'local'})
    flags = target_flags(target)
    sampling = _sampling(config['sampling']) if 'sampling' in config else None
    env = _environment(config)
    timeout = config.get('timeout_seconds')
    if timeout is not None:
        timeout = _positive(timeout, 'timeout_seconds', minimum=1, maximum=3600)
    output = Path(output_directory).resolve()
    output.mkdir(parents=True, exist_ok=False)

    version = None
    try:
        banner = subprocess.run([tool, 'version'], env=env, capture_output=True, text=True, timeout=10)
        if banner.returncode == 0 and banner.stdout.strip():
            version = banner.stdout.strip().split()[-1]
    except (OSError, subprocess.TimeoutExpired):
        pass

    probe_argv = [tool, 'probe', '--json'] + flags
    sample_argv = None
    if sampling is not None:
        sample_argv = [tool, 'sample', '--format', 'jsonl',
                       '--interval', _number(sampling['interval_seconds']),
                       '--duration', _number(sampling['duration_seconds'])] + flags
        if sampling['count'] is not None:
            sample_argv += ['--count', str(sampling['count'])]
    _write_json(output / 'request.json', dict(
        config=identity(config_path), source=source, tool={'command': tool, 'version': version},
        target=target, sampling=sampling,
        environment=sorted(config.get('environment', {})),
        argv={'probe': probe_argv, 'sample': sample_argv}, output=str(output)))

    probe_timeout = timeout if timeout is not None else 60
    probe_process = _run(probe_argv, output / 'probe.json', output / 'probe.stderr.txt',
                         probe_timeout, env)
    if probe_process is None:
        _failure(output, 'probe', 'probe timed out after ' + _number(probe_timeout) + 's',
                 returncode=None)
    probe, error = _load_probe(output / 'probe.json', probe_process)
    if error is not None:
        _failure(output, 'probe', 'probe failed: ' + error, returncode=probe_process.returncode)

    raw_paths = {'probe': _digest(output / 'probe.json')}
    result = dict(schema=SCHEMA, vendor=probe['vendor'], vendor_label=probe.get('vendor_label'),
                  collector=probe['collector'],
                  target=dict(kind=target['kind'], label=probe.get('target_label')),
                  devices=probe['devices'], metrics=probe['metrics'], tools=probe.get('tools'),
                  meta=probe.get('meta'), source=dict(path=source['path'], sha256=source['sha256']),
                  mode='probe' if sampling is None else 'sample')
    for key in ['operator', 'case']:
        if key in config:
            result[key] = config[key]

    samples, errors, statuses = [], [], []
    sample_process = None
    if sampling is not None:
        sample_timeout = timeout if timeout is not None else max(60, sampling['duration_seconds'] + 60)
        sample_process = _run(sample_argv, output / 'samples.ndjson', output / 'sample.stderr.txt',
                              sample_timeout, env)
        if sample_process is None:
            _failure(output, 'sample', 'sample timed out after ' + _number(sample_timeout) + 's',
                     returncode=None, raw=raw_paths)
        raw_paths['samples'] = _digest(output / 'samples.ndjson')
        if sample_process.returncode != 0:
            _failure(output, 'sample', 'sample exited with code ' + str(sample_process.returncode),
                     returncode=sample_process.returncode, raw=raw_paths)
        samples, errors, statuses = _parse_samples((output / 'samples.ndjson').read_bytes(), probe,
                                                   output, raw_paths)
        result['sampling'] = dict(interval_seconds=sampling['interval_seconds'],
                                  duration_seconds=sampling['duration_seconds'],
                                  count=sampling['count'], samples=len(samples),
                                  errors=errors, statuses=statuses)
        result['samples'] = samples
        result['summary'] = _summarize(samples, probe['metrics'])
        quality = 'completed' if not errors and statuses and statuses[-1] == 'stopped' else 'degraded'
    else:
        result['samples'] = []
        quality = 'completed'
    result['raw'] = raw_paths
    result['scope'] = SCOPE
    _write_json(output / 'hardware.json', result)
    normalized = _digest(output / 'hardware.json')

    summary = dict(status=quality, mode=result['mode'], vendor=result['vendor'],
                   collector=result['collector'], target_label=probe.get('target_label'),
                   device_count=len(probe['devices']), sample_count=len(samples),
                   error_count=len(errors), final_status=statuses[-1] if statuses else None,
                   returncode=dict(probe=probe_process.returncode,
                                   sample=sample_process.returncode if sample_process else None),
                   tool=dict(command=tool, version=version), source=source,
                   raw=raw_paths, normalized=normalized, spec_sha256=identity(config_path)['sha256'],
                   scope=SCOPE)
    _write_json(output / 'collection.json', summary)
    return summary
