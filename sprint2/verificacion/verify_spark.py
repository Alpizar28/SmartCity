"""Verificación de publicaciones Spark, sin escribir en PostgreSQL, MongoDB ni HDFS."""
import argparse
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re

from sprint2.preparacion import supplement
from sprint2.verificacion.huellas import coincide_huella_consulta


def temperature_reference(reference, spark_rows, hadoop_tsv=None):
    expected = reference.get('MAD-METEO:83')
    rows = list(spark_rows)
    if any(row['unit'] != 'degC' for row in rows) or (expected and expected['unit'] != 'degC'):
        raise ValueError('Temperature unit mismatch')
    if not expected:
        if rows or (hadoop_tsv is not None and any(line.startswith('temperature|all|') for line in hadoop_tsv.splitlines())):
            raise ValueError('Unexpected temperature product')
        return 'not_in_input'
    count = sum(row['count'] for row in rows)
    if not count or count != expected['count']:
        raise ValueError('Spark temperature count mismatch')
    total = math.fsum(row['total_value'] for row in rows)
    weighted = math.fsum(row['count'] * row['mean'] for row in rows) / count
    values = [(total, expected['sum']), (weighted, expected['sum'] / count)]
    if hadoop_tsv is not None:
        matches = [line.split('\t') for line in hadoop_tsv.splitlines()
                   if line.startswith('temperature|all|')]
        if len(matches) != 1 or len(matches[0]) != 4:
            raise ValueError('Expected one Hadoop global temperature row')
        key, n, total_hadoop, mean = matches[0]
        if key != 'temperature|all|MAD-METEO:83|degC' or int(n) != count:
            raise ValueError('Hadoop temperature identity/count mismatch')
        values += [(float(total_hadoop), total), (float(mean), weighted)]
    if not all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6) for a, b in values):
        raise ValueError('Temperature sum or weighted mean mismatch')
    return 'manifest_spark_hadoop' if hadoop_tsv is not None else 'manifest_spark'


def energy_reference(directory, scenario, info):
    manifest = (directory / 'manifest.json').read_bytes()
    declared = json.loads(manifest)
    key = 'building_id' if scenario == 'madrid' else 'household_id'
    period = 'period_month' if scenario == 'madrid' else 'interval_end_label'
    ids, entities, periods, zones, natural_keys, pairs = set(), set(), set(), set(), set(), {}
    sha = hashlib.sha256()

    def values():
        with (directory / 'energy.jsonl').open('rb') as stream:
            for line in stream:
                sha.update(line)
                row = json.loads(line)
                if row['_id'] in ids or row['unit'] != 'kWh' or any(row[k] != declared[k] for k in
                        ('source_id', 'city', 'granularity', 'data_origin', 'source_version', 'schema_version')):
                    raise ValueError('Invalid independent energy input: ' + scenario)
                ids.add(row['_id'])
                entities.add(row[key])
                periods.add(row[period])
                natural_key = row[key], row[period]
                if natural_key in natural_keys:
                    raise ValueError('Repeated energy identity: ' + scenario)
                natural_keys.add(natural_key)
                if row['zone_id'] is not None:
                    zones.add(row['zone_id'])
                if scenario == 'london':
                    pair = row[key], row['hour_start_label']
                    slots = pairs.setdefault(pair, set())
                    offset = datetime.fromisoformat(row[period]) - datetime.fromisoformat(pair[1])
                    slots.add(offset)
                yield row['value']

    total = math.fsum(values())
    expected = {'rows': len(ids), 'entities': len(entities), 'periods': len(periods), 'zones': len(zones),
                'first_period': min(periods, default=None), 'last_period': max(periods, default=None),
                'groups': len(periods) if scenario == 'madrid' else len(pairs)}
    if (sha.hexdigest() != declared['output_hashes']['energy.jsonl'] or sha.hexdigest() != info['manifest_input_sha256']
            or hashlib.sha256(manifest).hexdigest() != info['manifest_sha256'] or len(ids) != declared['count']
            or any(info[k] != value for k, value in expected.items())
            or any(slots != {timedelta(minutes=30), timedelta(hours=1)} for slots in pairs.values())
            or not math.isclose(total, info['input_kwh'], rel_tol=1e-9, abs_tol=1e-6)):
        raise ValueError('Independent energy reference mismatch: ' + scenario)
    return expected


