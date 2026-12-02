# Consultas de Spark y Hadoop

Ejecutá los comandos desde la raíz de SmartCity. Si todavía no tenés el lote preparado, seguí la [guía del laboratorio](reproducir-laboratorio.md).

## Spark — SP01 a SP12

Con PySpark y Java disponibles, abrí `python -i` desde la raíz del repositorio. Si usás Docker, podés abrir la misma sesión con la imagen del laboratorio:

```bash
docker run --rm -it --user 0:0 -v "$PWD:/workspace:ro" -w /workspace \
    apache/spark:3.5.6 /opt/spark/bin/pyspark --master 'local[2]'
```

Pegá este bloque una vez y después copiá cada consulta por separado en la misma sesión. Los bloques reutilizan las implementaciones de [`consultas_spark.py`](../sprint2/consultas/consultas_spark.py) y [`spark_indicators.py`](../sprint2/consultas/spark_indicators.py).

```python
from pyspark.sql import SparkSession, functions as F
from sprint2.consultas import spark_indicators as indicators
from sprint2.consultas.consultas_spark import consulta_movilidad, products, schema, zone_ranking

spark = (
    SparkSession.builder.master("local[2]")
    .appName("SmartCity consultas")
    .config("spark.sql.session.timeZone", "UTC")
    .getOrCreate()
)
df = spark.read.schema(schema()).option("mode", "FAILFAST").json(
    "data/final/observations.jsonl"
)
views = products(df)
```

### SP01 — Sensores que generan más lecturas

El ranking de sensores usa identificadores explícitos. Si el lote no identifica dispositivos físicos, consultá el ranking por canal en el segundo bloque.

```python
sensors = indicators.iot_activity(df)["SP01_sensors"]
sensors.filter(F.col("data_origin") == "observed").orderBy(
    "activity_rank", "sensor_id"
).show(20, truncate=False)
```

```python
views["SP01_channels"].orderBy(F.desc("count"), "channel_id").show(20, truncate=False)
```

### SP02 — Distribución geográfica de eventos

Cuenta eventos de demostración con distrito conocido. Este bloque puede pegarse también en Spark SQL si `smartcity_observations` ya está registrada como vista.

```sql
SELECT zone_id, COUNT(*) AS count
FROM smartcity_observations
WHERE demo_event = true AND zone_id IS NOT NULL
GROUP BY zone_id
ORDER BY count DESC, zone_id;
```

En la sesión de Python, ejecutá la misma consulta con:

```python
views["SP02_events"].orderBy(F.desc("count"), "zone_id").show(20, truncate=False)
```

### SP03 — Evolución diaria de indicadores urbanos

Ejemplo con NO₂. El resumen incluye cantidad, suma, promedio, mínimo y máximo por día, distrito, fuente, magnitud y unidad.

```python
views["SP03_daily"].filter(F.col("measurement_type") == "MAD-AIR:8").select(
    "source_day", "zone_id", "unit", "count", "total_value", "mean", "min", "max"
).orderBy(F.desc("source_day"), "zone_id").show(20, truncate=False)
```

### SP04 — Correlación entre NO₂ y ozono

Calcula Pearson tras emparejar las lecturas por estación e instante UTC. También muestra cuántos pares se usaron.

```python
views["SP04_correlation"].show(truncate=False)
```

### SP05 — Ranking de distritos por actividad

Ordena los distritos conocidos por cantidad de mediciones. Los empates comparten posición.

```python
zone_ranking(views["SP05_zones"]).show(25, truncate=False)
```

### SP06 — Tendencia de los últimos siete días

El promedio móvil se pondera por cantidad de lecturas. Ejemplo con NO₂.

```python
views["SP06_trends"].filter(F.col("measurement_type") == "MAD-AIR:8").select(
    "source_day", "zone_id", "unit", "count", "mean", "rolling_7d"
).orderBy(F.desc("source_day"), "zone_id").show(20, truncate=False)
```

### SP07 — Detección de anomalías

Usa `|z| > 3`, con media y desviación estándar muestral por canal, fuente, magnitud y unidad. Devuelve el conteo y el mayor `|z|` por fuente, magnitud, unidad y año.

```python
views["SP07_anomalies"].orderBy(F.desc("anomaly_count")).show(20, truncate=False)
```

### SP08 — Agrupamiento por categorías

Agrupa por fuente, magnitud y unidad.

```python
views["SP08_categories"].orderBy("source_id", "measurement_type", "unit").show(
    50, truncate=False
)
```

### SP09 — Comparación histórica 2025–2026

Compara enero a agosto con pares únicos del mismo canal, magnitud, unidad, mes, día y franja horaria. `delta` es la media de 2026 menos la de 2025.

```python
views["SP09_comparison"].orderBy("measurement_type", "unit", "source_month").show(
    30, truncate=False
)
```

