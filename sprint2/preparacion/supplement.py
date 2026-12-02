"""Fuentes pequeñas separadas del lote principal. Ver docs/fuentes-complementarias.md."""
import argparse
from collections import Counter
import csv
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import re

CONTRACT = 'smartcity-supplement-v1'
MAX_BYTES = 2 * 1024 * 1024
NOAA_URL = ('https://gml.noaa.gov/aftp/data/trace_gases/co2/in-situ/surface/txt/'
            'co2_mlo_surface-insitu_1_ccgg_MonthlyData.txt')
CHICAGO_URL = ('https://data.cityofchicago.org/resource/ajtu-isnz.csv?%24select=trip_id%2Ctrip_seconds%2C'
               'trip_start_timestamp%2Cpickup_community_area%2Cdropoff_community_area&%24where='
               'trip_start_timestamp+%3E%3D+%272024-01-15T12%3A00%3A00%27+AND+trip_start_timestamp+'
               '%3C+%272024-01-15T14%3A00%3A00%27&%24order=trip_id&%24limit=3000')
SOURCES = {
    'NOAA-MLO': ('environment_co2_monthly', 'Mauna Loa', 'ppm', 'month', NOAA_URL, 'CC0-1.0'),
    'CHI-TAXI': ('mobility_travel_daily', 'Chicago', 'min', 'day', CHICAGO_URL,
                 'https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html'),
}


def small_bytes(path):
    with path.open('rb') as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f'Supplement file exceeds {MAX_BYTES} bytes: {path.name}')
    return data


def normalize(text, source):
    if source == 'NOAA-MLO':
        if not any(line.startswith('# value:units : micromol mol-1') for line in text.splitlines()):
            raise ValueError('Unrecognized NOAA concentration unit')
        lines = [line.split() for line in text.splitlines() if line.strip() and not line.startswith('#')]
        header, *values = lines
        if not {'site_code', 'datetime', 'value', 'nvalue', 'qcflag'} <= set(header):
            raise ValueError('Missing NOAA columns')
        rows = (dict(zip(header, row, strict=True)) for row in values)
    else:
        rows = csv.DictReader(io.StringIO(text))
        if not {'trip_id', 'trip_seconds', 'trip_start_timestamp', 'pickup_community_area',
                'dropoff_community_area'} <= set(rows.fieldnames or []):
            raise ValueError('Missing Chicago columns')
    accepted, omitted = {}, Counter()
    for row in rows:
        try:
            if source == 'NOAA-MLO':
                if row['site_code'] != 'MLO' or row['qcflag'][:2] != '..' or int(row['nvalue']) < 1:
                    raise ValueError
                date = datetime.strptime(row['datetime'], '%Y-%m-%dT00:00:00Z')
                if date.day != 1:
                    raise ValueError
                period, value = date.strftime('%Y-%m'), float(row['value'])
                identity, route = 'MLO:' + period, 'MLO'
            else:
                identity = row['trip_id']
                if not re.fullmatch('[0-9a-f]{40}', identity or ''):
                    raise ValueError
                label = row['trip_start_timestamp']
                date = datetime.fromisoformat(label)
                if not datetime(2024, 1, 15, 12) <= date < datetime(2024, 1, 15, 14):
                    raise ValueError
                a, b = (int(row[key]) for key in ('pickup_community_area', 'dropoff_community_area'))
                if not (1 <= a <= 77 and 1 <= b <= 77):
                    raise ValueError
                period, value, route = date.date().isoformat(), float(row['trip_seconds']) / 60, f'{a}->{b}'
            if not math.isfinite(value) or value <= 0:
                raise ValueError
        except (ValueError, TypeError):
            omitted['invalid_or_outside_selection'] += 1
            continue
        key = hashlib.sha256(f'{source}:{identity}'.encode()).hexdigest()
        entry = dict(_id=key, source_id=source, period=period, route=route, value=value)
        if key in accepted:
            if accepted[key] != entry:
                raise ValueError('Conflicting observation identity: ' + source)
            omitted['duplicate'] += 1
        else:
            accepted[key] = entry
    if not accepted:
        raise ValueError('No valid observations: ' + source)
    return list(accepted.values()), dict(omitted)


