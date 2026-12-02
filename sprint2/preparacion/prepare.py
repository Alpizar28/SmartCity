"""Generación analítica nueva: aire 2025–ago2026 + tráfico v2, sin duplicar enero.

Lee el ZIP y el v2 extraído sin modificarlos. Solo escribe una carpeta NUEVA.
No importa datos administrativos ni originales personales de accidentes.
"""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import sqlite3
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'research/datasets/scripts')]
from phase5_contract import (base_document, canonical, digest, hourly_endpoint,
                             numeric, payload_hash, stable_id, validate_document)
from sprint2.consultas import consultas_hadoop
from sprint2.consultas.consultas_hadoop import TRAFFIC_THRESHOLD

CONTRACT = 'smartcity-analytics-v1'
AIR_RAW = 'raw/MAD-AIR-file.attempt1.bin'
METEO_RAW = 'raw/MAD-METEO-file.attempt1.bin'
METEO_UNITS = {'83': 'degC', '86': 'percent'}
METEO_URL = 'https://datos.madrid.es/dataset/300352-0-meteorologicos-horarios'
TRAFFIC_GEO_URL = ('https://datos.madrid.es/dataset/202468-0-intensidad-trafico/resource/'
                   '202468-182-intensidad-trafico-zip')
TRAFFIC_GEO_SHA = '589389d6406ea7fa5a071a9239bdf2e6ef388d7db3e18dd4d8057ac7043ff983'
TRAFFIC_GEO_MONTH = '2025-01'


