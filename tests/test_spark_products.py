import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from laboratorio import manage
from sprint2.preparacion import supplement
from sprint2.verificacion import huellas
from sprint2.verificacion.verify_spark import energy_reference, temperature_reference
import test_prepare_datasets


def sample_supplement(root):
    mlo, taxi = root / 'mlo.txt', root / 'taxi.csv'
    mlo.write_text('# value:units : micromol mol-1\nsite_code datetime value nvalue qcflag\n'
                   'MLO 2024-01-01T00:00:00Z 410 3 ...\nMLO 2024-02-01T00:00:00Z -999.99 0 *..\n'
                   'MLO 2024-02-30T00:00:00Z 420 2 ...\n')
    taxi.write_text('trip_id,trip_seconds,trip_start_timestamp,pickup_community_area,dropoff_community_area\n' +
                    ''.join(f'{i:040x},{seconds},2024-01-15T12:00:00.000,1,{area}\n' for i, seconds, area in
                            [(1, 600, 2), (2, 1200, 3), (1, 600, 2), (3, 0, 2), (4, '', 2), (5, 60, '')]))
    directory = root / 'supplement'
    supplement.prepare(mlo, taxi, directory)
    return directory


class SparkLocalContracts(unittest.TestCase):
    def test_compose_options_and_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, 'ROOT', Path(tmp)):
            root = Path(tmp) / 'data'
            env, opts = manage.spark_options(root / 'final', root / 'out', 1_000_000)
            self.assertEqual(env['SMARTCITY_MIN_RECORDS'], '1000000')
            self.assertEqual(opts, [])
            _, opts = manage.spark_options(root / 'final', root / 'out', 5, 'm', 'l', True)
            self.assertEqual(opts, ['-e', 'SMARTCITY_ENERGY_MADRID=hdfs://namenode:9000/smartcity/energy/madrid-monthly/m',
                                    '-e', 'SMARTCITY_ENERGY_LONDON=hdfs://namenode:9000/smartcity/energy/london-half-hour/l',
                                    '-e', 'SMARTCITY_SPARK_EVENT_LOG=1'])
            self.assertEqual(manage.spark_options(root / 'final', root / 'out', 5, supplement=root / 'extras')[1],
                             ['-e', 'SMARTCITY_SUPPLEMENT=/outputs/extras'])
            with self.assertRaisesRegex(ValueError, 'generation name'):
                manage.spark_options(root / 'final', root / 'out', 5, '../unexpected')

    def test_weighted_reconciliation(self):
        reference = {'MAD-METEO:83': {'count': 3, 'sum': 30, 'unit': 'degC'}}
        rows = [{'count': 1, 'total_value': -5, 'mean': -5, 'unit': 'degC'},
                {'count': 2, 'total_value': 35, 'mean': 17.5, 'unit': 'degC'}]
        hadoop = 'temperature|all|MAD-METEO:83|degC\t3\t30.00000001\t10\n'
        self.assertEqual(temperature_reference(reference, rows, hadoop), 'manifest_spark_hadoop')
        self.assertEqual(temperature_reference({}, [], ''), 'not_in_input')
        for wrong in (hadoop.replace('\t3\t', '\t2\t'), hadoop.replace('\t10\n', '\t6.25\n'), hadoop + hadoop):
            with self.assertRaises(ValueError):
                temperature_reference(reference, rows, wrong)

    def test_supplement_rejects_bad_trips_concentration_and_changed_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = sample_supplement(root)
            rows, info = supplement.read_sealed(directory)
            self.assertEqual(sorted(row['value'] for row in rows), [10., 20., 410.])
            self.assertEqual(info['sources']['CHI-TAXI']['omitted'], {'invalid_or_outside_selection': 3, 'duplicate': 1})
            self.assertEqual(info['sources']['NOAA-MLO']['omitted'], {'invalid_or_outside_selection': 2})
            with (directory / 'supplement.jsonl').open('a') as stream:
                stream.write('\n')
            with self.assertRaisesRegex(ValueError, 'Invalid supplement seal'):
                supplement.read_sealed(directory)

    def test_python_syntax(self):
        for path in ('sprint2/consultas/consultas_spark.py', 'sprint2/consultas/spark_indicators.py',
                     'sprint2/consultas/spark_energy.py', 'sprint2/verificacion/verify_spark.py'):
            file = Path(path)
            ast.parse(file.read_bytes(), filename=path)

    def test_previous_job_hashes_require_equivalent_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            name = 'consultas_spark.py'
            source = Path(tmp) / name
            source.write_bytes(b'# new location')
            current = hashlib.sha256(source.read_bytes()).hexdigest()
            previous = hashlib.sha256(b'# old location').hexdigest()
            intermediate = hashlib.sha256(b'# before comments').hexdigest()
            with patch.object(huellas, 'CONSULTAS', source.parent), \
                 patch.dict(huellas._VERSIONES_EQUIVALENTES, {name: (current, previous, intermediate)}):
                self.assertTrue(huellas.coincide_huella_consulta(name, previous))
                self.assertTrue(huellas.coincide_huella_consulta(name, intermediate))
                self.assertTrue(huellas.coincide_huella_consulta(name, current))
                source.write_bytes(b'# changed again')
                self.assertFalse(huellas.coincide_huella_consulta(name, previous))
                self.assertFalse(huellas.coincide_huella_consulta(name, intermediate))
                self.assertFalse(huellas.coincide_huella_consulta(name, current))

    def test_hdfs_content_hash(self):
        sha = 'a' * 64
        with patch.object(manage, 'compose') as compose:
            compose.return_value.stdout = sha + '  -\n'
            self.assertEqual(manage.hdfs_sha256('/smartcity/file'), sha)
            self.assertEqual(compose.call_args.args[-3:], ('hdfs dfs -cat "$1" | sha256sum',
                                                           'smartcity-sha256', '/smartcity/file'))
        with tempfile.TemporaryDirectory() as tmp:
            generation = Path(tmp)
            manifest = json.dumps({'contract': 'smartcity-analytics-v1', 'status': 'PREPARED',
                                   'output_hashes': {'observations.jsonl': sha}})
            (generation / 'manifest.json').write_text(manifest)
            with patch.object(manage, 'hdfs', return_value=manifest), patch.object(manage, 'hdfs_sha256', return_value=sha):
                self.assertEqual(manage.check_spark_inputs(generation)['inputs']['observations']['sha256'], sha)
            with patch.object(manage, 'hdfs', return_value=manifest), patch.object(manage, 'hdfs_sha256', return_value='b' * 64):
                with self.assertRaisesRegex(ValueError, 'content SHA-256 mismatch'):
                    manage.check_spark_inputs(generation)

    def test_independent_energy_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            metadata = dict(source_id='LON-ENERGY', city='London', granularity='30min', data_origin='observed',
                            source_version='f' * 64, schema_version='smartcity-energy-v1', unit='kWh')
            start = '2013-01-01T23:00:00'
            labels = ['2013-01-01T23:30:00', '2013-01-02T00:00:00']
            rows = [dict(metadata, _id=str(i), household_id='a', zone_id=None, hour_start_label=start,
                         interval_end_label=end, value=value) for i, (end, value) in enumerate(zip(labels, [.3, .4]))]
            text = ''.join(json.dumps(row) + '\n' for row in rows).encode()
            digest = hashlib.sha256(text).hexdigest()
            manifest = json.dumps(dict(metadata, count=2, output_hashes={'energy.jsonl': digest})).encode()
            (directory / 'manifest.json').write_bytes(manifest)
            raw = directory / 'energy.jsonl'
            raw.write_bytes(text)
            info = dict(rows=2, entities=1, periods=2, zones=0, first_period=labels[0], last_period=labels[1],
                        groups=1, input_kwh=.7, manifest_input_sha256=digest, manifest_sha256=hashlib.sha256(manifest).hexdigest())
            self.assertEqual(energy_reference(directory, 'london', info)['groups'], 1)
            raw.write_bytes(text.replace(b'0.4', b'0.5'))
            with self.assertRaisesRegex(ValueError, 'Independent energy reference mismatch'):
                energy_reference(directory, 'london', info)


