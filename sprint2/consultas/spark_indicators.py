"""Productos adicionales de la generación principal Madrid."""
from pyspark.sql import Window, functions as F


MOBILITY_SQL = """
WITH selected AS (
 SELECT source_day, zone_id, hour(to_timestamp(original_time)) AS local_hour,
        value, speed_kmh, occupancy_percent, load_index, element_type
 FROM smartcity_observations
 WHERE data_origin = 'observed' AND source_id = 'MAD-TRAFFIC'
   AND measurement_type = 'MAD-TRAFFIC:intensidad' AND unit = 'veh/h'
   AND input_contract = 'madrid-draft-v2'
   AND value >= 0 AND value < CAST('Infinity' AS DOUBLE) AND NOT isnan(value)
   AND original_time IS NOT NULL AND element_type IN ('URB', 'M30')
), profiles AS (
 SELECT source_day, zone_id, grouping(zone_id) AS all_zones, local_hour,
        count(*) AS observation_count, avg(value) AS mean_intensity_veh_h,
        sum(value) / 4.0 AS estimated_passages,
        avg(CASE WHEN element_type = 'M30' AND speed_kmh >= 0 AND speed_kmh < CAST('Infinity' AS DOUBLE) THEN speed_kmh END) AS mean_speed_kmh,
        count(CASE WHEN element_type = 'M30' AND speed_kmh >= 0 AND speed_kmh < CAST('Infinity' AS DOUBLE) THEN 1 END) AS speed_count,
        avg(CASE WHEN element_type = 'URB' AND load_index BETWEEN 0 AND 100 THEN load_index END) AS mean_urb_load_index,
        count(CASE WHEN element_type = 'URB' AND load_index BETWEEN 0 AND 100 THEN 1 END) AS load_count,
        avg(CASE WHEN occupancy_percent BETWEEN 0 AND 100 THEN occupancy_percent END) AS mean_occupancy_percent,
        count(CASE WHEN occupancy_percent BETWEEN 0 AND 100 THEN 1 END) AS occupancy_count
 FROM selected WHERE local_hour IS NOT NULL AND source_day IS NOT NULL
 GROUP BY GROUPING SETS ((source_day, zone_id, local_hour), (source_day, local_hour))
)
SELECT *, dense_rank() OVER (PARTITION BY source_day, all_zones, zone_id ORDER BY mean_intensity_veh_h DESC) AS intensity_rank
FROM profiles ORDER BY source_day, all_zones, zone_id, intensity_rank, local_hour
"""

PM25_THRESHOLD = 15.0  # OMS 2021, guía de media de 24 horas, no umbral oficial de aviso.
PM25_MIN_HOURS = 18  # mínimo de cobertura del laboratorio (75% de 24 horas nominales).
PM25_GUIDE = 'https://www.who.int/publications/i/item/9789240034228'


def finite(name):
    col = F.col(name)
    return col.isNotNull() & ~F.isnan(col) & (F.abs(col) < float('inf'))


def mobility(df):
    df.createOrReplaceTempView('smartcity_observations')
    return df.sparkSession.sql(MOBILITY_SQL)


def mobility_period(hourly):
    metrics = [('mean_intensity_veh_h', 'observation_count'), ('mean_speed_kmh', 'speed_count'),
               ('mean_urb_load_index', 'load_count'), ('mean_occupancy_percent', 'occupancy_count')]
    scope = ['all_zones', 'zone_id']
    profile = hourly.groupBy(*scope, 'local_hour').agg(
        F.min('source_day').alias('period_start'), F.max('source_day').alias('period_end'),
        F.sum('estimated_passages').alias('estimated_passages'),
        *(F.sum(n).alias(n) for _, n in metrics),
        *(F.try_divide(F.sum(F.col(mean) * F.col(n)), F.sum(n)).alias(mean) for mean, n in metrics))
    return profile.withColumn('intensity_rank', F.dense_rank().over(
        Window.partitionBy(*scope).orderBy(F.desc('mean_intensity_veh_h'))))


