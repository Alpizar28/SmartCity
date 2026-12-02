"""Compare equivalent counts from the four published SmartCity engines."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from laboratorio.manage import DEFAULT_BATCH_REPORT, DEFAULT_GENERATION, DEFAULT_SPARK_OUTPUT, hdfs
from sprint1.almacenamiento.mongo import primary
from sprint1.almacenamiento.postgres import connection

KEYS = ('source_id', 'measurement_type', 'unit')


def compare(generation, spark_output, batch_report):
    manifest_bytes = (generation / 'manifest.json').read_bytes()
    manifest = json.loads(manifest_bytes)
    input_sha = manifest['output_hashes']['observations.jsonl']
    if hdfs('dfs', '-cat', '/smartcity/final/manifest.json').encode() != manifest_bytes:
        raise ValueError('The HDFS input manifest does not match the local generation')
    expected = {(kind.split(':', 1)[0], kind, entry['unit']): entry['count']
                for kind, entry in manifest['reference_by_measurement'].items()}
    if sum(expected.values()) != manifest['count']:
        raise ValueError('Manifest counts do not reconcile')

    batch = json.loads(batch_report.read_bytes())
    counts = hdfs('dfs', '-cat', batch['destination'] + '/part-*')
    if counts != batch['counts']:
        raise ValueError('The Hadoop report does not match the HDFS output')
    hadoop_counts = {tuple(key.split('|')): int(n)
                     for key, n in (line.split('\t') for line in counts.splitlines())}

    summary_bytes = (spark_output / 'summary.json').read_bytes()
    spark = json.loads(summary_bytes)
    if spark['status'] != 'PASS' or spark['input_manifest_sha256'] != hashlib.sha256(manifest_bytes).hexdigest():
        raise ValueError('Spark did not publish the expected generation')
    spark_counts = {tuple(row[k] for k in KEYS): row['count'] for row in spark['categories']}

    mongo_group = {'$group': {'_id': {key: '$' + key for key in KEYS}, 'count': {'$sum': 1}}}
    with connection(readonly=True) as pg, primary() as mongo:
        db = mongo.smartcity_final
        fingerprint = hashlib.sha256(summary_bytes).hexdigest()
        if pg.execute('SELECT fingerprint FROM analytics.runs').fetchall() != [(fingerprint,)]:
            raise ValueError('PostgreSQL publication does not match Spark')
        if not db.runs.find_one({'_id': input_sha, 'count': manifest['count']}):
            raise ValueError('MongoDB publication does not match the input')

        pg_seconds, mongo_seconds = [], []
        for _ in range(3):
            started = perf_counter()
            rows = pg.execute('''SELECT source_id, measurement_type, unit, SUM(count)
                                 FROM analytics.hourly GROUP BY source_id, measurement_type, unit''').fetchall()
            pg_seconds.append(perf_counter() - started)
            if {row[:3]: int(row[3]) for row in rows} != expected:
                raise ValueError('PostgreSQL counts differ from the manifest')

            started = perf_counter()
            docs = list(db.observations.aggregate([mongo_group], maxTimeMS=120_000))
            mongo_seconds.append(perf_counter() - started)
            if {tuple(doc['_id'][key] for key in KEYS): doc['count'] for doc in docs} != expected:
                raise ValueError('MongoDB counts differ from the manifest')

    if hadoop_counts != expected or spark_counts != expected:
        raise ValueError('Hadoop or Spark counts differ from the manifest')
    return {
        'status': 'PASS',
        'input_sha256': input_sha,
        'total': manifest['count'],
        'groups': [dict(zip(KEYS, key), count=expected[key]) for key in sorted(expected)],
        'query_median_seconds': {'postgres_materialized_hourly': median(pg_seconds),
                                 'mongo_observations': median(mongo_seconds)},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generation', type=Path, default=DEFAULT_GENERATION)
    parser.add_argument('--spark-output', type=Path, default=DEFAULT_SPARK_OUTPUT)
    parser.add_argument('--hadoop-report', type=Path, default=DEFAULT_BATCH_REPORT)
    args = parser.parse_args()
    print(json.dumps(compare(args.generation, args.spark_output, args.hadoop_report), indent=2))
