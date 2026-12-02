"""Count the same raw observations in four engines using an isolated Compose project."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
from statistics import median
import subprocess
from time import perf_counter
from uuid import uuid4

from laboratorio.verificacion.compare import KEYS
from laboratorio.manage import DEFAULT_GENERATION, compose, hdfs
from sprint1.almacenamiento.mongo import primary, replica_ports
from sprint1.almacenamiento.postgres import connection

SOURCES = ('MAD-AIR', 'MAD-METEO', 'MAD-TRAFFIC')
PER_SOURCE = 10_000
RUNS = 3
COUNT_SQL = '''SELECT source_id, measurement_type, unit, COUNT(*) AS n
               FROM observations GROUP BY source_id, measurement_type, unit'''


def sample(path):
    observations, seen = [], Counter()
    with path.open() as lines:
        for line in lines:
            row = json.loads(line)
            source = row['source_id']
            if source in SOURCES and seen[source] < PER_SOURCE:
                observations.append({key: row[key] for key in KEYS})
                seen[source] += 1
                if len(observations) == PER_SOURCE * len(SOURCES):
                    return observations
    raise ValueError('The benchmark needs at least 10,000 observations from each Madrid source')


def validate_targets():
    if not os.environ.get('COMPOSE_PROJECT_NAME'):
        raise ValueError('Set COMPOSE_PROJECT_NAME to the isolated Compose project')
    ports = (os.environ.get('SMARTCITY_POSTGRES_PORT', '55446'), *replica_ports())
    for service, internal, host in zip(('postgres', 'mongo1', 'mongo2'), (5432, 27017, 27017), ports):
        if compose('port', service, str(internal)).stdout.strip() != f'127.0.0.1:{host}':
            raise ValueError(f'{service} client port does not match the selected Compose project')


def time_counts(query, expected):
    timings = []
    for _ in range(RUNS):
        started = perf_counter()
        counts = query()
        timings.append(perf_counter() - started)
        if counts != expected:
            raise ValueError('An engine returned counts different from the input reference')
    return timings


def postgres(rows, expected):
    with connection() as pg:
        started = perf_counter()
        pg.execute('CREATE TEMP TABLE observations(source_id text, measurement_type text, unit text)')
        with pg.cursor().copy('COPY pg_temp.observations FROM STDIN') as copy:
            for row in rows:
                copy.write_row(tuple(row[key] for key in KEYS))
        pg.commit()
        load = perf_counter() - started
        timings = time_counts(lambda: {row[:3]: row[3] for row in pg.execute(COUNT_SQL).fetchall()}, expected)
    return load, timings


def mongo(rows, expected, token):
    with primary() as client:
        db = client['smartcity_benchmark_' + token]
        collection = db.create_collection('observations')
        group = {'$group': {'_id': {key: '$' + key for key in KEYS}, 'n': {'$sum': 1}}}
        try:
            started = perf_counter()
            collection.insert_many([row.copy() for row in rows])
            load = perf_counter() - started
            timings = time_counts(lambda: {tuple(doc['_id'][k] for k in KEYS): doc['n']
                                           for doc in collection.aggregate([group])}, expected)
        finally:
            collection.drop()
    return load, timings


def hadoop(input_path, folder, expected):
    outputs = iter(f'{folder}/count-{run}' for run in range(RUNS))

    def run():
        output = next(outputs)
        compose('exec', '-T', '-e', 'HADOOP_HEAPSIZE_MAX=256', 'namenode', 'hadoop', 'jar',
                '/opt/hadoop/share/hadoop/tools/lib/hadoop-streaming-3.4.1.jar',
                '-D', 'mapreduce.framework.name=local', '-D', 'mapreduce.job.reduces=1',
                '-D', 'mapreduce.task.io.sort.mb=16', '-files', '/jobs/consultas/consultas_hadoop.py',
                '-input', input_path, '-output', output,
                '-mapper', '/usr/bin/python consultas_hadoop.py map',
                '-reducer', '/usr/bin/python consultas_hadoop.py reduce')
        lines = hdfs('dfs', '-cat', f'{output}/part-*').splitlines()
        return {tuple(key.split('|')): int(n) for key, n in (line.split('\t') for line in lines)}

    return time_counts(run, expected)


def spark(input_path, expected):
    result = compose('run', '--rm', '--use-aliases', 'spark-driver', '/opt/spark/bin/spark-submit',
                     '--master', 'spark://spark-master:7077', '--executor-memory', '1g',
                     '--conf', 'spark.cores.max=2', '--conf', 'spark.driver.host=spark-driver',
                     '--conf', 'spark.sql.shuffle.partitions=2',
                     '/jobs/sprint2/verificacion/benchmark_spark.py', 'hdfs://namenode:9000' + input_path,
                     COUNT_SQL, str(RUNS), *KEYS)
    line = next(line for line in result.stdout.splitlines() if line.startswith('BENCHMARK '))
    report = json.loads(line.removeprefix('BENCHMARK '))
    if len(report['counts']) != RUNS or any({tuple(row[:3]): row[3] for row in run} != expected
                                          for run in report['counts']):
        raise ValueError('Spark counts differ from the input reference')
    return report['query_seconds']


def benchmark(generation):
    validate_targets()
    rows = sample(generation / 'observations.jsonl')
    expected = Counter(tuple(row[key] for key in KEYS) for row in rows)
    payload = ''.join(json.dumps(row, separators=(',', ':')) + '\n' for row in rows)
    token = uuid4().hex
    folder = f'/smartcity/benchmark-{token}'
    input_path = folder + '/observations.jsonl'
    pg_load, pg_times = postgres(rows, expected)
    mongo_load, mongo_times = mongo(rows, expected, token)
    started = perf_counter()
    hdfs('dfs', '-mkdir', folder)
    hdfs('dfs', '-put', '-', input_path, input_text=payload)
    hdfs_load = perf_counter() - started
    hadoop_times = hadoop(input_path, folder, expected)
    spark_times = spark(input_path, expected)
    hdfs('dfs', '-rm', '-r', folder)
    return {
        'status': 'PASS',
        'sample_sha256': hashlib.sha256(payload.encode()).hexdigest(),
        'records': len(rows),
        'groups': [dict(zip(KEYS, key), count=expected[key]) for key in sorted(expected)],
        'load_seconds': {'postgres': pg_load, 'mongo': mongo_load, 'shared_hdfs_upload': hdfs_load},
        'query_seconds': {name: {'runs': runs, 'median': median(runs), 'min': min(runs), 'max': max(runs)}
                          for name, runs in (('postgres', pg_times), ('mongo', mongo_times),
                                             ('hadoop', hadoop_times), ('spark', spark_times))},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generation', type=Path, default=DEFAULT_GENERATION)
    try:
        print(json.dumps(benchmark(parser.parse_args().generation), indent=2))
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr or error.stdout or str(error)) from error
