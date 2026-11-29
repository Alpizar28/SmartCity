"""Energía mensual de Madrid y semihoraria de Londres, sin mezclar ciudades."""
import hashlib
import json
import math
import re

from pyspark.sql import Window, functions as F


SCENARIOS = {'madrid': ('MAD-ENERGY', 'Madrid', 'month'), 'london': ('LON-ENERGY', 'London', '30min')}
META = ['source_id', 'city', 'unit', 'data_origin']


def energy_schema(scenario):
    common = '_id string, schema_version string, city string, source_id string, source_version string, ' \
             'data_origin string, unit string, granularity string, zone_id string, value double, ' \
             'raw_reference struct<path:string,row:bigint>'
    if scenario == 'madrid':
        return common + ', building_id long, meter_label string, period_month string'
    return common + ', household_id string, tariff string, interval_end_label string, hour_start_label string, interval_minutes int'


def madrid_products(df):
    def series(zonal):
        keys = META + (['zone_id'] if zonal else [])
        grouped = df.groupBy(*keys, 'period_month').agg(
            F.sum('value').alias('total_kwh'), F.count('*').alias('records'),
            F.countDistinct('building_id').alias('buildings'), F.avg('value').alias('mean_kwh_per_building'),
            F.sort_array(F.collect_set('building_id')).alias('cohort'))
        w = Window.partitionBy(*keys).orderBy('period_month')
        grouped = (grouped.withColumn('previous_period', F.lag('period_month').over(w))
                   .withColumn('previous_kwh', F.lag('total_kwh').over(w))
                   .withColumn('same_cohort', F.col('cohort').eqNullSafe(F.lag('cohort').over(w)))
                   .withColumn('comparable', F.coalesce(F.col('same_cohort') &
                               (F.add_months(F.to_date(F.concat('previous_period', F.lit('-01'))), 1) ==
                                F.to_date(F.concat('period_month', F.lit('-01')))), F.lit(False)))
                   .withColumn('variation_percent', F.when(F.col('comparable') & (F.col('previous_kwh') > 0),
                               100 * (F.col('total_kwh') - F.col('previous_kwh')) / F.col('previous_kwh')))
                   .drop('cohort'))
        return grouped.withColumn('peak_rank', F.dense_rank().over(Window.partitionBy(*keys).orderBy(F.desc('total_kwh'))))

    return {'energy_madrid_monthly': series(False), 'energy_madrid_zones': series(True)}


def london_products(df):
    # UTC en sesión solo permite aritmética sobre etiquetas; la salida sigue sin offset.
    start = F.try_to_timestamp('hour_start_label').cast('long')
    end = F.try_to_timestamp('interval_end_label').cast('long')
    slots = df.withColumn('offset_seconds', end - start)
    grouped = slots.groupBy(*META, 'household_id', 'hour_start_label').agg(
        F.count('*').alias('intervals'), F.min('offset_seconds').alias('first_offset'),
        F.max('offset_seconds').alias('last_offset'), F.count('offset_seconds').alias('parsed_offsets'),
        F.countDistinct(F.struct('tariff')).alias('tariff_count'),
        F.first('tariff').alias('tariff'), F.sum('value').alias('total_kwh'))
    households = (grouped.filter((F.col('intervals') == 2) & (F.col('parsed_offsets') == 2) &
                                 (F.col('first_offset') == 1800) & (F.col('last_offset') == 3600) &
                                 (F.col('tariff_count') == 1))
                  .drop('first_offset', 'last_offset', 'tariff_count', 'parsed_offsets')
                  .withColumn('peak_rank', F.dense_rank().over(Window.partitionBy(*META, 'household_id').orderBy(F.desc('total_kwh')))))
    hourly = households.groupBy(*META, 'hour_start_label').agg(
        F.sum('total_kwh').alias('total_kwh'), F.count('*').alias('households'),
        F.avg('total_kwh').alias('mean_kwh_per_household'), F.max('total_kwh').alias('max_household_kwh'),
        F.sort_array(F.collect_set('household_id')).alias('cohort'))
    w = Window.partitionBy(*META).orderBy('hour_start_label')
    hourly = (hourly.withColumn('previous_hour', F.lag('hour_start_label').over(w))
              .withColumn('previous_kwh', F.lag('total_kwh').over(w))
              .withColumn('comparable', (F.col('cohort').eqNullSafe(F.lag('cohort').over(w))) & F.coalesce(
                  F.to_timestamp('hour_start_label').cast('long') - F.to_timestamp('previous_hour').cast('long') == 3600, F.lit(False)))
              .withColumn('variation_percent', F.when(F.col('comparable') & (F.col('previous_kwh') > 0),
                          100 * (F.col('total_kwh') - F.col('previous_kwh')) / F.col('previous_kwh')))
              .drop('cohort').withColumn('peak_rank', F.dense_rank().over(Window.partitionBy(*META).orderBy(F.desc('total_kwh')))))
    profile = hourly.withColumn('label_hour', F.hour(F.to_timestamp('hour_start_label'))).groupBy(*META, 'label_hour').agg(
        F.sum('total_kwh').alias('total_kwh'), F.sum('households').alias('household_hours'), F.count('*').alias('hours'),
        F.avg('total_kwh').alias('mean_aggregate_kwh')).withColumn('mean_kwh_per_household', F.col('total_kwh') / F.col('household_hours'))
    return {'energy_london_household_hours': households, 'energy_london_hourly': hourly, 'energy_london_profile': profile}