def environment(df):
    source, kind, unit = (F.col(k) for k in ('source_id', 'measurement_type', 'unit'))
    return df.filter((F.col('data_origin') == 'observed') & finite('value') & (
        ((source == 'MAD-METEO') & (kind == 'MAD-METEO:83') & (unit == 'degC')) |
        ((source == 'MAD-METEO') & (kind == 'MAD-METEO:86') & (unit == 'percent') & F.col('value').between(0, 100)) |
        ((source == 'MAD-AIR') & (kind == 'MAD-AIR:9') & (unit == 'ug/m3'))))


def environmental_daily(env):
    return env.groupBy('source_id', 'measurement_type', 'unit', 'data_origin', 'source_day').agg(
        F.count('*').alias('count'), F.sum('value').alias('total_value'), F.avg('value').alias('mean'),
        F.min('value').alias('min'), F.max('value').alias('max'))


def pm25_days(env):
    # Promedia canales coincidentes por estación/franja, no pesa más una hora por tener más canales.
    slots = (env.filter((F.col('measurement_type') == 'MAD-AIR:9') & F.col('station_id').isNotNull())
             .withColumn('slot', F.col('raw_reference.column')).filter(F.col('slot').rlike(r'^H(0[1-9]|1[0-9]|2[0-4])$'))
             .groupBy('station_id', 'source_day', 'source_id', 'measurement_type', 'unit', 'slot')
             .agg(F.avg('value').alias('slot_mean'), F.count('*').alias('slot_observations')))
    return slots.groupBy('station_id', 'source_day', 'source_id', 'measurement_type', 'unit').agg(
        F.avg('slot_mean').alias('daily_mean'), F.count('*').alias('valid_hours'),
        F.sum('slot_observations').alias('observation_count'))


def environmental_alerts(days):
    rule = 'pm25_daily_lab_who2021_v1'
    return (days.filter((F.col('valid_hours') >= PM25_MIN_HOURS) & (F.col('daily_mean') > PM25_THRESHOLD))
            .withColumn('threshold', F.lit(PM25_THRESHOLD)).withColumn('min_valid_hours', F.lit(PM25_MIN_HOURS))
            .withColumn('rule_id', F.lit(rule)).withColumn('rule_reference', F.lit(PM25_GUIDE))
            .withColumn('data_origin', F.lit('derived')).withColumn('official_alert', F.lit(False))
            .withColumn('alert_id', F.sha2(F.to_json(F.struct('station_id', 'source_day', 'rule_id')), 256)))


def spatial(df):
    bounds = F.col('latitude').between(-90, 90) & F.col('longitude').between(-180, 180)
    crs = F.lower('coordinate_crs')
    wgs84 = bounds & crs.isin('epsg:4326', 'wgs84', 'wgs 84')
    inventory = bounds & (crs == 'unverified_decimal_geographic')
    return (df.filter(F.col('station_id').isNotNull() & (wgs84 | inventory) & finite('value'))
            .withColumn('map_ready', F.coalesce(wgs84, F.lit(False)))
            .withColumn('location_status', F.when(inventory, 'inventory_crs_unverified')
                        .when(F.col('historical_location_verified'), 'historical_verified').otherwise('inventory_wgs84'))
            .groupBy('station_id', 'station_name', 'source_id', 'zone_id', 'latitude', 'longitude', 'coordinate_crs',
                     'historical_location_verified', 'map_ready', 'location_status', 'measurement_type', 'unit',
                     'data_origin', 'source_year', 'source_month')
            .agg(F.count('*').alias('count'), F.avg('value').alias('mean')))


