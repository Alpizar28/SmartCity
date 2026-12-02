import json

import pyarrow as pa
import pyarrow.parquet as pq
from streamlit.testing.v1 import AppTest

from laboratorio import manage

APP_TIMEOUT = 30


def test_spark_evolution_reads_string_dates(tmp_path, monkeypatch):
    monkeypatch.setenv('SMARTCITY_SPARK_OUTPUT', str(tmp_path))
    (tmp_path / 'summary.json').write_text(json.dumps({'status': 'PASS'}))
    pq.write_table(pa.table({
        'source_day': ['2025-01-01', '2025-01-03'],
        'measurement_type': ['MAD-AIR:8'] * 2,
        'unit': ['ug/m3'] * 2,
        'zone_id': pa.array([None, None], type=pa.string()),
        'count': [2, 1],
        'total_value': [40.0, 30.0],
    }), tmp_path / 'SP03_daily')

    app = AppTest.from_file('laboratorio/dashboard.py', default_timeout=APP_TIMEOUT).run()
    app.selectbox(key='measurement').set_value(('spark_daily_evolution', '')).run()

    assert not app.exception
    assert len(app.get('arrow_vega_lite_chart')) == 1


def test_spark_hour_filter_reads_hourly_parquet(tmp_path, monkeypatch):
    monkeypatch.setenv('SMARTCITY_SPARK_OUTPUT', str(tmp_path))
    (tmp_path / 'summary.json').write_text(json.dumps({'status': 'PASS'}))
    common = {'source_day': ['2025-01-01', '2025-01-01'], 'measurement_type': ['MAD-AIR:8'] * 2,
              'unit': ['ug/m3'] * 2, 'zone_id': pa.array([None, None], type=pa.string())}
    pq.write_table(pa.table(dict(common, count=[2, 1], total_value=[40.0, 30.0])), tmp_path / 'SP03_daily')
    pq.write_table(pa.table(dict(common, count=[2, 1], total_value=[40.0, 30.0], local_hour=[8, 9])),
                   tmp_path / 'hourly')

    app = AppTest.from_file('laboratorio/dashboard.py', default_timeout=APP_TIMEOUT).run()
    assert app.metric[0].value == '3'
    app.slider(key='hours:Spark').set_value((9, 9)).run()
    assert not app.exception
    assert app.metric[0].value == '1'
    assert app.metric[1].value == '30,00'
    app.slider(key='hours:Spark').set_value((12, 12)).run()
    assert not app.exception
    assert any('No hay lecturas' in message.value for message in app.info)


def test_hadoop_temperature_uses_observed_hdfs_aggregate(tmp_path, monkeypatch):
    monkeypatch.setenv('SMARTCITY_SPARK_OUTPUT', str(tmp_path))
    report = tmp_path / 'analytics.json'
    destination = '/smartcity/batch-analytics-20261201T210000'
    pattern = destination + '/part-*'
    report.write_text(json.dumps({
        'status': 'EXECUTED', 'format': 'smartcity-hadoop-analytics-v1',
        'destination': destination, 'result_pattern': pattern,
    }))
    monkeypatch.setenv('SMARTCITY_HADOOP_ANALYTICS_REPORT', str(report))

    def hdfs(*args):
        assert args == ('dfs', '-cat', pattern)
        return 'temperature|all|MAD-METEO:83|degC\t3\t30\t10\n'

    monkeypatch.setattr(manage, 'hdfs', hdfs)
    app = AppTest.from_file('laboratorio/dashboard.py', default_timeout=APP_TIMEOUT).run()
    app.selectbox[0].set_value('Hadoop').run()
    app.selectbox(key='measurement').set_value(('hadoop_temp_hist', '')).run()

    assert not app.exception
    assert not app.error
    assert app.metric[0].value == '10,00 °C'


def test_hadoop_temperature_missing_data_is_not_zero(tmp_path, monkeypatch):
    monkeypatch.setenv('SMARTCITY_SPARK_OUTPUT', str(tmp_path))
    report = tmp_path / 'analytics.json'
    destination = '/smartcity/batch-analytics-20261201T210001'
    report.write_text(json.dumps({
        'status': 'EXECUTED', 'format': 'smartcity-hadoop-analytics-v1',
        'destination': destination, 'result_pattern': destination + '/part-*',
    }))
    monkeypatch.setenv('SMARTCITY_HADOOP_ANALYTICS_REPORT', str(report))
    monkeypatch.setattr(manage, 'hdfs', lambda *args: 'unlinked|observed|2025-01\t3\t\t\n')

    app = AppTest.from_file('laboratorio/dashboard.py', default_timeout=APP_TIMEOUT).run()
    app.selectbox[0].set_value('Hadoop').run()
    app.selectbox(key='measurement').set_value(('hadoop_temp_hist', '')).run()

    assert not app.exception
    assert not app.metric
    assert any('no contiene' in message.value for message in app.info)
