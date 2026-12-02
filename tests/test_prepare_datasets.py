import csv
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from sprint2.consultas import consultas_hadoop as batch
from sprint2.preparacion import prepare as obs, prepare_energy as energy


def csv_file(path, rows, delimiter):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def hourly(code, month, day, slots):
    row = dict(PROVINCIA=28, MUNICIPIO=79, ESTACION='4', MAGNITUD=code,
               PUNTO_MUESTREO=f'28079004_{code}_98', ANO=2025, MES=month, DIA=day)
    for hour in range(1, 25):
        row[f'H{hour:02d}'], row[f'V{hour:02d}'] = slots.get(hour, ('', 'N'))
    return row


class PreparationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def observations(self):
        air, meteo = self.root / 'air.csv', self.root / 'meteo.csv'
        csv_file(air, [hourly(9, 1, 1, {1: ('3', 'V')})], ';')
        repeated = hourly(83, 1, 1, {24: ('-2.5', 'V')})
        csv_file(meteo, [repeated, repeated, hourly(86, 1, 1, {1: ('80', 'V'), 2: ('101', 'V'), 3: ('', 'V')}),
                         hourly(83, 3, 30, {2: ('5', 'V')}), hourly(83, 10, 26, {2: ('5', 'V')})], ';')
        archive = self.root / 'test.zip'
        with zipfile.ZipFile(archive, 'w') as out:
            out.write(air, 'research/datasets/' + obs.AIR_RAW)
            out.write(meteo, 'research/datasets/' + obs.METEO_RAW)
        shas = {obs.AIR_RAW: obs.digest(air), obs.METEO_RAW: obs.digest(meteo)}
        cats = {k: {} for k in ('stations', 'source_versions', 'channels', 'measurement_types')}
        for raw, source in ((obs.AIR_RAW, 'MAD-AIR'), (obs.METEO_RAW, 'MAD-METEO')):
            cats['stations'][obs.stable_id('station', source, '4')] = {'name': None, 'zone_id': None,
                                                                    'source_id': source, 'source_key': '4'}
            cats['source_versions'][shas[raw]] = {'source_id': source}
        traffic = obs.base_document('MAD-TRAFFIC', 'f' * 64, '4', ['4', 'M30'],
                                    obs.datetime(2025, 1, 1, 0, 15), 'publisher_label', 'publisher_confirmed_local')
        traffic.update(schema_version='madrid-draft-v2', measurement_type='MAD-TRAFFIC:intensidad',
                       unit='veh/h', value=2004, element_type='M30', interval_minutes=15,
                       integration_sample_count=7, raw_reference={'column': 'intensidad'},
                       measurements={'vmed': {'status': 'valid', 'value': 70},
                                     'ocupacion': {'status': 'valid', 'value': 20},
                                     'carga': {'status': 'not_applicable', 'value': 0}})
        traffic['payload_hash'] = obs.payload_hash(traffic)
        cats['stations'][traffic['station_id']] = {}
        v2 = self.root / 'v2'
        v2.mkdir()
        feed = v2 / 'accepted.extjsonl'
        feed.write_text(json.dumps({'source_id': 'MAD-AIR'}) + '\n' + json.dumps(traffic) + '\n')
        obs.seal(v2 / 'catalogs.json', cats)
        obs.seal(v2 / 'preparation.json', {'source_hashes': shas,
                 'by_source': {source: {'accepted': 1} for source in ('MAD-AIR', 'MAD-TRAFFIC')},
                 'output_hashes': {p.name: obs.digest(p) for p in (feed, v2 / 'catalogs.json')}})
        return archive, v2

    def test_meteorology_and_legacy_regression(self):
        """La comparación requiere el objeto Git del commit base, también en clones superficiales."""
        archive, v2 = self.observations()
        # El script histórico calculaba ROOT desde un archivo directamente bajo final/.
        legacy_path = str(Path(obs.__file__).parents[1] / '__init__.py')
        legacy = {'__name__': 'legacy_prepare', '__file__': legacy_path}
        old_source = subprocess.check_output(['git', 'show',
            'dcb49a233a3c360b1a98e1d9d8e8da3ae00a80df:final/prepare.py'])
        exec(compile(old_source, 'final/prepare.py', 'exec'), legacy)
        previous, default, extended = (self.root / name for name in ('old', 'default', 'extended'))
        legacy['prepare'](archive, v2, previous)
        obs.prepare(archive, v2, default)
        result = obs.prepare(archive, v2, extended, include_meteo=True)
        for name in ('observations.jsonl', 'catalogs.json', 'quarantine.jsonl', 'identities.sqlite'):
            self.assertEqual(obs.digest(previous / name), obs.digest(default / name), name)
        self.assertEqual(result['count'], 4)
        self.assertEqual(result['meteorology']['examined_slots'], 120)
        self.assertEqual(result['meteorology']['duplicates'], 1)
        for reason in ('humidity_out_of_range', 'value_or_unit', 'nonexistent_local_time',
                       'ambiguous_local_time_requires_publisher_fold', 'provider_flag'):
            self.assertIn(reason, result['meteorology']['quarantine_by_reason'])
        lines = (extended / 'observations.jsonl').read_text().splitlines()
        records = [json.loads(line) for line in lines]
        self.assertEqual(len({row['_id'] for row in records}), 4)
        for row in records:
            stored_hash = row.pop('record_hash')
            self.assertEqual(hashlib.sha256(obs.canonical(row).encode()).hexdigest(), stored_hash)
        base = [line for line in lines if json.loads(line)['source_id'] != 'MAD-METEO']
        self.assertEqual(base, (previous / 'observations.jsonl').read_text().splitlines())
        temp, humidity = [row for row in records if row['source_id'] == 'MAD-METEO']
        self.assertEqual((temp['value'], temp['unit'], humidity['value'], humidity['unit']), (-2.5, 'degC', 80, 'percent'))
        self.assertEqual((temp['source_day'], temp['original_time'], temp['observed_at']),
                         ('2025-01-01', '2025-01-02T00:00:00', '2025-01-01T23:00:00Z'))
        self.assertIsNone(temp['latitude'])
        self.assertIsNone(temp['zone_id'])
        traffic = records[-1]
        self.assertEqual((traffic['speed_kmh'], traffic['occupancy_percent'], traffic['load_index']), (70, 20, None))
        self.assertEqual((traffic['unit'], traffic['value'], traffic['value'] / 4), ('veh/h', 2004, 501))
        from contextlib import redirect_stdout
        from io import StringIO
        mapped, reduced = StringIO(), StringIO()
        with redirect_stdout(mapped):
            batch.mapper(lines)
        with redirect_stdout(reduced):
            batch.reducer(sorted(mapped.getvalue().splitlines()))
        self.assertIn('MAD-METEO|MAD-METEO:83|degC\t1', reduced.getvalue())
        self.assertIn('MAD-METEO|MAD-METEO:86|percent\t1', reduced.getvalue())
        for name, sha in result['output_hashes'].items():
            self.assertEqual(obs.digest(extended / name), sha)

    def energy_sample(self, relative, rows, delimiter, scenario):
        path = self.root / relative
        path.parent.mkdir(parents=True)
        csv_file(path, rows, delimiter)
        external = self.root / 'external.json'
        obs.seal(external, {'files': [{'path': 'research/datasets/' + relative, 'sha256': obs.digest(path)}]})
        output = self.root / 'output'
        manifest = energy.prepare_energy(self.root, external, output, scenario)
        self.assertEqual(manifest['examined'], manifest['count'] + manifest['excluded'])
        self.assertEqual(manifest['examined'], len(rows))
        for name, sha in manifest['output_hashes'].items():
            self.assertEqual(obs.digest(output / name), sha)
        return manifest, [json.loads(line) for line in (output / 'energy.jsonl').read_text().splitlines()]

    def test_monthly_without_double_counting(self):
        row = {'AÑO': 2020, 'MES': 3, 'ID': 1, 'SENSOR': 'a_General', 'TIPO': 'Externo',
               'CLASE': 'Energía activa', 'GRUPO': '', 'UNIDADES': 'kWh', 'CONSUMO': '12.5',
               'CÓDIGO DISTRITO': '01', 'EDIFICIO': 'Nombre con\nsalto de línea'}
        rows = [row, row, {**row, 'SENSOR': 'a_component'}, {**row, 'UNIDADES': 'kVArh'},
                {**row, 'ID': 2, 'CONSUMO': ''}, {**row, 'ID': 3, 'CONSUMO': '-1'},
                {**row, 'ID': 4}, {**row, 'ID': 4, 'SENSOR': 'b_General'}, {**row, 'ID': 5, 'MES': 13}]
        manifest, records = self.energy_sample(energy.MAD_RAW, rows, ';', 'madrid-monthly')
        self.assertEqual(manifest['exclusions_by_reason'], {'duplicate': 1, 'outside_general_meter_selection': 1,
                         'not_active_kwh': 1, 'missing_or_invalid_value': 1, 'negative_unclassified': 1,
                         'ambiguous_building_month': 2, 'invalid_period_or_building': 1})
        self.assertEqual([(r['building_id'], r['period_month'], r['zone_id'], r['value']) for r in records],
                         [(1, '2020-03', 'madrid:district:1', 12.5)])
        self.assertNotIn('observed_at', records[0])

    def test_london_uses_two_interval_energies(self):
        def row(clock, value, household='A'):
            return {'LCLid': household, 'stdorToU': 'Std', 'DateTime': clock, 'KWH/hh (per half hour) ': value}
        first = row('2013-01-01 00:30:00.0000000', '0.3')
        rows = [first, first, row('2013-01-01 01:00:00', '0.4'), row('2013-01-01 01:30:00', '0.5'),
                row('2013-01-01 00:30:00', '0.1', 'B'), row('2013-01-01 00:30:00', '0.2', 'B'),
                row('2013-01-01 01:00:00', '0.5', 'B'), row('2013-01-01 00:15:00', '0.2')]
        manifest, records = self.energy_sample(energy.LON_RAW, rows, ',', 'london-half-hour')
        self.assertEqual(manifest['duplicates'], 1)
        self.assertEqual(manifest['exclusions_by_reason']['conflicting_half_hour'], 2)
        self.assertEqual(manifest['exclusions_by_reason']['incomplete_or_inconsistent_hour'], 2)
        self.assertEqual(len({r['_id'] for r in records}), 2)
        self.assertTrue(all(r['city'] == 'London' and r['zone_id'] is None and r['unit'] == 'kWh'
                            and r['hour_start_label'] == '2013-01-01T00:00:00' for r in records))
        self.assertAlmostEqual(sum(r['value'] for r in records), 0.7)
    def test_traffic_geography_applies_only_to_matching_network_type_and_month(self):
        archive, v2 = self.observations()
        key = obs.stable_id('station', 'MAD-TRAFFIC', '4')
        generation = self.root / 'geography'
        with patch.object(obs, 'traffic_geography', return_value={key: (-3.7, 40.4, 'M30')}):
            meta = obs.prepare(archive, v2, generation, include_meteo=True, traffic_geo=self.root / 'source.zip')
        rows = [json.loads(line) for line in (generation / 'observations.jsonl').read_text().splitlines()]
        certified = [row for row in rows if row['historical_location_verified']]
        self.assertEqual([(row['source_id'], row['longitude'], row['latitude'], row['coordinate_crs'])
                          for row in certified], [('MAD-TRAFFIC', -3.7, 40.4, 'EPSG:4326')])
        self.assertEqual(meta['traffic_geography']['matched_records'], 1)
        doc = json.loads((v2 / 'accepted.extjsonl').read_text().splitlines()[-1])
        catalogs = json.loads((v2 / 'catalogs.json').read_text())
        for day, kind in [('2025-02-01', 'M30'), ('2025-01-01', 'URB')]:
            self.assertFalse(obs.flatten(doc, catalogs, day, {key: (-3.7, 40.4, kind)})['historical_location_verified'])
