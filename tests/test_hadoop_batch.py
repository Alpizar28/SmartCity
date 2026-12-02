import csv
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

from laboratorio import manage
from sprint2.preparacion import prepare
import test_prepare_datasets


def reading(value, **fields):
    row = {'_id': 'reading', 'source_id': 'MAD-METEO', 'measurement_type': 'MAD-METEO:83',
           'unit': 'degC', 'source_day': '2025-01-31', 'observed_at': '2025-01-31T23:00:00Z',
           'channel_id': 'meteo', 'station_id': 'station', 'station_name': 'Estación, "Norte"',
           'zone_id': None, 'sensor_id': None, 'data_origin': 'observed', 'demo_event': False, 'value': value}
    return dict(row, **fields)


def streaming(rows, mapper='map-analytics', reducer='reduce-analytics'):
    def run(mode, text):
        return subprocess.run([sys.executable, '-B', 'sprint2/consultas/consultas_hadoop.py', mode], input=text,
                              encoding='utf-8', capture_output=True, check=True).stdout

    mapped = run(mapper, ''.join(json.dumps(row) + '\n' for row in rows))
    return run(reducer, ''.join(sorted(mapped.splitlines(keepends=True))))


def products(rows):
    return {key: (int(n), total, mean) for key, n, total, mean in
            (line.split('\t') for line in streaming(rows).splitlines())}