### SP10 — Reporte consolidado

Muestra indicador, valor, unidad, origen y disponibilidad. Este bloque calcula el reporte con el lote principal; los indicadores que necesitan archivos complementarios quedan sin valor.

```python
environment = indicators.environment(df)
pm25_days = indicators.pm25_days(environment)
report_inputs = {
    "SP03_daily": views["SP03_daily"],
    "mobility_hourly": consulta_movilidad(spark, df),
    "environment_daily": indicators.environmental_daily(environment),
    "environment_pm25_days": pm25_days,
    "environment_alerts": indicators.environmental_alerts(pm25_days),
    **indicators.iot_activity(df),
}
indicators.consolidated(spark, report_inputs).select(
    "indicator", "value", "unit", "data_origin", "status"
).orderBy("indicator").show(30, truncate=False)
```

### SP11 — Velocidad media en M-30

El producto guarda suma y cantidad de velocidades válidas por día y distrito. El bloque calcula la media en km/h.

```python
views["SP11_speed"].withColumn(
    "mean_speed_kmh", F.col("sum_speed_kmh") / F.col("count")
).orderBy(F.desc("source_day"), "zone_id").show(20, truncate=False)
```

### SP12 — Congestión urbana

Calcula el promedio del índice de carga municipal (`0–100`) para el tipo `URB`, por día y distrito.

```python
views["SP12_congestion"].withColumn(
    "mean_load_index", F.col("sum_load") / F.col("count")
).orderBy(F.desc("source_day"), "zone_id").show(20, truncate=False)
```

## Hadoop — cinco consultas MapReduce

Con el laboratorio levantado y el lote cargado en HDFS, pegá este bloque una vez. Ejecuta el trabajo analítico de [`consultas_hadoop.py`](../sprint2/consultas/consultas_hadoop.py) y descarga la salida TSV: `clave`, `conteo`, `suma` y `promedio`. Las dos últimas columnas quedan vacías cuando la consulta solo cuenta. Los bloques de abajo filtran esa salida con `awk`.

```bash
mkdir -p data/reportes-local
BATCH="data/reportes-local/consultas-hadoop-$(date +%Y%m%dT%H%M%S)"
python -m laboratorio.manage batch-analytics --report "$BATCH.json" &&
python - "$BATCH.json" > "$BATCH.tsv" <<'PY'
import json
import sys
from laboratorio.manage import hdfs

with open(sys.argv[1]) as report:
    print(hdfs("dfs", "-cat", json.load(report)["result_pattern"]), end="")
PY
```

### 1. ¿Cuántas mediciones existen por sensor?

El primer comando muestra sensores observados con identificador explícito. Si no hay, el segundo muestra los conteos por canal observado.

```bash
awk '/^count[|]sensor[|]observed[|]/' "$BATCH.tsv"
awk '/^count[|]channel[|]observed[|]/' "$BATCH.tsv"
```

### 2. ¿Qué sensor produjo más datos?

Selecciona la posición `1`, incluidos los empates. El segundo comando consulta la alternativa por canal.

```bash
awk '/^rank[|]sensor[|]observed[|]1[|]/' "$BATCH.tsv"
awk '/^rank[|]channel[|]observed[|]1[|]/' "$BATCH.tsv"
```

### 3. ¿Cuál es la temperatura promedio histórica?

Selecciona el resumen de todo el lote de temperatura observada (`MAD-METEO:83`), en °C. El promedio está en la cuarta columna.

```bash
awk '/^temperature[|]all[|]MAD-METEO:83[|]degC\t/' "$BATCH.tsv"
```

### 4. ¿Cuántos eventos hubo por distrito?

Suma por distrito los eventos de demostración de todos los meses. El trabajo cuenta excedencias de tráfico de más de `2000 veh/h` que cumplen la regla demo. Este bloque excluye los eventos sin distrito conocido.

```bash
awk -F '\t' '
    $1 ~ /^event_demo[|]MAD-TRAFFIC[|][^|]+[|]known[|]/ {
        split($1, key, /[|]/)
        counts[key[5]] += $2
    }
    END {
        for (zone in counts) print zone "\t" counts[zone]
    }
' "$BATCH.tsv" | sort -k2,2nr -k1,1
```

### 5. ¿Cómo se comportaron los sensores durante un período?

Ejemplo para enero de 2026: muestra conteo, suma y promedio por sensor, fuente, magnitud y unidad. Cambiá `month` para seleccionar otro mes y `scope` a `channel` para consultar por canal.

```bash
awk -F '\t' -v month='2026-01' -v scope='sensor' '
    {
        split($1, key, /[|]/)
        if (key[1] == "monthly" && key[2] == scope &&
            key[3] == "observed" && key[5] == month) print
    }
' "$BATCH.tsv"
```