def verify_supplement(directory, output, expected, indicators):
    import pyarrow.parquet as pq

    rows, info = supplement.read_sealed(directory)
    if info != expected:
        raise ValueError('Supplement generation mismatch')
    kpis = {'NOAA-MLO': 'mean_co2', 'CHI-TAXI': 'mean_travel_time'}
    for source, (product, city, unit, grain, _, _) in supplement.SOURCES.items():
        groups = {}
        for row in rows:
            if row['source_id'] == source:
                groups.setdefault((row['period'], row['route']), []).append(row['value'])
        actual = pq.read_table(output / product).to_pylist()
        if len(actual) != len(groups):
            raise ValueError('Supplement aggregate coverage mismatch: ' + product)
        total, count = 0., 0
        periods = [key[0] for key in groups]
        for row in actual:
            values = groups.pop((row['period'], row['route']), [])
            subtotal = math.fsum(values)
            if (not values or row['count'] != len(values)
                    or (row['source_id'], row['city'], row['unit'], row['granularity'], row['data_origin'])
                    != (source, city, unit, grain, 'derived_from_observed')
                    or not math.isclose(row['total_value'], subtotal)
                    or not math.isclose(row['mean'], subtotal / len(values))):
                raise ValueError('Supplement aggregate mismatch: ' + product)
            total += subtotal
            count += len(values)
        kpi = indicators[kpis[source]]
        if ((kpi['city'], kpi['source_id'], kpi['unit'], kpi['product'], kpi['period_start'], kpi['period_end'])
                != (city, source, unit, product, min(periods), max(periods)) or kpi['status'] != 'available'
                or not math.isclose(kpi['value'], total / count)):
            raise ValueError('SP10 supplement mismatch: ' + product)
    return {'status': 'independent_jsonl_and_parquet_reconciled', 'count': info['count']}


