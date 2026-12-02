"""SP01–SP12 con DataFrames/Spark SQL, entrada local o HDFS.

Salida NUEVA. Nunca etiqueta una ejecución local como un clúster entre máquinas.
Compatible con Spark 3.5.6 (Docker) y 4.0.1 (entorno Python local).
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time

from pyspark.sql import SparkSession, Window, functions as F, types as T

from sprint2.consultas import spark_energy, spark_indicators as indicators
from sprint2.preparacion import supplement


# Esquema fijo: Spark no infiere los tipos.
def schema():
    strings = ('_id', 'channel_id', 'station_id', 'station_name', 'source_id', 'source_version',
               'measurement_type', 'unit', 'observed_at', 'original_time', 'source_day', 'zone_id',
               'schema_version', 'record_hash', 'element_type', 'coordinate_crs', 'sensor_id', 'data_origin', 'input_contract')
    fields = [T.StructField(name, T.StringType()) for name in strings]
    fields += [T.StructField(name, T.DoubleType()) for name in
               ('value', 'latitude', 'longitude', 'speed_kmh', 'occupancy_percent', 'load_index')]
    fields += [T.StructField(name, T.IntegerType()) for name in ('source_year', 'source_month')]
    fields += [T.StructField('demo_event', T.BooleanType()),
               T.StructField('historical_location_verified', T.BooleanType()),
               T.StructField('raw_reference', T.StructType([T.StructField('column', T.StringType())]))]
    return T.StructType(fields)


# SP02 — Distribución geográfica de eventos (Spark SQL)
# Cuenta los eventos de demostración con distrito conocido.
EVENTOS_SQL = """
SELECT zone_id, COUNT(*) AS count
FROM smartcity_observations
WHERE demo_event = true AND zone_id IS NOT NULL
GROUP BY zone_id
"""


def eventos_por_zona(df):
    df.createOrReplaceTempView('smartcity_observations')
    return df.sparkSession.sql(EVENTOS_SQL)


def consulta_movilidad(spark, df):
    df.createOrReplaceTempView('smartcity_observations')
    return spark.sql(indicators.MOBILITY_SQL)


# Consultas SP01–SP12 del dashboard. SP04 y SP09 se calculan en
# historical_pairs(); el reporte SP10 se arma en spark_indicators.consolidated().
def products(df):
    keys = ['source_id', 'measurement_type', 'unit']

    # SP03 — Evolución temporal de indicadores urbanos
    # Resumen diario por fuente, variable, unidad y distrito.
    daily = df.groupBy(
        *keys, 'source_day', 'source_year', 'source_month', 'zone_id'
    ).agg(
        F.count('*').alias('count'),
        F.sum('value').alias('total_value'),
        F.avg('value').alias('mean'),
        F.min('value').alias('min'),
        F.max('value').alias('max'),
        F.sum(F.col('demo_event').cast('long')).alias('demo_events'),
        F.avg('speed_kmh').alias('speed_kmh'),
        F.avg('occupancy_percent').alias('occupancy_percent'),
        F.avg('load_index').alias('load_index'),
    )

    # SP08 — Agrupamiento por categorías
    categories = df.groupBy(*keys).agg(
        F.count('*').alias('count'),
        F.sum('value').alias('total_value'),
        F.avg('value').alias('mean'),
        F.min('value').alias('min'),
        F.max('value').alias('max'),
    )

    # SP01 — Sensores que generan más información
    # Estos son los conteos por canal. El ranking por sensor físico está
    # en spark_indicators.iot_activity(), en el bloque SP01_sensors.
    channels = df.groupBy(
        'source_id', 'channel_id', 'station_name', 'measurement_type', 'unit'
    ).count()

    # SP02 — Distribución geográfica de eventos
    # La consulta SQL está en EVENTOS_SQL, arriba.
    events = eventos_por_zona(df)

    # SP05 — Ranking de zonas con mayor actividad
    # Este conteo es la entrada de zone_ranking(), que asigna las posiciones.
    zones = df.filter(F.col('zone_id').isNotNull()).groupBy('zone_id', *keys).count()

    # SP06 — Tendencias por periodo
    # Promedio móvil de siete días, ponderado por cantidad de lecturas.
    trend_window = (
        Window.partitionBy(*keys, 'zone_id')
        .orderBy(F.unix_timestamp('source_day', 'yyyy-MM-dd'))
        .rangeBetween(-6 * 86400, 0)
    )
    trend = daily.withColumn(
        'rolling_7d',
        F.sum('total_value').over(trend_window) / F.sum('count').over(trend_window),
    )

    # SP07 — Detección de anomalías
    # Cuenta las lecturas cuyo z-score absoluto supera 3.
    baseline_keys = ['channel_id', *keys]
    stats = df.groupBy(*baseline_keys).agg(
        F.avg('value').alias('baseline_mean'),
        F.stddev_samp('value').alias('baseline_std'),
    )
    anomalies = (
        df.join(stats, baseline_keys)
        .filter(F.col('baseline_std') > 0)
        .withColumn('z_score', (F.col('value') - F.col('baseline_mean')) / F.col('baseline_std'))
    )
    anomalies = (
        anomalies.filter(F.abs('z_score') > 3)
        .groupBy(*keys, 'source_year')
        .agg(
            F.count('*').alias('anomaly_count'),
            F.max(F.abs('z_score')).alias('max_abs_z'),
        )
    )

    # SP04 — Correlación entre NO₂ y ozono
    # SP09 — Comparación entre 2025 y 2026
    # Los dos cálculos están separados y señalizados en historical_pairs().
    air = df.filter(F.col('source_id') == 'MAD-AIR')
    correlations, comparison = historical_pairs(air)

    # SP10 — Estaciones con más lecturas
    # El reporte «Dashboard analítico» se calcula en spark_indicators.consolidated().
    stations = df.groupBy(
        'station_id', 'station_name', 'source_id', 'latitude', 'longitude', 'coordinate_crs'
    ).count()
    # Serie horaria auxiliar para los filtros del dashboard.
    hourly = (
        df.withColumn('local_hour', F.hour(F.to_timestamp('original_time')))
        .groupBy(*keys, 'source_day', 'source_year', 'source_month', 'zone_id', 'local_hour')
        .agg(
            F.count('*').alias('count'),
            F.sum('value').alias('total_value'),
            F.min('value').alias('min'),
            F.max('value').alias('max'),
            F.sum(F.col('demo_event').cast('long')).alias('demo_events'),
        )
    )

    traffic = df.filter(F.col('source_id') == 'MAD-TRAFFIC')

    # SP11 — Velocidad promedio en M-30
    # Guarda la suma y el conteo de velocidades válidas por día y distrito.
    speed = (
        traffic.filter(
            (F.col('element_type') == 'M30')
            & indicators.finite('speed_kmh')
            & (F.col('speed_kmh') >= 0)
        )
        .groupBy('source_day', 'zone_id')
        .agg(
            F.count('speed_kmh').alias('count'),
            F.sum('speed_kmh').alias('sum_speed_kmh'),
        )
    )

    # SP12 — Congestión en vías urbanas
    # Guarda la suma y el conteo de índices de carga válidos por día y distrito.
    congestion = (
        traffic.filter((F.col('element_type') == 'URB') & F.col('load_index').between(0, 100))
        .groupBy('source_day', 'zone_id')
        .agg(
            F.count('load_index').alias('count'),
            F.sum('load_index').alias('sum_load'),
        )
    )

    return {
        'SP01_channels': channels,
        'SP02_events': events,
        'SP03_daily': daily,
        'SP04_correlation': correlations,
        'SP05_zones': zones,
        'SP06_trends': trend,
        'SP07_anomalies': anomalies,
        'SP08_categories': categories,
        'SP09_comparison': comparison,
        'SP10_stations': stations,
        'hourly': hourly,
        'SP11_speed': speed,
        'SP12_congestion': congestion,
    }


# SP05 — Ranking de zonas con mayor actividad: los empates comparten posición.
def zone_ranking(zones):
    totals = zones.groupBy('zone_id').agg(F.sum('count').alias('count'))
    rank = Window.orderBy(F.desc('count'))
    return totals.withColumn('activity_rank', F.dense_rank().over(rank)).orderBy('activity_rank', 'zone_id')


def historical_pairs(air):
    air = air.filter((F.col('data_origin') == 'observed') & indicators.finite('value'))

    def station_hour(kind, name):
        return (
            air.filter((F.col('measurement_type') == kind) & (F.col('unit') == 'ug/m3'))
            .groupBy('station_id', 'observed_at')
            .agg(F.avg('value').alias(name))
        )

    # SP04 — Correlación entre NO₂ y ozono
    # Un promedio por magnitud y estación-hora evita pares múltiples.
    paired = station_hour('MAD-AIR:8', 'no2').join(
        station_hour('MAD-AIR:14', 'ozone'),
        ['station_id', 'observed_at'],
    )
    correlations = paired.agg(
        F.count('*').alias('paired_hours'),
        F.stddev_pop('no2').alias('sx'),
        F.stddev_pop('ozone').alias('sy'),
        F.corr('no2', 'ozone').alias('pearson'),
    )
    correlations = correlations.select(
        'paired_hours',
        F.when(
            (F.col('paired_hours') >= 2) & (F.col('sx') > 0) & (F.col('sy') > 0),
            F.col('pearson'),
        ).alias('pearson_no2_ozone'),
    )

    # SP09 — Comparación entre 2025 y 2026
    # Empareja las franjas que tienen una sola lectura por año.
    common = (
        air.filter(F.col('source_month') <= 8)
        .withColumn('day_of_month', F.substring('source_day', 9, 2))
        .withColumn('hour_slot', F.col('raw_reference.column'))
    )
    common = common.filter(F.col('hour_slot').rlike(r'^H(0[1-9]|1[0-9]|2[0-4])$'))
    pairing = ['channel_id', 'measurement_type', 'unit', 'source_month', 'day_of_month', 'hour_slot']

    def yearly_slots(year):
        return (
            common.filter(F.col('source_year') == year)
            .groupBy(*pairing)
            .agg(
                F.count('*').alias(f'slots_{year}'),
                F.min('value').alias(f'value_{year}'),
            )
        )

    first, second = yearly_slots(2025), yearly_slots(2026)
    paired_slot = F.coalesce(
        (F.col('slots_2025') == 1) & (F.col('slots_2026') == 1),
        F.lit(False),
    )
    comparison = (
        first.join(second, pairing, 'full')
        .groupBy('measurement_type', 'unit', 'source_month')
        .agg(
            F.count(F.when(paired_slot, 1)).alias('paired_channel_hours'),
            F.countDistinct(F.when(paired_slot, F.col('channel_id'))).alias('paired_channels'),
            F.avg(F.when(paired_slot, F.col('value_2025'))).alias('mean_2025'),
            F.avg(F.when(paired_slot, F.col('value_2026'))).alias('mean_2026'),
            F.count(F.when(~paired_slot, 1)).alias('discarded_pair_keys'),
        )
    )
    comparison = comparison.filter(F.col('paired_channel_hours') > 0)

    return correlations, comparison.withColumn('delta', F.col('mean_2026') - F.col('mean_2025'))


# Exige el mínimo de registros y no reescribe una carpeta de salida existente.
def run(input_path, manifest_path, output, master=None, min_records=1_000_000, energy_dirs=None, event_log=False,
        supplement_dir=None):
    if output.exists():
        raise ValueError('Use a new output directory; previous evidence is immutable')
    manifest = json.loads(manifest_path.read_text())
    builder = SparkSession.builder.appName('SmartCity-final-SP01-SP10').config(
        'spark.sql.session.timeZone', 'UTC').config('spark.sql.shuffle.partitions', '8').config(
        'spark.sql.adaptive.enabled', 'true')
    if master:
        builder = builder.master(master)
    event_directory = None
    if event_log:
        event_directory = output.with_name(output.name + '-events').resolve()
        event_directory.mkdir(parents=True)
        builder.config('spark.eventLog.enabled', 'true').config('spark.eventLog.compress', 'false').config(
            'spark.eventLog.dir', event_directory.as_uri())
    spark = builder.getOrCreate()
    started = time.perf_counter()
    spark.sparkContext.setLogLevel('WARN')
    try:
        if input_path.startswith('hdfs://'):
            remote_manifest = input_path.rsplit('/', 1)[0] + '/manifest.json'
            sealed = spark.read.text(remote_manifest, wholetext=True).take(2)
            if len(sealed) != 1 or json.loads(sealed[0]['value']) != manifest:
                raise ValueError('HDFS and local observation manifests differ')
        df = spark.read.schema(schema()).option('mode', 'FAILFAST').json(input_path).cache()
        count = df.count()
        if min_records < 1:
            raise ValueError('min_records must be at least 1')
        if count != manifest['count'] or count < min_records:
            raise ValueError(f'Input count mismatch or below minimum ({min_records})')
        invalid = df.filter(F.col('_id').isNull() | ~indicators.finite('value') |
                            F.try_to_timestamp('observed_at').isNull() | F.try_to_timestamp('original_time').isNull() |
                            F.col('source_day').isNull() | F.col('channel_id').isNull() |
                            F.col('source_id').isNull() | F.col('measurement_type').isNull() | F.col('unit').isNull() |
                            ~F.col('data_origin').eqNullSafe(F.lit('observed')) |
                            ~F.col('schema_version').eqNullSafe(F.lit('smartcity-analytics-v1'))).count()
        unique = df.select('_id').distinct().count()
        if invalid or unique != count:
            raise ValueError('Null/invalid/duplicate input')
        frames = products(df)
        env = indicators.environment(df)
        days = indicators.pm25_days(env)
        frames.update(mobility_hourly=consulta_movilidad(spark, df), environment_daily=indicators.environmental_daily(env),
                      environment_pm25_days=days, environment_alerts=indicators.environmental_alerts(days),
                      station_geography_monthly=indicators.spatial(df), **indicators.iot_activity(df))
        energy = {}
        for scenario, directory in (energy_dirs or {}).items():
            extra, energy[scenario] = spark_energy.read_energy(spark, directory, scenario)
            frames.update(extra)
        supplement_info = None
        if supplement_dir is not None:
            extra, supplement_info = supplement.products(spark, supplement_dir)
            frames.update(extra)
        output.mkdir(parents=True)
        result = {}
        saved_frames = {}
        for name, frame in frames.items():
            writing = time.perf_counter()
            frame.write.mode('error').parquet(str(output / name))
            saved = spark.read.parquet(str(output / name))
            saved_frames[name] = saved
            result[name] = {'rows': saved.count(), 'write_and_count_seconds': time.perf_counter() - writing}
            print(name, result[name], flush=True)
        ranking = 'SP05_zone_ranking'
        zone_ranking(saved_frames['SP05_zones']).write.mode('error').parquet(str(output / ranking))
        result[ranking] = {'rows': spark.read.parquet(str(output / ranking)).count()}
        profile = 'mobility_period_hourly'
        indicators.mobility_period(saved_frames['mobility_hourly']).write.mode('error').parquet(str(output / profile))
        result[profile] = {'rows': spark.read.parquet(str(output / profile)).count()}
        indicator_name = 'SP10_indicators'
        indicators.consolidated(spark, saved_frames).write.mode('error').parquet(str(output / indicator_name))
        result[indicator_name] = {'rows': spark.read.parquet(str(output / indicator_name)).count()}
        categories = [row.asDict() for row in saved_frames['SP08_categories'].collect()]
        if (set(manifest['reference_by_measurement']) != {row['measurement_type'] for row in categories}
                or sum(row['count'] for row in categories) != count):
            raise ValueError('Independent category coverage mismatch')
        for row in categories:
            reference = manifest['reference_by_measurement'][row['measurement_type']]
            if (row['count'] != reference['count'] or row['min'] != reference['min'] or row['max'] != reference['max']
                    or row['unit'] != reference['unit']):
                raise ValueError('Independent count/extrema reference mismatch')
            if not math.isclose(row['total_value'], reference['sum'], rel_tol=1e-9, abs_tol=1e-6):
                raise ValueError('Independent sum reference mismatch')
        (output / 'daily-plan.txt').write_text(frames['SP03_daily']._jdf.queryExecution().toString())
        (output / 'mobility.sql').write_text(indicators.MOBILITY_SQL)
        (output / 'mobility-plan.txt').write_text(frames['mobility_hourly']._jdf.queryExecution().toString())
        executors = str(spark.sparkContext._jsc.sc().getExecutorMemoryStatus().toString())
        academic = min_records >= 1_000_000 and count >= 1_000_000
        limits = ['Single-host demonstration, not multi-machine resilience',
            'Events are demo intensity >2000 veh/h; anomaly baseline uses full historical input',
            'No official alerts or inferred sensor identities; supplement scenarios do not represent Madrid',
            'Interannual comparison uses exactly paired channel/month/day/H-slot observations',
            'Air district unknown; geospatial inventory has unverified historical validity']
        if not academic:
            limits.append('Sample or smoke run: below the academic minimum of 1000000 records')
        summary = {'status': 'PASS' if academic else 'PASS_SAMPLE',
            'data_origin': manifest.get('data_origin', 'observado'),
            'min_records_required': min_records,
            'spark_version': spark.version, 'master': spark.sparkContext.master,
            'application_id': spark.sparkContext.applicationId, 'input_uri': input_path,
            'input_manifest_sha256': hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            'code_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'module_sha256': {Path(m.__file__).name: hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
                              for m in (indicators, spark_energy, supplement)},
            'input_records': count, 'unique_ids': unique, 'input_partitions': df.rdd.getNumPartitions(),
            'executor_memory_status': executors, 'independent_reference_verified': True,
            'products': result, 'categories': categories, 'elapsed_seconds': time.perf_counter() - started,
            'supplement': supplement_info,
            'energy': {name: ({'status': 'verified', **energy[name]} if name in energy else {'status': 'not_requested'})
                       for name in ('madrid', 'london')},
            'event_log_directory': event_directory.name if event_directory else None,
            'finished_at_utc': datetime.now(timezone.utc).isoformat(),
            'limits': limits}
        with (output / 'summary.json').open('x') as stream:
            json.dump(summary, stream, indent=2, allow_nan=False)
        return summary
    finally:
        spark.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--master')
    parser.add_argument('--min-records', type=int, default=1_000_000,
                        help='Academic runs keep the default of 1000000. Lower it only for a labeled sample.')
    parser.add_argument('--energy-madrid', default=os.environ.get('SMARTCITY_ENERGY_MADRID'))
    parser.add_argument('--energy-london', default=os.environ.get('SMARTCITY_ENERGY_LONDON'))
    parser.add_argument('--supplement', type=Path, default=os.environ.get('SMARTCITY_SUPPLEMENT'))
    parser.add_argument('--event-log', action='store_true', default=os.environ.get('SMARTCITY_SPARK_EVENT_LOG') == '1')
    args = parser.parse_args()
    energy_dirs = {key: value for key, value in [('madrid', args.energy_madrid), ('london', args.energy_london)] if value}
    print(json.dumps(run(args.input, args.manifest, args.output, args.master, args.min_records, energy_dirs,
                         args.event_log, args.supplement), indent=2))
