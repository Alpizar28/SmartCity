"""Operaciones explícitas sobre el proyecto Compose propio smartcity-final.

No ejecuta down -v, limpiezas globales ni comandos sobre bases compartidas.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
from io import StringIO
from itertools import islice
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from final.batch import finite_number

SAFE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$')

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GENERATION = ROOT / 'data/final'
DEFAULT_SPARK_OUTPUT = ROOT / 'data/spark-cluster'
DEFAULT_BATCH_REPORT = ROOT / 'data/reportes-local/batch.json'
DEFAULT_ACTIVITY_REPORT = ROOT / 'data/reportes-local/batch-activity.json'
HDFS_OBSERVATIONS = '/smartcity/final/observations.jsonl'
CSV_FIELDS = ('_id', 'source_id', 'measurement_type', 'station_id', 'station_name',
              'channel_id', 'source_day', 'observed_at', 'zone_id', 'value', 'unit', 'data_origin')


def generation_mount_name(generation, root=None):
    resolved = Path(generation).resolve()
    data_root = (Path(root if root is not None else ROOT) / 'data').resolve()
    if resolved.parent != data_root:
        raise ValueError('Generation must be a directory directly under data/')
    if not SAFE_NAME.match(resolved.name):
        raise ValueError('Unsafe generation directory name')
    return resolved.name


def compose(*args, capture=True, timeout=1800, extra_env=None, input_text=None):
    credential_path = ROOT / '.cache/final-password'
    credential_path.parent.mkdir(exist_ok=True)
    if not credential_path.exists():
        import secrets
        with credential_path.open('x') as stream:
            stream.write(secrets.token_urlsafe(32))
        credential_path.chmod(0o600)
    key = ROOT / '.cache/final-repl-key'
    if not key.exists():
        import base64
        with key.open('x') as stream:
            stream.write(base64.b64encode(os.urandom(48)).decode())
        key.chmod(0o600)
    env = dict(os.environ)
    env.update({'SMARTCITY_FINAL_PASSWORD': credential_path.read_text(), 'SMARTCITY_REPL_KEY': key.read_text(),
                'SMARTCITY_UID': str(os.getuid()), 'SMARTCITY_GID': str(os.getgid())})
    if extra_env:
        env.update(extra_env)
    return subprocess.run(['docker', 'compose', '-f', str(ROOT / 'final/compose.yaml'), *args],
                          cwd=ROOT, env=env, encoding='utf-8', capture_output=capture,
                          check=True, timeout=timeout, input=input_text)


def hdfs(*args, input_text=None):
    return compose('exec', '-T', 'namenode', 'hdfs', *args, input_text=input_text).stdout


def sha256_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def hdfs_sha256(path):
    # El contenido no pasa por el host ni por el driver. pipefail detecta errores del cat.
    result = compose('exec', '-T', 'namenode', 'bash', '-o', 'pipefail', '-c',
                     'hdfs dfs -cat "$1" | sha256sum', 'smartcity-sha256', path).stdout.split()
    if not result or not re.fullmatch(r'[a-f0-9]{64}', result[0]):
        raise ValueError('Missing SHA-256 for HDFS content: ' + path)
    return result[0]


def checked_input(generation, filename, contract):
    name = generation_mount_name(generation)
    manifest = json.loads((generation / 'manifest.json').read_text())
    if manifest.get('status') != 'PREPARED' or manifest.get('contract', manifest.get('schema_version')) != contract:
        raise ValueError('Unexpected or unsealed generation')
    path = generation / filename
    if path.is_symlink() or (generation / 'manifest.json').is_symlink():
        raise ValueError('Expected local files inside the generation')
    if sha256_file(path) != manifest['output_hashes'][filename]:
        raise ValueError('Changed generation')
    return name, manifest


def upload(generation):
    name, manifest = checked_input(generation, 'observations.jsonl', 'smartcity-analytics-v1')
    report = hdfs('dfsadmin', '-report')
    if 'Live datanodes (2)' not in report:
        raise ValueError('Both DataNodes must be live')
    hdfs('dfs', '-mkdir', '-p', '/smartcity/final')
    # Sin -f, HDFS no sobrescribe la carga existente.
    hdfs('dfs', '-put', f'/inputs/{name}/observations.jsonl', '/smartcity/final/observations.jsonl')
    hdfs('dfs', '-put', f'/inputs/{name}/manifest.json', '/smartcity/final/manifest.json')
    hdfs('dfs', '-setrep', '-w', '2', '/smartcity/final/observations.jsonl')
    return {'status': 'PASS', 'datanodes': report,
            'files': hdfs('dfs', '-ls', '/smartcity/final'),
            'blocks': hdfs('fsck', '/smartcity/final/observations.jsonl', '-files', '-blocks', '-locations'),
            'input_sha256': manifest['output_hashes']['observations.jsonl'],
            'limits': 'Two containers on one host, permissions disabled only in isolated network'}


def upload_energy(generation):
    name, manifest = checked_input(generation, 'energy.jsonl', 'smartcity-energy-v1')
    scenarios = {('MAD-ENERGY', 'Madrid', 'month'): 'madrid-monthly',
                 ('LON-ENERGY', 'London', '30min'): 'london-half-hour'}
    metadata = tuple(manifest.get(key) for key in ('source_id', 'city', 'granularity'))
    if (metadata not in scenarios or manifest.get('unit') != 'kWh'
            or manifest.get('data_origin') != 'observed'):
        raise ValueError('Invalid energy scenario')
    parent = '/smartcity/energy/' + scenarios[metadata]
    destination = f'{parent}/{name}'
    hdfs('dfs', '-mkdir', '-p', parent)
    # Reservar un directorio nuevo; el manifiesto se publica al final.
    hdfs('dfs', '-mkdir', destination)
    for filename in ('energy.jsonl', 'manifest.json'):
        hdfs('dfs', '-put', f'/inputs/{name}/{filename}', f'{destination}/{filename}')
    return {'status': 'UPLOADED', 'destination': destination,
            'input_sha256': manifest['output_hashes']['energy.jsonl']}


def write_csv_sample(lines, stream, limit):
    if not 1 <= limit <= 1000:
        raise ValueError('CSV sample limit must be 1..1000')
    writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
    writer.writeheader()
    count = 0
    for line in islice(lines, limit):
        row = json.loads(line)
        if not finite_number(row.get('value')):
            raise ValueError('Invalid sample value')
        writer.writerow({key: row[key] for key in CSV_FIELDS})
        count += 1
    if not count:
        raise ValueError('Empty CSV sample')
    return count


def upload_csv(generation, limit):
    _, manifest = checked_input(generation, 'observations.jsonl', 'smartcity-analytics-v1')
    sample = StringIO(newline='')
    with (generation / 'observations.jsonl').open(encoding='utf-8') as source:
        count = write_csv_sample(source, sample, limit)
    text = sample.getvalue()
    destination = f'/smartcity/exports/observations-{uuid4().hex}.csv'
    hdfs('dfs', '-mkdir', '-p', '/smartcity/exports')
    hdfs('dfs', '-put', '-', destination, input_text=text)
    return {'status': 'UPLOADED', 'destination': destination, 'rows': count,
            'selection': 'first rows of the sealed observations JSONL, not a representative sample',
            'input_sha256': manifest['output_hashes']['observations.jsonl'],
            'csv_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


def demo_hdfs():
    run = uuid4().hex
    directory = f'/smartcity/demo/{run}'
    remote = f'{directory}/demo.csv'
    recovered = f'/tmp/smartcity-demo-{run}.csv'
    content = 'sensor_id,value,unit\nfixture-A,10,degC\n'
    sha = hashlib.sha256(content.encode('utf-8')).hexdigest()
    hdfs('dfs', '-mkdir', '-p', '/smartcity/demo')
    hdfs('dfs', '-mkdir', directory)
    hdfs('dfs', '-put', '-', remote, input_text=content)
    listing = hdfs('dfs', '-ls', directory)
    preview = hdfs('dfs', '-cat', remote)
    hdfs('dfs', '-get', remote, recovered)
    checksum = compose('exec', '-T', 'namenode', 'sha256sum', recovered).stdout.split()[0]
    if preview != content or checksum != sha:
        raise ValueError('HDFS demo round-trip mismatch; demo file retained')
    hdfs('dfs', '-rm', remote)
    return {'status': 'PASS', 'listing': listing, 'preview': preview, 'sha256': sha,
            'recovered_in_namenode': recovered, 'removed_demo_file': remote}


def batch(activity=False, *, analytics=False):
    job = 'analytics' if analytics else ('activity' if activity else 'counts')
    mapper = {'analytics': 'map-analytics', 'activity': 'map-activity', 'counts': 'map'}[job]
    reducer = 'reduce-analytics' if analytics else 'reduce'
    destination = f'/smartcity/batch-{job}-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
    if analytics:
        uploaded = json.loads(hdfs('dfs', '-cat', '/smartcity/final/manifest.json'))
        if uploaded.get('status') != 'PREPARED' or uploaded.get('contract') != 'smartcity-analytics-v1':
            raise ValueError('Unexpected HDFS input manifest')
        input_sha256 = uploaded['output_hashes']['observations.jsonl']
    result = compose('exec', '-T', '-e', 'HADOOP_HEAPSIZE_MAX=256', 'namenode', 'hadoop', 'jar',
        '/opt/hadoop/share/hadoop/tools/lib/hadoop-streaming-3.4.1.jar',
        '-D', 'mapreduce.framework.name=local', '-D', 'mapreduce.job.reduces=1',
        '-D', 'mapreduce.map.java.opts=-Xmx128m', '-D', 'mapreduce.reduce.java.opts=-Xmx128m',
        '-D', 'mapreduce.local.map.tasks.maximum=1',
        '-D', 'mapreduce.task.io.sort.mb=16',
        '-files', '/jobs/batch.py', '-input', HDFS_OBSERVATIONS, '-cmdenv', 'PYTHONIOENCODING=UTF-8',
        '-output', destination, '-mapper', f'/usr/bin/python batch.py {mapper}',
        '-reducer', f'/usr/bin/python batch.py {reducer}')
    report = {'status': 'EXECUTED', 'mode': 'Hadoop MapReduce local framework, HDFS distributed storage',
            'stdout': result.stdout, 'stderr': result.stderr,
            'destination': destination}
    if analytics:
        report.update(input_sha256=input_sha256, format='smartcity-hadoop-analytics-v1',
                      result_pattern=destination + '/part-*', input=HDFS_OBSERVATIONS,
                      batch_code_sha256=sha256_file(Path(__file__).with_name('batch.py')))
    else:
        report['counts'] = hdfs('dfs', '-cat', destination + '/part-*')
    return report


def spark_energy_paths(madrid=None, london=None):
    paths = {}
    for key, name, scenario in [('madrid', madrid, 'madrid-monthly'), ('london', london, 'london-half-hour')]:
        if name is not None:
            if not SAFE_NAME.fullmatch(name):
                raise ValueError('Expected an energy generation name, not a path')
            paths[key] = f'/smartcity/energy/{scenario}/{name}'
    return paths


def check_spark_inputs(generation, madrid=None, london=None):
    inputs = {'observations': (HDFS_OBSERVATIONS, 'smartcity-analytics-v1')}
    inputs.update({key: (path + '/energy.jsonl', 'smartcity-energy-v1')
                   for key, path in spark_energy_paths(madrid, london).items()})
    result = {}
    for key, (path, contract) in inputs.items():
        manifest_text = hdfs('dfs', '-cat', path.rsplit('/', 1)[0] + '/manifest.json')
        manifest = json.loads(manifest_text)
        if manifest.get('status') != 'PREPARED' or manifest.get('contract', manifest.get('schema_version')) != contract:
            raise ValueError('Unexpected HDFS manifest: ' + path)
        if key == 'observations' and manifest != json.loads((generation / 'manifest.json').read_bytes()):
            raise ValueError('HDFS manifest differs from the local generation')
        declared = manifest['output_hashes'][path.rsplit('/', 1)[-1]]
        actual = hdfs_sha256(path)
        if actual != declared:
            raise ValueError(f'HDFS content SHA-256 mismatch: {path}; declared {declared}, actual {actual}')
        result[key] = {'path': path, 'sha256': actual,
                       'manifest_sha256': hashlib.sha256(manifest_text.encode('utf-8')).hexdigest()}
    return {'status': 'PASS', 'inputs': result}


def spark_options(generation, output, min_records, madrid=None, london=None, event_log=False, supplement=None):
    env = {'SMARTCITY_GENERATION_NAME': generation_mount_name(generation),
           'SMARTCITY_SPARK_OUTPUT_NAME': generation_mount_name(output),
           'SMARTCITY_MIN_RECORDS': str(min_records)}
    options = []
    for key, path in spark_energy_paths(madrid, london).items():
        options += ['-e', f'SMARTCITY_ENERGY_{key.upper()}=hdfs://namenode:9000{path}']
    if event_log:
        options += ['-e', 'SMARTCITY_SPARK_EVENT_LOG=1']
    if supplement is not None:
        options += ['-e', 'SMARTCITY_SUPPLEMENT=/outputs/' + generation_mount_name(supplement)]
    return env, options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['up', 'upload', 'upload-csv', 'upload-energy', 'demo-hdfs',
                                           'batch', 'batch-activity', 'batch-analytics', 'spark', 'spark-check-inputs', 'status', 'stop'])
    parser.add_argument('--generation', type=Path, default=DEFAULT_GENERATION)
    parser.add_argument('--spark-output', type=Path, default=DEFAULT_SPARK_OUTPUT)
    parser.add_argument('--min-records', type=int, default=1_000_000)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--csv-limit', type=int, default=100)
    parser.add_argument('--energy-madrid', metavar='GENERATION', help='HDFS Madrid monthly generation name')
    parser.add_argument('--energy-london', metavar='GENERATION', help='HDFS London half-hour generation name')
    parser.add_argument('--spark-event-log', action='store_true', help='Keep Spark event log in a new sibling directory')
    parser.add_argument('--supplement', type=Path, help='Local sealed generation directly under data/')
    args = parser.parse_args()
    if args.action not in ('spark', 'spark-check-inputs') and (args.energy_madrid is not None or args.energy_london is not None):
        parser.error('Energy options apply only to spark or spark-check-inputs')
    if args.action != 'spark' and args.spark_event_log:
        parser.error('--spark-event-log applies only to spark')
    if args.action != 'spark' and args.supplement is not None:
        parser.error('--supplement applies only to spark')
    if args.action == 'up':
        compose('up', '-d', 'namenode', 'datanode1', 'datanode2', 'spark-master',
                'spark-worker1', 'spark-worker2', 'postgres', 'mongo1', 'mongo2',
                'mongo-arbiter', capture=False)
        return
    if args.action == 'stop':
        compose('stop', capture=False)
        return
    if args.action == 'status':
        print(compose('ps').stdout)
        return
    if args.report is None or args.report.exists():
        parser.error('A new --report path is required before executing this action')
    if args.action == 'upload':
        result = upload(args.generation)
    elif args.action == 'upload-csv':
        result = upload_csv(args.generation, args.csv_limit)
    elif args.action == 'upload-energy':
        result = upload_energy(args.generation)
    elif args.action == 'demo-hdfs':
        result = demo_hdfs()
    elif args.action in ('batch', 'batch-activity', 'batch-analytics'):
        result = batch(activity=args.action == 'batch-activity', analytics=args.action == 'batch-analytics')
    elif args.action == 'spark-check-inputs':
        result = check_spark_inputs(args.generation, args.energy_madrid, args.energy_london)
    else:
        if args.min_records < 1:
            parser.error('--min-records must be at least 1')
        env, options = spark_options(args.generation, args.spark_output, args.min_records,
                                     args.energy_madrid, args.energy_london, args.spark_event_log, args.supplement)
        process = compose('run', '--rm', '--use-aliases', *options, 'spark-driver', timeout=2400, extra_env=env)
        result = {'status': 'EXECUTED', 'stdout': process.stdout, 'stderr': process.stderr}
    result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
    with args.report.open('x') as stream:
        json.dump(result, stream, indent=2)
    print('Evidence:', args.report)


if __name__ == '__main__':
    main()