@unittest.skipUnless(importlib.util.find_spec('pyspark') and shutil.which('java'), 'PySpark y Java no están disponibles')
class SparkEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from sprint2.consultas import consultas_spark as spark_job, spark_indicators, spark_energy
        cls.job, cls.ind, cls.energy = spark_job, spark_indicators, spark_energy
        cls.spark = (spark_job.SparkSession.builder.master('local[2]').appName('smartcity-unit')
                     .config('spark.sql.session.timeZone', 'UTC').config('spark.ui.enabled', 'false')
                     .config('spark.sql.shuffle.partitions', '2').getOrCreate())
        cls.addClassCleanup(cls.spark.stop)

    def observation(self, value, **extra):
        row = dict(value=value, _id='demo', source_id='MAD-METEO', measurement_type='MAD-METEO:83',
                    unit='degC', data_origin='observed', station_id='a', channel_id='c', station_name='A',
                    observed_at='2025-01-01T07:00:00Z', original_time='2025-01-01T08:00:00',
                    source_day='2025-01-01', source_year=2025, source_month=1, demo_event=False, raw_reference={'column': 'H08'},
                    input_contract='madrid-draft-v2')
        row.update(extra)
        for key in ('value', 'latitude', 'longitude', 'speed_kmh', 'occupancy_percent', 'load_index'):
            if row.get(key) is not None:
                row[key] = float(row[key])
        return row

    def observations(self, rows):
        return self.spark.createDataFrame(rows, self.job.schema())

    def traffic(self, value, **extra):
        return self.observation(value, source_id='MAD-TRAFFIC', measurement_type='MAD-TRAFFIC:intensidad',
                                unit='veh/h', **extra)

    def test_zone_ranking_uses_totals_and_dense_ties(self):
        zones = self.spark.createDataFrame([('b', 5), ('a', 3), ('a', 2), ('c', 1)], ['zone_id', 'count'])
        ranked = self.job.zone_ranking(zones).collect()
        self.assertEqual([tuple(row) for row in ranked], [('a', 5, 1), ('b', 5, 1), ('c', 1, 2)])

    def test_environment_temperature_and_weighting(self):
        rows = [self.observation(-5, source_day='2025-01-02'), self.observation(10), self.observation(25),
                self.observation(None), self.observation(float('inf')), self.observation(50, unit='degF'),
                self.observation(76, measurement_type='MAD-METEO:86', unit='percent'),
                self.observation(101, measurement_type='MAD-METEO:86', unit='percent')]
        daily = self.ind.environmental_daily(self.ind.environment(self.observations(rows))).collect()
        temp = [r for r in daily if r.measurement_type == 'MAD-METEO:83']
        self.assertEqual(sum(r['count'] for r in temp), 3)
        self.assertEqual(sum(r.total_value for r in temp), 30)
        self.assertEqual(sum(r.mean * r['count'] for r in temp) / 3, 10)
        self.assertEqual([r.mean for r in daily if r.measurement_type == 'MAD-METEO:86'], [76])

    def test_mobility_sql(self):
        first = self.traffic(2004, element_type='M30', speed_kmh=70, occupancy_percent=12, load_index=0)
        second = self.traffic(2004, element_type='URB', load_index=40, zone_id='Z', original_time='2025-01-01T09:15:00')
        third = self.traffic(400, element_type='URB', original_time='2025-01-01T10:00:00')
        df = self.ind.mobility(self.observations([first, second, third]))
        totals = df.filter('all_zones = 1').orderBy('local_hour').collect()
        self.assertEqual([(r.local_hour, r.intensity_rank) for r in totals], [(8, 1), (9, 1), (10, 2)])
        self.assertEqual((totals[0].estimated_passages, totals[0].speed_count, totals[0].mean_speed_kmh,
                          totals[0].mean_occupancy_percent, totals[0].mean_urb_load_index), (501, 1, 70, 12, None))
        self.assertEqual(totals[1].mean_urb_load_index, 40)
        self.assertEqual(totals[2].speed_count, 0)
        midnight = self.traffic(100, element_type='M30', speed_kmh=0, source_day='2025-01-02',
                                original_time='2025-01-02T00:00:00', observed_at='2025-01-01T23:00:00Z')
        extra = self.traffic(200, element_type='URB', source_day='2025-01-02', original_time='2025-01-02T08:00:00')
        wrong_contract = dict(extra, input_contract='other')
        hourly = self.ind.mobility(self.observations([first, extra, extra, midnight, wrong_contract]))
        periods = {r.local_hour: r for r in self.ind.mobility_period(hourly).filter('all_zones=1').collect()}
        self.assertAlmostEqual(periods[8].mean_intensity_veh_h, 2404 / 3)
        self.assertEqual((periods[8].observation_count, periods[0].mean_speed_kmh, periods[0].period_start),
                         (3, 0, '2025-01-02'))

    def energy_row(self, scenario, value, **extra):
        source, city, grain = self.energy.SCENARIOS[scenario]
        return dict(source_id=source, city=city, data_origin='observed', unit='kWh', granularity=grain, value=value, **extra)

    def test_madrid_variation_and_districts(self):
        rows = [self.energy_row('madrid', value, building_id=building, period_month=month, zone_id=zone)
                for value, building, month, zone in [(100., 1, '2021-01', 'A'), (125., 1, '2021-02', 'A'),
                    (90., 1, '2021-04', 'A'), (25., 2, '2021-05', 'B'), (0., 2, '2021-06', 'B'),
                    (10., 2, '2021-07', 'B'), (50., 3, '2021-07', 'C'), (20., 2, '2021-08', 'B'), (55., 3, '2021-08', 'C')]]
        # Dos edificios en julio/agosto; junio a julio cambia la cohorte.
        frames = self.energy.madrid_products(self.spark.createDataFrame(rows, self.energy.energy_schema('madrid')))
        result = {r.period_month: r for r in frames['energy_madrid_monthly'].collect()}
        self.assertEqual(result['2021-02'].variation_percent, 25)
        self.assertEqual(result['2021-02'].peak_rank, 1)
        for month in ('2021-01', '2021-04', '2021-05', '2021-07'):
            self.assertIsNone(result[month].variation_percent)
        self.assertNotIn('2021-03', result)
        self.assertEqual((result['2021-07'].total_kwh, result['2021-07'].buildings), (60, 2))
        zonal = {(r.zone_id, r.period_month): r for r in frames['energy_madrid_zones'].collect()}
        self.assertIsNone(zonal['B', '2021-07'].variation_percent)  # cero anterior con la misma cohorte
        self.assertEqual(zonal['C', '2021-07'].mean_kwh_per_building, 50)

    def test_london_complete_pairs(self):
        start = '2013-01-01T00:00:00'
        rows = [self.energy_row('london', value, household_id=home, hour_start_label=start, interval_end_label='2013-01-01T' + end)
                for value, home, end in [(.3, 'a', '00:30:00'), (.4, 'a', '01:00:00'), (.2, 'b', '00:30:00'),
                                         (.1, 'c', '00:30:00'), (.1, 'c', '00:30:00')]]
        frames = self.energy.london_products(self.spark.createDataFrame(rows, self.energy.energy_schema('london')))
        self.assertEqual([(r.household_id, r.intervals, r.city) for r in frames['energy_london_household_hours'].collect()], [('a', 2, 'London')])
        row = frames['energy_london_hourly'].first()
        self.assertAlmostEqual(row.total_kwh, .7)
        self.assertEqual((row.households, row.peak_rank), (1, 1))

    def test_read_energy_multiline_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            row = self.energy_row('madrid', 10., _id='fixture', building_id=1, period_month='2021-01',
                                  meter_label='total', schema_version='smartcity-energy-v1', source_version='a' * 64)
            content = (json.dumps(row) + '\n').encode()
            (path / 'energy.jsonl').write_bytes(content)
            manifest = {key: row[key] for key in ('schema_version', 'source_id', 'city', 'granularity',
                                                  'data_origin', 'unit', 'source_version')}
            manifest.update(status='PREPARED', count=1, coverage=['2021-01', '2021-01'],
                            output_hashes={'energy.jsonl': hashlib.sha256(content).hexdigest()})
            raw = (json.dumps(manifest, indent=2) + '\n').encode()
            (path / 'manifest.json').write_bytes(raw)
            _, report = self.energy.read_energy(self.spark, str(path), 'madrid')
            self.assertEqual((report['rows'], report['input_kwh']), (1, 10.))
            self.assertEqual(report['manifest_sha256'], hashlib.sha256(raw).hexdigest())

    def test_correlation_and_historical_multiplicity(self):
        rows = []
        for hour, no2, ozone in [(1, 1., 2.), (2, 2., 4.), (3, 3., 6.)]:
            time = f'2025-01-01T0{hour}:00:00Z'
            rows += [self.observation(value, source_id='MAD-AIR', measurement_type=f'MAD-AIR:{kind}', unit='ug/m3', observed_at=time,
                                      raw_reference={'column': f'H0{hour}'}, channel_id=f'c-{kind}')
                     for kind, value in [(8, no2), (14, ozone)]]
        rows += [dict(rows[0], channel_id='alternate'), dict(rows[0], station_id='unpaired'), dict(rows[0], value=None),
                 dict(rows[0], source_year=2026, value=7.), dict(rows[0], source_year=2026, value=8.),
                 dict(rows[2], source_year=2026, observed_at='2026-01-01T02:00:00Z', value=12.)]
        # Los repetidos del año 2026 no deben multiplicar pares históricos.
        rows[-3]['observed_at'] = rows[-2]['observed_at'] = '2026-01-01T01:00:00Z'
        corr, comparative = self.job.historical_pairs(self.observations(rows))
        self.assertEqual(corr.first().paired_hours, 3)
        self.assertAlmostEqual(corr.first().pearson_no2_ozone, 1.)
        result = comparative.first()
        self.assertEqual((result.paired_channel_hours, result.mean_2025, result.mean_2026), (1, 2, 12))

    def test_geography_iot_and_legacy_contracts(self):
        df = self.observations([self.observation(10, _id='one', sensor_id='physical', latitude=40., longitude=-3.,
            coordinate_crs='EPSG:4326', historical_location_verified=False),
            self.observation(11, _id='two', station_id='b', latitude=40., longitude=-3., coordinate_crs='unverified_decimal_geographic'),
            self.observation(12, _id='three', station_id='unknown', latitude=40., longitude=-3., coordinate_crs='unknown'),
            self.observation(13, _id='four')])
        geo = {r.station_id: r for r in self.ind.spatial(df).collect()}
        self.assertEqual(set(geo), {'a', 'b'})
        self.assertTrue(geo['a'].map_ready)
        self.assertFalse(geo['b'].map_ready)
        self.assertIsNone(geo['b'].zone_id)
        iot = self.ind.iot_activity(df)
        self.assertEqual(iot['SP01_sensors'].first().sensor_id, 'physical')
        for row in iot['iot_windows_utc'].collect():
            self.assertEqual(row['count'], 4)
            self.assertAlmostEqual(row.historical_readings_per_second, 4 / row.bucket_seconds)
        inventory = iot['iot_daily_inventory'].first()
        self.assertEqual((inventory['count'], inventory.channels, inventory.stations, inventory.linked_sensors),
                         (4, 1, 3, 1))
        legacy = self.job.products(df)
        self.assertEqual(set(legacy), {
            'SP01_channels', 'SP02_events', 'SP03_daily', 'SP04_correlation', 'SP05_zones',
            'SP06_trends', 'SP07_anomalies', 'SP08_categories', 'SP09_comparison', 'SP10_stations',
            'hourly', 'SP11_speed', 'SP12_congestion',
        })
        self.assertEqual(legacy['SP11_speed'].columns, ['source_day', 'zone_id', 'count', 'sum_speed_kmh'])
        self.assertEqual(legacy['SP12_congestion'].columns, ['source_day', 'zone_id', 'count', 'sum_load'])
        self.assertEqual(legacy['hourly'].columns, ['source_id', 'measurement_type', 'unit', 'source_day', 'source_year',
            'source_month', 'zone_id', 'local_hour', 'count', 'total_value', 'min', 'max', 'demo_events'])
        self.assertEqual(legacy['SP02_events'].collect(), [])

    def test_eventos_sql_cuenta_solo_distritos_conocidos(self):
        rows = [
            self.observation(1, _id='a', demo_event=True, zone_id='madrid:district:1'),
            self.observation(2, _id='b', demo_event=True, zone_id='madrid:district:1'),
            self.observation(3, _id='c', demo_event=True, zone_id=None),
            self.observation(4, _id='d', demo_event=False, zone_id='madrid:district:2'),
        ]
        events = self.job.products(self.observations(rows))['SP02_events'].collect()
        self.assertEqual([(row.zone_id, row['count']) for row in events], [('madrid:district:1', 2)])

    def test_alerts_and_sp10_nulls(self):
        rows = [self.observation(value, source_id='MAD-AIR', measurement_type='MAD-AIR:9', unit='ug/m3', station_id=station,
                                 raw_reference={'column': f'H{n:02d}'})
                for station, value, hours in [('a', 20., 18), ('b', 30., 17), ('c', 10., 24)] for n in range(1, hours + 1)]
        df = self.observations(rows + [rows[0]])
        env = self.ind.environment(df)
        days = self.ind.pm25_days(env)
        alerts = self.ind.environmental_alerts(days)
        result = alerts.collect()
        self.assertEqual([(r.station_id, r.valid_hours, r.official_alert) for r in result], [('a', 18, False)])
        self.assertEqual(result[0].observation_count, 19)
        frames = self.job.products(df)
        frames.update(mobility_hourly=self.ind.mobility(df), environment_daily=self.ind.environmental_daily(env),
                      environment_pm25_days=days, environment_alerts=alerts, **self.ind.iot_activity(df))
        result = {r.indicator: r for r in self.ind.consolidated(self.spark, frames).collect()}
        self.assertIsNone(result['mean_co2'].value)
        self.assertEqual(result['mean_co2'].status, 'not_available')
        self.assertEqual(result['environment_lab_alerts'].value, 1)
        self.assertEqual((result['hourly_energy_peak'].city, result['hourly_energy_peak'].unit), ('London', 'kWh'))
        frames['energy_madrid_monthly'] = self.spark.createDataFrame([('2021-01', float('inf'))], 'period_month string, total_kwh double')
        bad = self.ind.consolidated(self.spark, frames).filter("indicator = 'selected_energy_total'").first()
        self.assertEqual((bad.status, bad.value), ('not_available', None))

    @unittest.skipUnless(importlib.util.find_spec('pyarrow'), 'PyArrow no está disponible para verificar el Parquet')
    def test_run_sample_through_publication_and_verifier(self):
        from sprint2.verificacion.verify_spark import verify_products

        fixture = test_prepare_datasets.PreparationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        archive, v2 = fixture.observations()
        generation, output = fixture.root / 'generation', fixture.root / 'spark-output'
        preparer = test_prepare_datasets.obs
        key = preparer.stable_id('station', 'MAD-TRAFFIC', '4')
        with patch.object(preparer, 'traffic_geography', return_value={key: (-3.7, 40.4, 'M30')}):
            preparer.prepare(archive, v2, generation, include_meteo=True, traffic_geo=fixture.root / 'source.zip')
        directory = sample_supplement(fixture.root)
        subprocess.run([sys.executable, '-B', '-m', 'sprint2.consultas.consultas_spark', '--input',
                        str(generation / 'observations.jsonl'),
                        '--manifest', str(generation / 'manifest.json'), '--output', str(output), '--master', 'local[2]',
                        '--min-records', '4', '--supplement', str(directory)], check=True, timeout=300,
                       env={**os.environ, 'SPARK_LOCAL_DIRS': str(fixture.root), 'SPARK_LOCAL_IP': '127.0.0.1'})
        result = verify_products(generation, output, supplement_dir=directory)
        self.assertEqual((result['run_status'], result['input_records'], result['temperature']),
                         ('PASS_SAMPLE', 4, 'manifest_spark'))
        self.assertEqual(result['supplement']['count'], 3)
        import pyarrow.parquet as pq

        kpis = {r['indicator']: r for r in pq.read_table(output / 'SP10_indicators').to_pylist()}
        self.assertEqual((kpis['mean_co2']['value'], kpis['mean_travel_time']['value']), (410., 15.))
        point, = pq.read_table(output / 'station_geography_monthly').to_pylist()
        self.assertEqual((point['map_ready'], point['location_status'], point['source_id']),
                         (True, 'historical_verified', 'MAD-TRAFFIC'))
