"""Prepara energía separada del contrato de observaciones horarias de Madrid."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re

from sprint2.preparacion.prepare import ROOT, canonical, digest, numeric, seal, stable_id


MAD_RAW = 'raw/MAD-ENERGY-file.attempt1.bin'
LON_RAW = 'raw/lcl_members/LCL-June2015v2_0.csv'
MAD_URL = 'https://datos.madrid.es/dataset/300430-0-consumo-energia-edificios'
LON_URL = 'https://data.london.gov.uk/dataset/smartmeter-energy-consumption-data-in-london-households-vqm0d'
MAD_FIELDS = {'AÑO', 'MES', 'ID', 'SENSOR', 'TIPO', 'CLASE', 'GRUPO', 'UNIDADES', 'CONSUMO', 'CÓDIGO DISTRITO'}
LON_FIELDS = {'LCLid', 'stdorToU', 'DateTime', 'KWH/hh (per half hour)'}
CONTRACT = 'smartcity-energy-v1'
LON_START, LON_END = datetime(2013, 1, 1), datetime(2013, 2, 1)


def madrid_monthly(rows, omit):
    buildings = defaultdict(list)
    for line, row in enumerate(rows, 2):
        sensor = row['SENSOR'].strip()
        if row['UNIDADES'].strip() != 'kWh' or row['CLASE'].strip() != 'Energía activa':
            omit(line, 'not_active_kwh')
            continue
        # La fuente no publica una jerarquía de medidores. No mezclar agregados y componentes.
        if (row['TIPO'].strip().casefold() != 'externo' or row['GRUPO'].strip()
                or not re.fullmatch(r'[\w]+_general', sensor, flags=re.IGNORECASE)):
            omit(line, 'outside_general_meter_selection')
            continue
        try:
            period = date(int(row['AÑO']), int(row['MES']), 1).isoformat()[:7]
            building = int(row['ID'])
            if building <= 0:
                raise ValueError('Invalid building ID')
        except ValueError:
            omit(line, 'invalid_period_or_building')
            continue
        district = row['CÓDIGO DISTRITO'].strip()
        zone_id = f'madrid:district:{int(district)}' if district.isascii() and district.isdigit() and 1 <= int(district) <= 21 else None
        buildings[building, period].append((line, sensor, numeric(row['CONSUMO']), zone_id))

    for (building, period), candidates in sorted(buildings.items()):
        if len({(sensor, value, zone) for _, sensor, value, zone in candidates}) != 1:
            for line, *_ in candidates:
                omit(line, 'ambiguous_building_month')
            continue
        (line, sensor, value, zone_id), *duplicates = candidates
        for repeated, *_ in duplicates:
            omit(repeated, 'duplicate')
        if value is None or value < 0:
            omit(line, 'missing_or_invalid_value' if value is None else 'negative_unclassified')
            continue
        yield line, {'_id': stable_id('energy-month', 'MAD-ENERGY', building, period),
                     'building_id': building, 'meter_label': sensor, 'period_month': period,
                     'zone_id': zone_id, 'value': value}


def london_intervals(rows, omit):
    hours = defaultdict(lambda: defaultdict(list))
    for line, row in enumerate(rows, 2):
        try:
            label = datetime.fromisoformat(row['DateTime'])
            if (not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:00(?:\.0+)?', row['DateTime'])
                    or label.minute not in (0, 30)):
                raise ValueError('Invalid half-hour label')
        except ValueError:
            omit(line, 'invalid_half_hour_label')
            continue
        # Ventana de invierno para evitar ambigüedades GMT/BST del CSV original.
        if not LON_START < label <= LON_END:
            omit(line, 'outside_selected_period')
            continue
        household = row['LCLid'].strip()
        if not household:
            omit(line, 'missing_household')
            continue
        hour = (label - timedelta(minutes=30)).replace(minute=0)
        hours[household, hour][label].append((line, numeric(row['KWH/hh (per half hour)']), row['stdorToU'].strip()))

    for (household, hour), slots in sorted(hours.items()):
        unique = []
        for label, candidates in sorted(slots.items()):
            if len({(value, tariff) for _, value, tariff in candidates}) != 1:
                for line, *_ in candidates:
                    omit(line, 'conflicting_half_hour')
                continue
            (line, value, tariff), *duplicates = candidates
            for repeated, *_ in duplicates:
                omit(repeated, 'duplicate')
            if value is None or value < 0:
                omit(line, 'missing_or_invalid_value' if value is None else 'negative_unclassified')
                continue
            unique.append((line, label, value, tariff))
        if len(unique) != 2 or unique[0][3] != unique[1][3]:
            for line, *_ in unique:
                omit(line, 'incomplete_or_inconsistent_hour')
            continue
        for line, label, value, tariff in unique:
            yield line, {'_id': stable_id('energy-interval', 'LON-ENERGY', household, label.isoformat()),
                         'household_id': household, 'tariff': tariff or None, 'value': value,
                         'interval_end_label': label.isoformat(), 'hour_start_label': hour.isoformat(),
                         'interval_minutes': 30, 'zone_id': None}


def prepare_energy(dataset_root, external_manifest, output, scenario):
    madrid = scenario == 'madrid-monthly'
    raw, url, city, source, fields, transform = (
        (MAD_RAW, MAD_URL, 'Madrid', 'MAD-ENERGY', MAD_FIELDS, madrid_monthly) if madrid else
        (LON_RAW, LON_URL, 'London', 'LON-ENERGY', LON_FIELDS, london_intervals))
    if scenario not in ('madrid-monthly', 'london-half-hour'):
        raise ValueError('Unknown energy scenario')
    expected = {entry['path']: entry['sha256'] for entry in json.loads(external_manifest.read_text())['files']}
    path = dataset_root / raw
    sha = digest(path)
    if sha != expected['research/datasets/' + raw]:
        raise ValueError('Changed energy source')
    name = 'energy.jsonl'
    reasons, count, examined, first, last = Counter(), 0, 0, None, None
    common = {'schema_version': CONTRACT, 'city': city, 'source_id': source, 'source_version': sha,
              'data_origin': 'observed', 'unit': 'kWh', 'granularity': 'month' if madrid else '30min'}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.DictReader(stream, delimiter=';' if madrid else ',')
        headers = [column.strip() for column in rows.fieldnames or ()]
        if not fields <= set(headers) or len(headers) != len(set(headers)):
            raise ValueError('Unexpected energy CSV schema')
        rows.fieldnames = headers
        output.mkdir(parents=True, mode=0o700)
        with (output / name).open('x', encoding='utf-8') as accepted, \
                (output / 'quarantine.jsonl').open('x', encoding='utf-8') as quarantine:
            def omit(line, reason):
                reasons[reason] += 1
                if reason != 'outside_selected_period':
                    quarantine.write(canonical({'row': line, 'reason': reason}) + '\n')

            def counted_rows():
                nonlocal examined
                for record in rows:
                    examined += 1
                    yield record

            for line, row in transform(counted_rows(), omit):
                period = row['period_month'] if madrid else row['interval_end_label']
                first, last = min(first or period, period), max(last or period, period)
                accepted.write(canonical({**common, **row, 'raw_reference': {'path': raw, 'row': line}}) + '\n')
                count += 1
        if not count or examined != count + sum(reasons.values()):
            raise ValueError('Energy row reconciliation failed or no rows were accepted')
    manifest = {**common, 'status': 'PREPARED', 'source_url': url, 'raw_path': raw, 'input_format': 'CSV',
        'license': 'CC BY 4.0', 'license_url': 'https://creativecommons.org/licenses/by/4.0/',
        'created_at_utc': datetime.now(timezone.utc).isoformat(), 'coverage': [first, last],
        'examined': examined, 'count': count, 'excluded': sum(reasons.values()),
        'exclusions_by_reason': dict(reasons), 'duplicates': reasons['duplicate'],
        'input_hashes': {'csv': sha, 'external_manifest': digest(external_manifest)},
        'code_hashes': {str(path.relative_to(ROOT)): digest(path) for path in
                        (Path(__file__), Path(__file__).with_name('prepare.py'))},
        'output_hashes': {f: digest(output / f) for f in (name, 'quarantine.jsonl')},
        'dictionary_url': (MAD_URL + '/resource/300430-2-consumo-energia-edificios/download/300430-2-consumo-energia-edificios.pdf'
                           if madrid else 'https://doc.ukdataservice.ac.uk/doc/7857/mrdoc/pdf/7857_userguide.pdf'),
        'limits': (['External standalone _General active-kWh meters, empty group; at most one per building/month',
                    'Selected building subset; hierarchy and citywide totals are not established'] if madrid else
                   ['Only member _0; January 2013 winter labels interpreted as interval ends',
                    'Raw labels retained without claiming UTC conversion; only complete household-hours',
                    'Sample of London households, not Madrid; no district information'])}
    seal(output / 'manifest.json', manifest)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenario', choices=['madrid-monthly', 'london-half-hour'])
    parser.add_argument('--dataset-root', type=Path, required=True)
    parser.add_argument('--external-manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare_energy(args.dataset_root, args.external_manifest, args.output, args.scenario), indent=2))