def prepare(noaa, chicago, output):
    rows, provenance = [], {}
    for source, path in [('NOAA-MLO', noaa), ('CHI-TAXI', chicago)]:
        raw = small_bytes(path)
        entries, omitted = normalize(raw.decode('utf-8-sig'), source)
        rows.extend(entries)
        _, city, unit, grain, url, license_ref = SOURCES[source]
        periods = [r['period'] for r in entries]
        provenance[source] = dict(url=url, license=license_ref, city=city, unit=unit, granularity=grain,
                                  raw_sha256=hashlib.sha256(raw).hexdigest(), raw_bytes=len(raw), count=len(entries),
                                  period_start=min(periods), period_end=max(periods), omitted=omitted)
    data = ''.join(json.dumps(row, allow_nan=False) + '\n' for row in rows).encode()
    if len(data) > MAX_BYTES:
        raise ValueError('Normalized supplement exceeds size limit')
    manifest = dict(contract=CONTRACT, status='PREPARED', sources=provenance, data_origin='observed',
                    count=len(rows), output_hashes={'supplement.jsonl': hashlib.sha256(data).hexdigest()})
    output.mkdir(parents=True)
    (output / 'supplement.jsonl').write_bytes(data)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


def read_sealed(directory):
    raw = small_bytes(directory / 'manifest.json')
    manifest = json.loads(raw)
    data = small_bytes(directory / 'supplement.jsonl')
    digest = hashlib.sha256(data).hexdigest()
    if (manifest['status'] != 'PREPARED' or manifest['contract'] != CONTRACT or manifest['data_origin'] != 'observed'
            or set(manifest['sources']) != set(SOURCES) or digest != manifest['output_hashes']['supplement.jsonl']):
        raise ValueError('Invalid supplement seal')
    rows = [json.loads(line) for line in data.splitlines()]
    ids, counts = set(), Counter()
    for row in rows:
        source, period, key = row['source_id'], row['period'], row['_id']
        if (source not in SOURCES or not re.fullmatch('[0-9a-f]{64}', key) or key in ids
                or not math.isfinite(row['value']) or row['value'] <= 0):
            raise ValueError('Invalid supplement observation')
        if source == 'NOAA-MLO':
            valid = (datetime.strptime(period, '%Y-%m').strftime('%Y-%m') == period and row['route'] == 'MLO')
        else:
            valid = period == '2024-01-15' and bool(re.fullmatch(r'\d{1,2}->\d{1,2}', row['route'])) and all(
                1 <= int(area) <= 77 for area in row['route'].split('->'))
        if not valid:
            raise ValueError('Invalid supplement period or route')
        ids.add(key)
        counts[source] += 1
    if (len(rows) != manifest['count'] or not all(counts[s] == manifest['sources'][s]['count'] > 0 for s in SOURCES)):
        raise ValueError('Invalid supplement coverage')
    return rows, dict(count=len(rows), input_sha256=digest, manifest_sha256=hashlib.sha256(raw).hexdigest(),
                      sources=manifest['sources'])


def products(spark, directory):
    from pyspark.sql import functions as F

    rows, info = read_sealed(directory)
    frame = spark.createDataFrame([(r['source_id'], r['period'], r['route'], float(r['value'])) for r in rows],
                                  'source_id string, period string, route string, value double')
    result = {}
    for source, (product, city, unit, grain, _, _) in SOURCES.items():
        result[product] = (frame.filter(F.col('source_id') == source).groupBy('source_id', 'period', 'route')
                           .agg(F.count('*').alias('count'), F.sum('value').alias('total_value'), F.avg('value').alias('mean'))
                           .withColumn('city', F.lit(city)).withColumn('unit', F.lit(unit))
                           .withColumn('granularity', F.lit(grain)).withColumn('data_origin', F.lit('derived_from_observed')))
    return result, info


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--noaa', type=Path, required=True)
    parser.add_argument('--chicago', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.noaa, args.chicago, args.output), indent=2))