def iot_activity(df):
    keys = ['source_id', 'measurement_type', 'unit', 'data_origin', 'zone_id']
    time = F.to_timestamp('observed_at')
    buckets = F.array(*(F.struct(F.lit(grain).alias('granularity'), F.date_trunc(grain, time).alias('bucket_start_utc'),
                                F.lit(seconds).alias('bucket_seconds'))
                        for grain, seconds in [('second', 1), ('minute', 60), ('hour', 3600), ('day', 86400)]))
    windows = (df.select(*keys, F.explode(buckets).alias('bucket')).select(*keys, 'bucket.*')
               .filter(F.col('bucket_start_utc').isNotNull()).groupBy(*keys, 'granularity', 'bucket_start_utc', 'bucket_seconds')
               .count().withColumn('historical_readings_per_second', F.col('count') / F.col('bucket_seconds')))

    channels = df.groupBy(*keys, 'channel_id', 'station_id').agg(
        F.count('*').alias('count'),
        F.min('observed_at').alias('first_observed_at'),
        F.max('observed_at').alias('last_observed_at'),
    )

    # SP01: ranking de sensores identificados, separado por origen de los datos.
    sensors = (
        df.filter(F.col('sensor_id').isNotNull() & (F.trim('sensor_id') != ''))
        .groupBy('sensor_id', 'data_origin')
        .agg(
            F.count('*').alias('count'),
            F.min('observed_at').alias('first_observed_at'),
            F.max('observed_at').alias('last_observed_at'),
        )
    )
    sensors = sensors.withColumn(
        'activity_rank',
        F.dense_rank().over(Window.partitionBy('data_origin').orderBy(F.desc('count'))),
    )

    # Reduce a una fila por identidad/día antes de calcular varios distintos.
    channel_days = df.groupBy(*keys, 'source_day', 'channel_id', 'station_id', 'sensor_id').count()
    inventory = channel_days.groupBy(*keys, 'source_day').agg(
        F.countDistinct('channel_id').alias('channels'), F.countDistinct('station_id').alias('stations'),
        F.countDistinct(F.when(F.trim('sensor_id') != '', F.col('sensor_id'))).alias('linked_sensors'),
        F.sum('count').alias('count'))

    return {
        'iot_windows_utc': windows,
        'iot_channel_activity': channels,
        'iot_daily_inventory': inventory,
        'SP01_sensors': sensors,
    }