def read_energy(spark, directory, scenario):
    directory = directory.rstrip('/')
    source, city, grain = SCENARIOS[scenario]
    expected = dict(schema_version='smartcity-energy-v1', source_id=source, city=city,
                    granularity=grain, data_origin='observed', unit='kWh')
    try:
        content = spark.read.option('wholetext', True).text(directory + '/manifest.json').take(2)
        if len(content) != 1:
            raise ValueError('Expected one manifest')
        manifest = json.loads(content[0]['value'])
        df = spark.read.schema(energy_schema(scenario)).option('mode', 'FAILFAST').json(directory + '/energy.jsonl')
    except Exception as error:
        raise ValueError(f'Cannot read enabled energy scenario {scenario}: {directory}') from error
    fingerprint = manifest.get('source_version')
    output_sha = manifest.get('output_hashes', {}).get('energy.jsonl', '')
    hex_sha = r'[a-f0-9]{64}'
    if (manifest.get('status') != 'PREPARED' or not re.fullmatch(hex_sha, fingerprint or '')
            or not re.fullmatch(hex_sha, output_sha) or any(manifest.get(k) != v for k, v in expected.items())):
        raise ValueError(f'Invalid energy manifest: {scenario}')
    invalid = (F.col('_id').isNull() | (F.trim('_id') == '') | F.col('value').isNull() |
               F.isnan('value') | (F.col('value') < 0) | (F.col('value') >= float('inf')))
    for key, value in {**expected, 'source_version': fingerprint}.items():
        invalid = invalid | ~F.col(key).eqNullSafe(F.lit(value))
    if scenario == 'madrid':
        entity, period = 'building_id', 'period_month'
        invalid = invalid | (F.col(entity) <= 0) | ~F.col(period).rlike(r'^(?!0000)\d{4}-(0[1-9]|1[0-2])$')
        invalid = invalid | F.col('meter_label').isNull() | (F.trim('meter_label') == '')
    else:
        entity, period = 'household_id', 'interval_end_label'
        invalid = invalid | (F.trim(entity) == '') | ~F.col('interval_minutes').eqNullSafe(F.lit(30)) | F.col('zone_id').isNotNull()
        invalid = invalid | ~F.col('hour_start_label').rlike(r'^(?!0000)\d{4}-\d{2}-\d{2}T\d{2}:00:00$')
        invalid = invalid | ~F.col(period).rlike(r'^(?!0000)\d{4}-\d{2}-\d{2}T\d{2}:(00|30):00$')
        invalid = invalid | F.try_to_timestamp('hour_start_label').isNull() | F.try_to_timestamp(period).isNull()
    info = df.agg(F.count('*').alias('rows'), F.countDistinct('_id').alias('ids'),
                  F.countDistinct(entity, period).alias('natural_keys'), F.countDistinct(entity).alias('entities'),
                  F.countDistinct(period).alias('periods'), F.countDistinct('zone_id').alias('zones'),
                  F.sum('value').alias('input_kwh'),
                  F.min(period).alias('first_period'), F.max(period).alias('last_period'),
                  F.sum(F.coalesce(invalid | F.col(entity).isNull(), F.lit(True)).cast('long')).alias('invalid')).first().asDict()
    if (not info['rows'] or info['invalid'] or info['rows'] != manifest.get('count') or info['ids'] != info['rows']
            or info['natural_keys'] != info['rows'] or [info['first_period'], info['last_period']] != manifest.get('coverage')):
        raise ValueError(f'Energy count, identity, coverage or schema mismatch: {scenario}')
    frames = madrid_products(df) if scenario == 'madrid' else london_products(df)
    check = frames['energy_madrid_monthly' if scenario == 'madrid' else 'energy_london_household_hours'].agg(
        F.count('*').alias('groups'), F.sum('records' if scenario == 'madrid' else 'intervals').alias('represented'),
        F.sum('total_kwh').alias('aggregated_kwh')).first().asDict()
    if check['represented'] != info['rows'] or not math.isclose(check['aggregated_kwh'], info['input_kwh'], rel_tol=1e-9, abs_tol=1e-6):
        raise ValueError(f'Energy incomplete pairs or reconciliation mismatch: {scenario}')
    return frames, {**info, **check, 'directory': directory, 'manifest_input_sha256': output_sha,
                    'manifest_sha256': hashlib.sha256(content[0]['value'].encode()).hexdigest()}