class HadoopBatchTests(unittest.TestCase):
    def test_legacy_counts_and_activity(self):
        rows = [reading(5), reading(6), reading(2001, channel_id='traffic', zone_id='zone', demo_event=True)]
        self.assertEqual(streaming(rows, 'map', 'reduce'), 'MAD-METEO|MAD-METEO:83|degC\t3\n')
        self.assertEqual(streaming(rows, 'map-activity', 'reduce'),
                         'channel|meteo|2025-01\t2\nchannel|traffic|2025-01\t1\nevent|zone\t1\n')

    def test_temperature_and_weighted_months(self):
        invalid = [reading(None), reading('n/a'), reading(True), reading(float('inf')), reading(50, unit='degF')]
        humidity = reading(75, measurement_type='MAD-METEO:86', unit='percent')
        result = products([reading(-5, source_day='2024-12-31'), reading(10), reading(25), humidity, *invalid])
        self.assertEqual(result['temperature|all|MAD-METEO:83|degC'], (3, '30', '10'))
        self.assertEqual(result['temperature|2024-12|MAD-METEO:83|degC'], (1, '-5', '-5'))
        self.assertEqual(result['temperature|2025-01|MAD-METEO:83|degC'], (2, '35', '17.5'))
        self.assertEqual(result['temperature_rejected|2025-01|value'], (4, '', ''))
        self.assertEqual(result['temperature_rejected|2025-01|unit'], (1, '', ''))
        self.assertFalse(any(key.startswith('temperature|') for key in products([humidity, *invalid])))
        self.assertEqual(products([]), {})
        self.assertIn('monthly|channel|observed|meteo|2025-01|MAD-METEO|MAD-METEO:86|percent', result)

    def test_sensor_rank_and_channels(self):
        rows = [reading(10, _id=f'{sensor}-{i}', sensor_id=sensor, data_origin='synthetic')
                for sensor, n in [('C', 3), ('B', 2), ('A', 3)] for i in range(n)]
        rows.append(reading(10))
        result = products(rows)
        self.assertEqual([(key, n) for key, (n, _, _) in result.items() if key.startswith('rank|sensor|')],
                         [('rank|sensor|synthetic|1|A', 3), ('rank|sensor|synthetic|1|C', 3),
                          ('rank|sensor|synthetic|2|B', 2)])
        self.assertEqual(result['count|channel|synthetic|meteo'][0], 8)
        self.assertEqual(result['count|channel|observed|meteo'][0], 1)
        self.assertEqual(result['unlinked|observed|2025-01'][0], 1)
        self.assertNotIn('count|sensor|observed|meteo', result)

    def test_events_and_separate_monthly_units(self):
        def event(value, **fields):
            row = reading(value, source_id='MAD-TRAFFIC', measurement_type='MAD-TRAFFIC:intensidad',
                          unit='veh/h', zone_id='district', demo_event=True)
            return dict(row, **fields)

        result = products([event(2001), event(2100, zone_id=None), event(2000), event(2500, demo_event=False),
                           event(2200, source_id='MAD-AIR'), event(3000, data_origin='synthetic'),
                           event(4, unit='different'), event(5, source_day='2026-01-01')])
        self.assertEqual({k: v[0] for k, v in result.items() if k.startswith('event_demo|')},
                         {'event_demo|MAD-TRAFFIC|2025-01|known|district': 1,
                          'event_demo|MAD-TRAFFIC|2025-01|unknown': 1})
        for key in ('2025-01|MAD-TRAFFIC|MAD-TRAFFIC:intensidad|different',
                    '2026-01|MAD-TRAFFIC|MAD-TRAFFIC:intensidad|veh/h'):
            self.assertEqual(result['monthly|channel|observed|meteo|' + key][0], 1)

    def test_preparer_integration_and_csv(self):
        fixture = test_prepare_datasets.PreparationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        archive, v2 = fixture.observations()
        output = fixture.root / 'extended'
        manifest = prepare.prepare(archive, v2, output, include_meteo=True)
        self.assertEqual(prepare.digest(output / 'observations.jsonl'), manifest['output_hashes']['observations.jsonl'])
        rows = [json.loads(line) for line in (output / 'observations.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), len({r['_id'] for r in rows}))
        result = products(rows)
        self.assertEqual(result['temperature|2025-01|MAD-METEO:83|degC'], (1, '-2.5', '-2.5'))
        self.assertNotIn('temperature|2025-02|MAD-METEO:83|degC', result)
        self.assertEqual(sum(n for key, (n, _, _) in result.items() if key.startswith('count|channel|')), 4)
        stream = StringIO(newline='')
        self.assertEqual(manage.write_csv_sample(map(json.dumps, [reading(1.5), *rows]), stream, 2), 2)
        parsed = csv.DictReader(StringIO(stream.getvalue(), newline=''))
        self.assertEqual(parsed.fieldnames, list(manage.CSV_FIELDS))
        first, second = list(parsed)
        self.assertEqual((first['station_name'], first['zone_id'], first['value'], first['unit']),
                         ('Estación, "Norte"', '', '1.5', 'degC'))
        self.assertEqual(second['_id'], rows[0]['_id'])

    def test_hdfs_commands_with_mocks(self):
        content = 'sensor_id,value,unit\nfixture-A,10,degC\n'
        sha = hashlib.sha256(content.encode()).hexdigest()
        remote, recovered = '/smartcity/demo/fixed/demo.csv', '/tmp/smartcity-demo-fixed.csv'
        with patch.object(manage, 'uuid4', return_value=SimpleNamespace(hex='fixed')), \
                patch.object(manage, 'hdfs', side_effect=['', '', '', 'listing', content, '', '']) as hdfs, \
                patch.object(manage, 'compose', return_value=SimpleNamespace(stdout=sha + '\n')) as compose:
            self.assertEqual(manage.demo_hdfs()['sha256'], sha)
            self.assertEqual(hdfs.call_args_list, [call('dfs', '-mkdir', '-p', '/smartcity/demo'),
                call('dfs', '-mkdir', '/smartcity/demo/fixed'), call('dfs', '-put', '-', remote, input_text=content),
                call('dfs', '-ls', '/smartcity/demo/fixed'), call('dfs', '-cat', remote),
                call('dfs', '-get', remote, recovered), call('dfs', '-rm', remote)])
            compose.assert_called_once_with('exec', '-T', 'namenode', 'sha256sum', recovered)
        with patch.object(manage, 'hdfs', side_effect=['', '', '', 'listing', content, '']) as hdfs, \
                patch.object(manage, 'compose', return_value=SimpleNamespace(stdout='wrong\n')):
            with self.assertRaisesRegex(ValueError, 'demo file retained'):
                manage.demo_hdfs()
            self.assertFalse(any('-rm' in command.args for command in hdfs.call_args_list))
        with patch.object(manage, 'hdfs', return_value=json.dumps({'status': 'PREPARED',
                'contract': 'smartcity-analytics-v1', 'output_hashes': {'observations.jsonl': sha}})) as hdfs, \
                patch.object(manage, 'compose', return_value=SimpleNamespace(stdout='', stderr='')) as compose:
            report = manage.batch(analytics=True)
            args = compose.call_args.args
            self.assertIn('mapreduce.framework.name=local', args)
            self.assertIn('mapreduce.job.reduces=1', args)
            self.assertIn('/jobs/consultas/consultas_hadoop.py', args)
            self.assertIn('/usr/bin/python consultas_hadoop.py map-analytics', args)
            self.assertIn('/usr/bin/python consultas_hadoop.py reduce-analytics', args)
            self.assertEqual(report['input_sha256'], sha)
            hdfs.assert_called_once_with('dfs', '-cat', '/smartcity/final/manifest.json')

    def test_upload_validation_and_csv_digest(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(manage, 'ROOT', Path(temp)), \
                patch.object(manage, 'hdfs', return_value='') as hdfs:
            path = Path(temp) / 'data' / 'sample'
            path.mkdir(parents=True)
            raw = path / 'observations.jsonl'
            raw.write_text(json.dumps(reading(1.5)) + '\n')
            manifest = path / 'manifest.json'
            manifest.write_text(json.dumps({'status': 'PREPARED', 'contract': 'smartcity-analytics-v1',
                'output_hashes': {raw.name: manage.sha256_file(raw)}}))
            report = manage.upload_csv(path, 1)
            sent = hdfs.call_args.kwargs['input_text']
            self.assertEqual(report['csv_sha256'], hashlib.sha256(sent.encode()).hexdigest())
            self.assertTrue(report['destination'].startswith('/smartcity/exports/observations-'))
            raw.write_text('{}\n')
            hdfs.reset_mock()
            with self.assertRaisesRegex(ValueError, 'Changed generation'):
                manage.upload_csv(path, 1)
            hdfs.assert_not_called()
            energy = path / 'energy.jsonl'
            energy.write_text('{}\n')
            manifest.write_text(json.dumps({'status': 'PREPARED', 'schema_version': 'smartcity-energy-v1',
                'source_id': 'LON-ENERGY', 'city': 'London', 'granularity': '30min', 'unit': 'kWh',
                'data_origin': 'observed', 'output_hashes': {energy.name: manage.sha256_file(energy)}}))
            report = manage.upload_energy(path)
            self.assertEqual(report['destination'], '/smartcity/energy/london-half-hour/sample')
            self.assertEqual(hdfs.call_args, call('dfs', '-put', '/inputs/sample/manifest.json',
                                                 report['destination'] + '/manifest.json'))