def verify_products(generation, output, hadoop_report=None, hadoop_tsv=None, *, verify_hadoop_hdfs=False,
                    energy_dirs=None, supplement_dir=None):
    import pyarrow.parquet as pq

    manifest_file = generation / 'manifest.json'
    manifest = json.loads(manifest_file.read_bytes())
    summary = json.loads((output / 'summary.json').read_text())
    if (summary['status'] not in ('PASS', 'PASS_SAMPLE') or summary['input_records'] != manifest['count']
            or summary['unique_ids'] != manifest['count'] or not summary['independent_reference_verified']
            or summary['input_manifest_sha256'] != hashlib.sha256(manifest_file.read_bytes()).hexdigest()):
        raise ValueError('Spark generation does not match the manifest')
    if not coincide_huella_consulta('consultas_spark.py', summary['code_sha256']):
        raise ValueError('Spark job changed since execution')
    modules = summary['module_sha256']
    for name in ('spark_indicators.py', 'spark_energy.py'):
        if not coincide_huella_consulta(name, modules[name]):
            raise ValueError('Spark module changed since execution: ' + name)
    if modules['supplement.py'] != hashlib.sha256(Path(supplement.__file__).read_bytes()).hexdigest():
        raise ValueError('Spark module changed since execution: supplement.py')
    for name, product in summary['products'].items():
        fragments = pq.ParquetDataset(output / name).fragments
        if not fragments:
            raise ValueError('No published Parquet files: ' + name)
        count = sum(fragment.metadata.num_rows for fragment in fragments)
        if count != product['rows']:
            raise ValueError('Spark Parquet count mismatch: ' + name)
    if (hadoop_report is None) != (hadoop_tsv is None):
        raise ValueError('Supply both the Hadoop analytics report and its part output')
    if verify_hadoop_hdfs and hadoop_report is None:
        raise ValueError('HDFS verification also requires the Hadoop report and TSV')
    if hadoop_report is not None:
        report = json.loads(hadoop_report.read_text())
        if (report.get('status') != 'EXECUTED' or report.get('format') != 'smartcity-hadoop-analytics-v1'
                or report.get('input_sha256') != manifest['output_hashes']['observations.jsonl']
                or not coincide_huella_consulta('consultas_hadoop.py', report.get('batch_code_sha256'))):
            raise ValueError('Hadoop used a different generation or code version')
        if verify_hadoop_hdfs:
            from laboratorio.manage import hdfs_sha256, sha256_file

            destination = report.get('destination', '')
            if (not re.fullmatch(r'/smartcity/batch-analytics-\d{8}T\d{6}', destination)
                    or report.get('result_pattern') != destination + '/part-*'):
                raise ValueError('Unexpected Hadoop result path')
            if hdfs_sha256(report['result_pattern']) != sha256_file(hadoop_tsv):
                raise ValueError('Hadoop TSV does not match HDFS part output')
        hadoop_tsv = hadoop_tsv.read_text()
    temp = pq.read_table(output / 'environment_daily', columns=['count', 'total_value', 'mean', 'unit'],
                         filters=[('measurement_type', '=', 'MAD-METEO:83')]).to_pylist()
    result = {'run_status': summary['status'], 'input_records': summary['input_records'],
              'parquet_products_counted': len(summary['products']),
              'temperature': temperature_reference(manifest['reference_by_measurement'], temp, hadoop_tsv),
              'hadoop_tsv_integrity': ('hdfs_bytes_verified' if verify_hadoop_hdfs else
                                       'external_not_verified' if hadoop_tsv is not None else 'not_requested')}
    indicators = pq.read_table(output / 'SP10_indicators').to_pylist()
    if (not indicators or len(indicators) != summary['products']['SP10_indicators']['rows']
            or len({row['indicator'] for row in indicators}) != len(indicators) or any(
                not ((row['status'] == 'available' and row['value'] is not None and math.isfinite(row['value']))
                     or (row['status'] == 'not_available' and row['value'] is None)) for row in indicators)):
        raise ValueError('Invalid SP10 indicators')
    if supplement_dir is not None:
        result['supplement'] = verify_supplement(supplement_dir, output, summary.get('supplement'),
                                                 {row['indicator']: row for row in indicators})
    elif summary.get('supplement') is not None:
        result['supplement'] = {'status': 'reference_not_supplied'}
    for name, info in summary['energy'].items():
        if info['status'] == 'not_requested':
            if name in (energy_dirs or {}):
                raise ValueError('Energy reference supplied but product was not generated: ' + name)
            result[name] = 'not_requested'
            continue
        if name == 'madrid':
            file, n = 'energy_madrid_monthly', 'records'
        else:
            file, n = 'energy_london_household_hours', 'intervals'
        rows = pq.read_table(output / file, columns=[n, 'total_kwh', 'unit']).to_pylist()
        if (len(rows) != info['groups'] or any(row['unit'] != 'kWh' for row in rows)
                or sum(row[n] for row in rows) != info['rows']
                or (name == 'london' and any(row[n] != 2 for row in rows))
                or not math.isclose(math.fsum(row['total_kwh'] for row in rows), info['input_kwh'], rel_tol=1e-9, abs_tol=1e-6)):
            raise ValueError('Energy publication mismatch: ' + name)
        result[name] = 'parquet_reconciled'
        if name in (energy_dirs or {}):
            result[name] = {'status': 'independent_jsonl_and_parquet_reconciled',
                            **energy_reference(energy_dirs[name], name, info)}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generation', type=Path, required=True)
    parser.add_argument('--spark-output', type=Path, required=True)
    parser.add_argument('--hadoop-report', type=Path)
    parser.add_argument('--hadoop-tsv', type=Path)
    parser.add_argument('--verify-hadoop-hdfs', action='store_true')
    parser.add_argument('--energy-madrid', type=Path, help='Local sealed energy generation directory')
    parser.add_argument('--energy-london', type=Path, help='Local sealed energy generation directory')
    parser.add_argument('--supplement', type=Path, help='Local sealed supplementary generation')
    args = parser.parse_args()
    energy = {name: path for name, path in [('madrid', args.energy_madrid), ('london', args.energy_london)] if path}
    print(json.dumps(verify_products(args.generation, args.spark_output, args.hadoop_report, args.hadoop_tsv,
                                     verify_hadoop_hdfs=args.verify_hadoop_hdfs, energy_dirs=energy,
                                     supplement_dir=args.supplement), indent=2))