# SP10: reporte consolidado de indicadores.
def consolidated(spark, frames):
    rows = []

    def indicator(name, category, source, city, unit, grain, origin, product, limit, frame=None):
        if frame is None:
            frame = spark.range(1).select(F.lit(None).alias('value'), F.lit(None).alias('period_start'),
                                          F.lit(None).alias('period_end'))
        frame = frame.withColumn('value', F.col('value').cast('double'))
        rows.append(frame.select(F.lit(name).alias('indicator'), F.lit(category).alias('category'),
            F.when(finite('value'), F.col('value')).alias('value'), F.lit(unit).alias('unit'), F.lit(source).alias('source_id'),
            F.lit(city).alias('city'), F.col('period_start').cast('string'), F.col('period_end').cast('string'),
            F.lit(grain).alias('granularity'), F.lit(origin).alias('data_origin'), F.lit(product).alias('product'),
            F.when(finite('value'), 'available').otherwise('not_available').alias('status'),
            F.lit(limit).alias('limitation')))

    def get(name, formula, period, condition=None):
        if name not in frames:
            return None
        frame = frames[name]
        if condition is not None:
            frame = frame.filter(condition)
        return frame.agg(formula.alias('value'), F.min(period).alias('period_start'), F.max(period).alias('period_end'))

    # Movilidad.
    profile = 'mobility_hourly'
    for name, unit, formula, limit in [
        ('estimated_vehicle_passages', 'passages', F.sum('estimated_passages'), 'Sampled detector passages, not unique vehicles'),
        ('mean_speed_m30', 'km/h', F.try_divide(F.sum(F.col('mean_speed_kmh') * F.col('speed_count')), F.sum('speed_count')), 'Valid M30 readings only'),
        ('mean_congestion_urb', 'index_0_100', F.try_divide(F.sum(F.col('mean_urb_load_index') * F.col('load_count')), F.sum('load_count')), 'Municipal load index, URB only')]:
        indicator(name, 'mobility', 'MAD-TRAFFIC', 'Madrid', unit, 'generation', 'derived', profile, limit,
                  get(profile, formula, 'source_day', F.col('all_zones') == 1))

    # Medioambiente y alertas.
    for name, kind, unit, source in [('mean_temperature', 'MAD-METEO:83', 'degC', 'MAD-METEO'),
                                      ('mean_humidity', 'MAD-METEO:86', 'percent', 'MAD-METEO'),
                                      ('mean_pm25', 'MAD-AIR:9', 'ug/m3', 'MAD-AIR')]:
        indicator(name, 'environment', source, 'Madrid', unit, 'generation', 'derived_from_observed', 'environment_daily',
                  'Weighted by readings; no district attribution', get('environment_daily',
                  F.sum('total_value') / F.sum('count'), 'source_day', F.col('measurement_type') == kind))
    alerts = frames['environment_alerts'].agg(F.count('*').alias('alerts'))
    # Usa días evaluables, no la mera existencia de PM2.5, para distinguir cero de ausencia de cobertura.
    coverage = get('environment_pm25_days', F.count('*'), 'source_day', F.col('valid_hours') >= PM25_MIN_HOURS)
    indicator('environment_lab_alerts', 'environment', 'MAD-AIR', 'Madrid', 'events', 'generation', 'derived',
              'environment_alerts', 'Lab exceedances only; periods are evaluable station-days',
              coverage.crossJoin(alerts).select(F.when(F.col('value') > 0, F.col('alerts')).alias('value'), 'period_start', 'period_end'))

    # Actividad: lecturas, canales, eventos y sensores físicos.
    for name, unit, formula in [('observed_readings', 'readings', F.sum('count')),
                                ('observed_channels', 'channels', F.countDistinct('channel_id'))]:
        observed = frames['iot_channel_activity'].filter(F.col('data_origin') == 'observed')
        indicator(name, 'iot', 'main_observations', 'Madrid', unit, 'generation', 'derived_from_observed',
                  'iot_channel_activity', 'Channels are not physical devices', observed.agg(
                      F.when(F.count('*') > 0, formula).alias('value'), F.min('first_observed_at').alias('period_start'),
                      F.max('last_observed_at').alias('period_end')))
    indicator('traffic_demo_events', 'iot', 'MAD-TRAFFIC', 'Madrid', 'events', 'generation', 'derived', 'SP03_daily',
              'Rule matches, not issued alerts or accidents', get('SP03_daily', F.sum('demo_events'), 'source_day', F.col('source_id') == 'MAD-TRAFFIC'))
    physical = frames['SP01_sensors'].filter(F.col('data_origin') == 'observed').agg(
        F.count('*').alias('linked'), F.min('first_observed_at').alias('period_start'), F.max('last_observed_at').alias('period_end'))
    indicator('physical_sensor_count', 'iot', 'main_observations', 'Madrid', 'sensors', 'generation', 'derived_from_observed',
              'SP01_sensors', 'Only explicit observed identities; no inferred devices',
              physical.select(F.when(F.col('linked') > 0, F.col('linked')).alias('value'), 'period_start', 'period_end'))

    # Energía y fuentes complementarias.
    for name, city, source, grain, product, period, formula, limit in [
        ('selected_energy_total', 'Madrid', 'MAD-ENERGY', 'generation', 'energy_madrid_monthly', 'period_month', F.sum('total_kwh'), 'Selected buildings, changing monthly coverage'),
        ('monthly_energy_peak', 'Madrid', 'MAD-ENERGY', 'month', 'energy_madrid_monthly', 'period_month', F.max('total_kwh'), 'Peak monthly total among selected buildings; period bounds refer to search'),
        ('hourly_energy_peak', 'London', 'LON-ENERGY', 'hour', 'energy_london_hourly', 'hour_start_label', F.max('total_kwh'), 'Observed household cohort may vary; period bounds refer to search')]:
        indicator(name, 'energy', source, city, 'kWh', grain, 'derived_from_observed', product, limit, get(product, formula, period))
    for name, category, source, city, unit, product, limit in [
        ('mean_co2', 'environment', 'NOAA-MLO', 'Mauna Loa', 'ppm', 'environment_co2_monthly',
         'Mean of published valid months, equal month weights; baseline observatory, not urban Madrid'),
        ('mean_travel_time', 'mobility', 'CHI-TAXI', 'Chicago', 'min', 'mobility_travel_daily',
         'Reported taxis within Chicago, selected two-hour window; not all mobility')]:
        indicator(name, category, source, city, unit, 'generation', 'derived_from_observed', product, limit,
                  get(product, F.try_divide(F.sum('total_value'), F.sum('count')), 'period'))
    for name, category, source, unit, limit in [
        ('madrid_hourly_energy', 'energy', 'MAD-ENERGY', 'kWh', 'Madrid input is monthly'),
        ('observed_accidents', 'mobility', 'MAD-CRASH', 'incidents', 'Available separately through MongoDB MG08, not Spark')]:
        indicator(name, category, source, 'Madrid', unit, 'not_applicable', 'not_available', None, limit)

    result = rows[0]

    for row in rows[1:]:
        result = result.unionByName(row)

    return result