# Falla si el archivo ya existe.
def seal(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


# Aplana al contrato analítico. En tráfico copia velocidad, ocupación y carga si son válidas.
def flatten(doc, catalogs, source_day, traffic_locations=None):
    station = catalogs['stations'][doc['station_id']]
    row = {'_id': doc['measurement_id'], 'channel_id': doc['channel_id'],
           'station_id': doc['station_id'], 'station_name': station.get('name'),
           'sensor_id': None, 'source_id': doc['source_id'],
           'source_version': doc['source_version'], 'measurement_type': doc['measurement_type'],
           'unit': doc['unit'], 'value': doc['value'],
           'observed_at': doc['observed_at']['$date'], 'original_time': doc['original_time'],
           'source_day': source_day, 'source_year': int(source_day[:4]),
           'source_month': int(source_day[5:7]), 'zone_id': doc['zone_id'],
           'latitude': station.get('latitude'), 'longitude': station.get('longitude'),
           'coordinate_crs': station.get('coordinate_crs'),
           'historical_location_verified': False, 'data_origin': 'observed',
           'input_contract': doc['schema_version'], 'input_payload_hash': doc['payload_hash'],
           'schema_version': CONTRACT, 'raw_reference': doc['raw_reference'],
           'element_type': doc.get('element_type'), 'speed_kmh': None,
           'occupancy_percent': None, 'load_index': None, 'demo_event': False}
    if doc['source_id'] == 'MAD-TRAFFIC':
        if traffic_locations and source_day[:7] == TRAFFIC_GEO_MONTH:
            point = traffic_locations.get(doc['station_id'])
            if point and point[2] == doc.get('element_type'):
                row.update(longitude=point[0], latitude=point[1], coordinate_crs='EPSG:4326',
                           historical_location_verified=True)
        measurements = doc['measurements']
        for original, target in (('vmed', 'speed_kmh'), ('ocupacion', 'occupancy_percent'),
                                 ('carga', 'load_index')):
            if measurements[original]['status'] == 'valid':
                row[target] = measurements[original]['value']
        row['demo_event'] = doc['value'] > TRAFFIC_THRESHOLD
    row['record_hash'] = hashlib.sha256(canonical(row).encode()).hexdigest()
    return row


# Recorre el CSV horario y separa cada hora aceptada de la cuarentena.
def hourly_documents(stream, sha, catalogs, units, source, raw_name):
    meteo = source == 'MAD-METEO'
    reader = csv.DictReader(io.TextIOWrapper(stream, encoding='utf-8-sig'), delimiter=';')
    required = {'PROVINCIA', 'MUNICIPIO', 'ESTACION', 'MAGNITUD', 'PUNTO_MUESTREO', 'ANO', 'MES', 'DIA'}
    required.update(f'{prefix}{hour:02d}' for prefix in ('H', 'V') for hour in range(1, 25))
    if set(reader.fieldnames or []) != required:
        raise ValueError(f'Unexpected raw hourly schema: {source}')
    for position, row in enumerate(reader, 2):
        if meteo and row['MAGNITUD'] not in units:
            continue
        day = datetime(int(row['ANO']), int(row['MES']), int(row['DIA'])).date().isoformat()
        if meteo and day[:4] not in ('2025', '2026'):
            raise ValueError('Meteorology is outside the configured analytics partitions')
        key = [row['ESTACION'], row['MAGNITUD'], row['PUNTO_MUESTREO'] or None]
        for hour in range(1, 25):
            doc = base_document(source, sha, row['ESTACION'], key,
                                hourly_endpoint(day, hour), 'hour_end', 'documented_local')
            doc.update(measurement_type=source + ':' + row['MAGNITUD'],
                       value=numeric(row[f'H{hour:02d}']), unit=units.get(row['MAGNITUD']),
                       unit_status='verified_dictionary', candidate_unit=None,
                       quality_flag=row[f'V{hour:02d}'], source_key=[*key, day, f'H{hour:02d}'],
                       raw_reference={'path': raw_name, 'sha256': sha,
                                      'row': position, 'column': f'H{hour:02d}'},
                       provenance={'value': 'observed', 'observed_at': 'derived', 'ids': 'derived',
                                   'unit': 'derived', 'unit_availability': 'available'})
            if doc['station_id'] not in catalogs['stations']:
                raise ValueError(f'{source} station missing from verified catalog')
            doc['zone_id'] = catalogs['stations'][doc['station_id']]['zone_id']
            reason = 'accepted'
            if doc['time_error']:
                reason = doc['time_error']
            elif doc['quality_flag'] != 'V':
                reason = 'provider_flag'
            elif doc['value'] is None or doc['unit'] is None:
                reason = 'value_or_unit'
            elif meteo and row['MAGNITUD'] == '86' and not 0 <= doc['value'] <= 100:
                reason = 'humidity_out_of_range'
            doc['payload_hash'] = payload_hash(doc)
            if reason == 'accepted':
                if doc['channel_id'] not in catalogs['channels']:
                    catalogs['channels'][doc['channel_id']] = {
                        'channel_id': doc['channel_id'], 'station_id': doc['station_id'],
                        'sensor_id': None, 'source_id': source, 'source_key': key,
                        'measurement_type': doc['measurement_type'], 'catalog_basis': 'observations'}
                typ = doc['measurement_type']
                if typ not in catalogs['measurement_types']:
                    catalogs['measurement_types'][typ] = {'source_id': source,
                        'unit': doc['unit'], 'unit_status': 'verified_dictionary'}
                validate_document(doc, catalogs)
            yield doc, reason, day


def air_documents(stream, sha, catalogs, units):
    return hourly_documents(stream, sha, catalogs, units, 'MAD-AIR', AIR_RAW)


def traffic_geography(path):
    if digest(path) != TRAFFIC_GEO_SHA:
        raise ValueError('Unexpected January 2025 municipal traffic ZIP')
    from pyproj import CRS, Transformer
    import shapefile

    stem = 'pmed_ubicacion_01-2025.'
    with zipfile.ZipFile(path) as archive:
        crs = CRS.from_wkt(archive.read(stem + 'prj').decode('ascii'))
        base_crs = crs.source_crs if crs.is_bound else crs
        if base_crs.to_epsg() != 25830:
            raise ValueError('Unexpected traffic geometry CRS')
        project = Transformer.from_crs(base_crs, 'EPSG:4326', always_xy=True)
        parts = {kind: io.BytesIO(archive.read(stem + kind)) for kind in ('shp', 'shx', 'dbf')}
        locations = {}
        with shapefile.Reader(**parts, encoding='utf-8') as shapes:
            for item in shapes.iterShapeRecords():
                code, kind = item.record['ID'], item.record['TIPO_ELEM']
                if kind not in ('M30', 'URB'):
                    continue
                key = stable_id('station', 'MAD-TRAFFIC', str(code))
                x, y = item.record['UTM_X'], item.record['UTM_Y']
                xmin, ymin, xmax, ymax = item.shape.bbox
                if code <= 0 or key in locations or not (xmin <= x <= xmax and ymin <= y <= ymax):
                    raise ValueError('Unexpected January 2025 traffic point')
                lon, lat = project.transform(x, y, errcheck=True)
                if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
                    raise ValueError('Invalid projected January 2025 traffic point')
                locations[key] = lon, lat, kind
    return locations


def prepare(archive_path, v2, output, *, include_meteo=False, traffic_geo=None):
    if output.exists():
        raise ValueError('Output must be NEW: existing generations are never overwritten')
    preparation = json.loads((v2 / 'preparation.json').read_text())
    for name in ('accepted.extjsonl', 'catalogs.json'):
        if digest(v2 / name) != preparation['output_hashes'][name]:
            raise ValueError('Changed v2 input: ' + name)
    catalogs = json.loads((v2 / 'catalogs.json').read_text())
    locations = traffic_geography(traffic_geo) if traffic_geo is not None else None
    geo_records = 0
    geo_stations = set()
    dictionary = ROOT / 'research/datasets/results/phase3/madrid_dictionary_provenance.json'
    units = json.loads(dictionary.read_text())['unit_codes_extracted']
    raw_sha = preparation['source_hashes'][AIR_RAW]
    sources = [(AIR_RAW, 'MAD-AIR', raw_sha, units)]
    if include_meteo:
        sources.append((METEO_RAW, 'MAD-METEO', preparation['source_hashes'][METEO_RAW], METEO_UNITS))
    meteo_examined = 0
    meteo_rejects = Counter()
    meteo_days = []
    with zipfile.ZipFile(archive_path) as archive:
        for raw_name, source, sha, _ in sources:
            with archive.open('research/datasets/' + raw_name) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
                    raise ValueError(f'Changed raw source: {source}')
        output.mkdir(parents=True)
        output.chmod(0o700)
        counts, rejects, references = Counter(), Counter(), {}
        with sqlite3.connect(output / 'identities.sqlite') as ledger, \
                (output / 'observations.jsonl.partial').open('x') as accepted, \
                (output / 'quarantine.jsonl').open('x') as quarantine:
            payload_column = ', payload_hash TEXT' if include_meteo else ''
            ledger.execute('CREATE TABLE records (id TEXT PRIMARY KEY, channel TEXT NOT NULL, '
                           f'time TEXT NOT NULL, hash TEXT NOT NULL{payload_column}, UNIQUE(channel,time))')

            def emit(doc, day, *, deduplicate=False):
                nonlocal geo_records
                row = flatten(doc, catalogs, day, locations)
                identity = row['_id'], row['channel_id'], row['observed_at']
                if deduplicate:
                    previous = ledger.execute('SELECT id, payload_hash FROM records WHERE id=? OR (channel=? AND time=?)',
                                              identity).fetchone()
                    if previous:
                        if previous != (row['_id'], doc['payload_hash']):
                            raise ValueError('Conflicting meteorology identity; generation not sealed')
                        return False
                if deduplicate:
                    ledger.execute('INSERT INTO records VALUES (?,?,?,?,?)',
                                   (*identity, row['record_hash'], doc['payload_hash']))
                else:
                    ledger.execute('INSERT INTO records (id,channel,time,hash) VALUES (?,?,?,?)',
                                   (*identity, row['record_hash']))
                accepted.write(canonical(row) + '\n')
                if row['historical_location_verified']:
                    geo_records += 1
                    geo_stations.add(row['station_id'])
                counts[row['source_id'] + ':' + str(row['source_year'])] += 1
                ref = references.setdefault(row['measurement_type'], {'count': 0, 'sum': 0.0,
                    'min': row['value'], 'max': row['value'], 'unit': row['unit']})
                if ref['unit'] != row['unit']:
                    raise ValueError('Inconsistent measurement units')
                ref['count'] += 1
                ref['sum'] += row['value']
                ref['min'] = min(ref['min'], row['value'])
                ref['max'] = max(ref['max'], row['value'])
                if sum(counts.values()) % 100000 == 0:
                    ledger.commit()
                    print('Accepted:', sum(counts.values()), flush=True)
                return True

            with archive.open('research/datasets/' + AIR_RAW) as stream:
                for doc, reason, day in air_documents(stream, raw_sha, catalogs, units):
                    if reason != 'accepted':
                        rejects[str(day[:4]) + ':' + reason] += 1
                        quarantine.write(canonical({'reason': reason, 'raw_reference': doc['raw_reference']}) + '\n')
                        continue
                    emit(doc, day)
            if include_meteo:
                meteo_sha = preparation['source_hashes'][METEO_RAW]
                with archive.open('research/datasets/' + METEO_RAW) as stream:
                    for doc, reason, day in hourly_documents(stream, meteo_sha, catalogs, METEO_UNITS,
                                                              'MAD-METEO', METEO_RAW):
                        meteo_examined += 1
                        if reason == 'accepted':
                            if emit(doc, day, deduplicate=True):
                                if not meteo_days:
                                    meteo_days = [day, day]
                                else:
                                    meteo_days = [min(meteo_days[0], day), max(meteo_days[1], day)]
                                continue
                            reason = 'duplicate'
                        meteo_rejects[reason] += 1
                        rejects[f'MAD-METEO:{day[:4]}:{reason}'] += 1
                        quarantine.write(canonical({'source_id': 'MAD-METEO', 'reason': reason,
                                                    'raw_reference': doc['raw_reference']}) + '\n')
            skipped_air = 0
            with (v2 / 'accepted.extjsonl').open() as stream:
                for line in stream:
                    doc = json.loads(line)
                    if doc['source_id'] == 'MAD-AIR':
                        skipped_air += 1
                        continue
                    if doc['source_id'] != 'MAD-TRAFFIC' or doc['schema_version'] != 'madrid-draft-v2':
                        raise ValueError('Unexpected v2 source/contract')
                    if doc['payload_hash'] != payload_hash(doc):
                        raise ValueError('Changed traffic payload')
                    if doc['_id'] != stable_id('measurement', doc['channel_id'],
                                              doc['observed_at']['$date'], doc['timestamp_role']):
                        raise ValueError('Changed traffic identity')
                    emit(doc, doc['original_time'][:10])
            if skipped_air != preparation['by_source']['MAD-AIR']['accepted']:
                raise ValueError('Unexpected excluded January air count')
            if counts['MAD-TRAFFIC:2025'] != preparation['by_source']['MAD-TRAFFIC']['accepted']:
                raise ValueError('Traffic count mismatch')
            ledger.commit()
        (output / 'observations.jsonl.partial').rename(output / 'observations.jsonl')
    seal(output / 'catalogs.json', catalogs)
    manifest = {'status': 'PREPARED', 'contract': CONTRACT,
        'created_at_utc': datetime.now(timezone.utc).isoformat(), 'count': sum(counts.values()),
        'counts': dict(counts), 'rejections': dict(rejects), 'excluded_v2_air_overlap': skipped_air,
        'reference_by_measurement': references, 'synthetic_measurements': 0,
        'physical_sensor_links': 0, 'spark_executed': False,
        'input_hashes': {'raw_air': raw_sha, 'v2_accepted': preparation['output_hashes']['accepted.extjsonl'],
                         'v2_catalogs': preparation['output_hashes']['catalogs.json'], 'dictionary': digest(dictionary)},
        'code_hashes': {str(p.relative_to(ROOT)): digest(p) for p in
                        (Path(__file__), Path(consultas_hadoop.__file__),
                         ROOT / 'research/datasets/scripts/phase5_contract.py')},
        'output_hashes': {name: digest(output / name) for name in
                          ('observations.jsonl', 'catalogs.json', 'quarantine.jsonl', 'identities.sqlite')},
        'limits': ['Current inventory, historical geography unverified',
                   'Air has no district mapping', 'Traffic only January 2025 id%20==0',
                   'Events intensity >2000 veh/h are demo, not official alerts',
                   'Analytics projection is not the full madrid-draft-v2 DTO']}
    if locations is not None:
        manifest['input_hashes']['traffic_geography'] = TRAFFIC_GEO_SHA
        manifest['traffic_geography'] = {'source_url': TRAFFIC_GEO_URL, 'license': 'CC BY 4.0',
            'period_month': TRAFFIC_GEO_MONTH, 'input_crs': 'EPSG:25830', 'output_crs': 'EPSG:4326',
            'eligible_points': len(locations), 'matched_stations': len(geo_stations), 'matched_records': geo_records,
            'limitation': 'Municipal monthly snapshot, not proof of day-by-day position; no district reassignment'}
        manifest['limits'][0] = 'Historical geography verified only for matched January 2025 traffic points'
    if include_meteo:
        meteo_count = sum(value for key, value in counts.items() if key.startswith('MAD-METEO:'))
        if not meteo_count or meteo_count + sum(meteo_rejects.values()) != meteo_examined:
            raise ValueError('Meteorology count reconciliation failed')
        manifest['input_hashes']['raw_meteo'] = meteo_sha
        manifest['meteorology'] = {'source_id': 'MAD-METEO', 'city': 'Madrid', 'source_url': METEO_URL,
            'dictionary_url': METEO_URL + '/resource/300352-122-meteorologicos-horarios/download/300352-122-meteorologicos-horarios.pdf',
            'raw_path': METEO_RAW, 'input_format': 'CSV H01–H24', 'data_origin': 'observed',
            'license': 'CC BY 4.0', 'units': METEO_UNITS, 'granularity': 'hourly',
            'source_day_range': meteo_days, 'examined_slots': meteo_examined, 'accepted': meteo_count,
            'duplicates': meteo_rejects['duplicate'], 'quarantine_by_reason': dict(meteo_rejects),
            'limits': ['Only codes 83 and 86; flags V only',
                'Europe/Madrid clock assumed consistently with legacy hourly pipeline; ambiguous or nonexistent slots rejected',
                'H24 retains source_day and ends on the next civil date; no district inferred']}
    seal(output / 'manifest.json', manifest)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--v2', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--include-meteo', action='store_true', help='Include temperature and relative humidity')
    parser.add_argument('--traffic-geo', type=Path, help='Official January 2025 traffic shapefile ZIP')
    args = parser.parse_args()
    print(json.dumps(prepare(args.archive, args.v2, args.output, include_meteo=args.include_meteo,
                             traffic_geo=args.traffic_geo), indent=2))
