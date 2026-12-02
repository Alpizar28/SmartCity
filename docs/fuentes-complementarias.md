# Fuentes complementarias: energía, geografía, CO₂ y recorridos

## Procedencia

- **Mauna Loa**: [NOAA GML y licencia CC0 1.0](https://gml.noaa.gov/data/dataset.php?item=mlo-co2-observatory-monthly). G. Pétron et al., *Atmospheric Carbon Dioxide Dry Air Mole Fractions from continuous measurements*, versión 2026-08-11, [DOI 10.15138/yaf1-bk21](https://doi.org/10.15138/yaf1-bk21). Fracción molar de aire seco, µmol/mol = ppm. Se conservan meses MLO con un valor positivo, muestras contribuyentes y las dos primeras marcas QC en `..`. No imputar meses faltantes. No representa Madrid ni una estación urbana; `city` identifica el escenario por compatibilidad del esquema.
- **Chicago**: [Taxi Trips (2024–), City of Chicago](https://data.cityofchicago.org/Transportation/Taxi-Trips-2024-/ajtu-isnz), [términos del portal](https://www.chicago.gov/city/en/narr/foia/data_disclaimer.html). Solo 15/01/2024, etiquetas de inicio entre 12:00 inclusive y 14:00 exclusiva, redondeadas a 15 minutos por la fuente. Se usa `trip_seconds / 60`, no la diferencia de relojes redondeados. Se requieren ambas áreas comunitarias válidas y una duración positiva. Solo se publica el agregado, no identificadores originales de viaje ni de vehículo. No extrapolar a todos los taxis o a toda la movilidad. Si se publica un sitio de acceso/descarga, debe mostrar el aviso exigido:

  > This site provides applications using data that has been modified for use from its original source, www.cityofchicago.org, the official website of the City of Chicago. The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness of any of the data provided at this site. The data provided at this site is subject to change at any time. It is understood that the data provided at this site is being used at one's own risk.

- **Madrid**: Ayuntamiento de Madrid, [ubicación de puntos de medida, enero de 2025](https://datos.madrid.es/dataset/202468-0-intensidad-trafico/resource/202468-182-intensidad-trafico-zip), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Se transforman los atributos oficiales UTM a WGS84: el `.prj` declara EPSG:25830 y las coordenadas UTM caen dentro de la envolvente de su geometría. La capa SHP contiene polígonos de representación, no puntos: no se usa un vértice ni un centroide como coordenada del detector. Vinculación por identificador municipal, tipo M30/URB y mes de la etiqueta local. No acredita vigencia diaria, dispositivo físico ni distrito nuevo. Los puntos sin vínculo conservan su procedencia anterior.

## Ejecución de escenarios opcionales

Ejecutar desde la raíz de una copia nueva con nombre Compose y puertos aislados, como indica la [guía del laboratorio](reproducir-laboratorio.md). Usar el [paquete autorizado](paquete-de-datos.md). Las rutas de salida deben ser nuevas; si `/smartcity/final` ya contiene otra generación, **detenerse**, no sobrescribir ni borrar. Activar el entorno de la guía y añadir `pyproj` y `pyshp` para `--traffic-geo`. Spark se ejecuta en la imagen 3.5.6.

```bash
set -euo pipefail
ZIP=data/releases/SmartCity_DATASET_COMPLETO_PRIVADO.zip
PRIVATE=data/source-stage
DATASETS="$PRIVATE/research/datasets"
V2=research/datasets/private_results/expanded-v2-2025-01
mkdir -p "$PRIVATE"
unzip -n "$ZIP" "$V2/*"
unzip -n "$ZIP" 'DATASET_COMPLETO_manifest.json' \
  'research/datasets/raw/MAD-ENERGY-file.attempt1.bin' \
  'research/datasets/raw/lcl_members/LCL-June2015v2_0.csv' -d "$PRIVATE"
RUN=$(date -u +%Y%m%dT%H%M%SZ)
GEN="data/final-$RUN"
MAD="data/energy-madrid-$RUN"
LON="data/energy-london-$RUN"
SUP="data/supplement-$RUN"
OUT="data/spark-$RUN"
EV="data/reportes-local/fase8-$RUN"
mkdir -p data/reportes-local
mkdir "$EV"
SRC=$(mktemp -d "${TMPDIR:-/tmp}/smartcity-f8-sources.XXXXXX")
df -h . /var/lib/docker "$SRC" | tee "$EV/disk-before.txt"
free -h | tee "$EV/ram-before.txt"
docker system df > "$EV/docker-before.txt"
git rev-parse HEAD > "$EV/git-head.txt"
git status --short --branch > "$EV/git-status.txt"

# Entradas locales. Las URL de las series pueden devolver revisiones; el sello refleja los bytes usados.
curl -fLsS --max-filesize 2097152 "$(python3 -B -c 'from sprint2.preparacion.supplement import NOAA_URL; print(NOAA_URL)')" -o "$SRC/noaa.txt"
curl -fLsS --max-filesize 2097152 "$(python3 -B -c 'from sprint2.preparacion.supplement import CHICAGO_URL; print(CHICAGO_URL)')" -o "$SRC/chicago.csv"
curl -fLsS --max-filesize 2097152 'https://datos.madrid.es/dataset/202468-0-intensidad-trafico/resource/202468-182-intensidad-trafico-zip/download/202468-182-intensidad-trafico-zip.zip' -o "$SRC/madrid-202501.zip"
python3 -B -m sprint2.preparacion.supplement --noaa "$SRC/noaa.txt" --chicago "$SRC/chicago.csv" --output "$SUP" > "$EV/prepare-supplement.json"
python3 -B -m sprint2.preparacion.prepare --archive "$ZIP" --v2 "$V2" --include-meteo --traffic-geo "$SRC/madrid-202501.zip" --output "$GEN" > "$EV/prepare.json"
python3 -B -m sprint2.preparacion.prepare_energy madrid-monthly --dataset-root "$DATASETS" --external-manifest "$PRIVATE/DATASET_COMPLETO_manifest.json" --output "$MAD" > "$EV/prepare-madrid.json"
python3 -B -m sprint2.preparacion.prepare_energy london-half-hour --dataset-root "$DATASETS" --external-manifest "$PRIVATE/DATASET_COMPLETO_manifest.json" --output "$LON" > "$EV/prepare-london.json"
du -sh "$GEN" "$MAD" "$LON" "$SUP" | tee "$EV/input-sizes.txt"
python3 -B -c 'import json,sys; m=json.load(open(sys.argv[1])); assert m["count"]>=1_000_000 and m["synthetic_measurements"]==0' "$GEN/manifest.json"

python3 -B -m laboratorio.manage up
python3 -B -m laboratorio.manage status | tee "$EV/services.txt"
# Antes de upload, esperar a ver dos DataNodes vivos. No usar -f ni eliminar restos de otro lote.
python3 -B -c 'from laboratorio.manage import hdfs; print(hdfs("dfsadmin", "-report"), end="")' | tee "$EV/datanodes.txt"
grep -F 'Live datanodes (2)' "$EV/datanodes.txt"
python3 -B -m laboratorio.manage upload --generation "$GEN" --report "$EV/upload.json"
python3 -B -m laboratorio.manage upload-energy --generation "$MAD" --report "$EV/upload-madrid.json"
python3 -B -m laboratorio.manage upload-energy --generation "$LON" --report "$EV/upload-london.json"
python3 -B -m laboratorio.manage spark-check-inputs --generation "$GEN" --energy-madrid "${MAD##*/}" --energy-london "${LON##*/}" --report "$EV/sha-hdfs.json"

# MapReduce Streaming usa framework local y almacenamiento HDFS distribuido.
python3 -B -m laboratorio.manage batch --report "$EV/batch.json"
python3 -B -m laboratorio.manage batch-analytics --report "$EV/batch-analytics.json"
python3 -B -m laboratorio.manage demo-hdfs --report "$EV/hdfs-six-operations.json"
# demo-hdfs ejecuta mkdir, put, ls, cat, get y rm únicamente sobre su fixture nuevo.
python3 -B -c 'from laboratorio.manage import hdfs; print(hdfs("fsck", "/smartcity/final/observations.jsonl", "-files", "-blocks", "-locations"), end="")' | tee "$EV/hdfs-blocks.txt"
grep -F 'Status: HEALTHY' "$EV/hdfs-blocks.txt"
# Revisar la ubicación de CADA bloque: dos réplicas vivas en DataNodes distintos.

curl -fsS "http://127.0.0.1:${SMARTCITY_SPARK_UI_PORT:-18080}/json/" > "$EV/spark-master-before.json"
python3 -B -c 'import json,sys; assert sum(w["state"]=="ALIVE" for w in json.load(open(sys.argv[1]))["workers"])==2' "$EV/spark-master-before.json"
python3 -B -m laboratorio.manage spark --generation "$GEN" --spark-output "$OUT" --min-records 1000000 --energy-madrid "${MAD##*/}" --energy-london "${LON##*/}" --supplement "$SUP" --spark-event-log --report "$EV/spark-driver.json"
curl -fsS "http://127.0.0.1:${SMARTCITY_SPARK_UI_PORT:-18080}/json/" > "$EV/spark-master-after.json"
python3 -B - "$OUT" <<'PY' | tee "$EV/spark-worker-tasks.txt"
from collections import Counter
import json
from pathlib import Path
import sys
out = Path(sys.argv[1])
s = json.loads((out / 'summary.json').read_text())
assert s['status'] == 'PASS' and s['input_records'] == s['unique_ids'] >= 1_000_000
assert s['spark_version'] == '3.5.6' and s['master'].startswith('spark://')
tasks = Counter()
logs = sorted(out.with_name(s['event_log_directory']).iterdir())
for log in logs:
    if not log.is_file() or log.name.startswith('.'):
        continue
    with log.open() as stream:
        for line in stream:
            e = json.loads(line)
            if e.get('Event') == 'SparkListenerTaskEnd' and e['Task End Reason']['Reason'] == 'Success':
                tasks[e['Task Info']['Host']] += 1
print(s['application_id'], s['input_records'], s['elapsed_seconds'], dict(tasks))
assert len([host for host in tasks if host != 'driver']) == 2, tasks
PY
# Cruzar ambos hosts con workers de spark-master-before.json; dos executors por sí solos no bastan.

python3 -B - "$EV/batch-analytics.json" <<'PY' > "$EV/hadoop-analytics.tsv"
import json
import sys
from laboratorio.manage import hdfs
report = json.load(open(sys.argv[1]))
sys.stdout.write(hdfs('dfs', '-cat', report['result_pattern']))
PY
python3 -B -m sprint2.verificacion.verify_spark --generation "$GEN" --spark-output "$OUT" --hadoop-report "$EV/batch-analytics.json" --hadoop-tsv "$EV/hadoop-analytics.tsv" --verify-hadoop-hdfs --energy-madrid "$MAD" --energy-london "$LON" --supplement "$SUP" | tee "$EV/verify-spark.json"

# Cierre intermotor, únicamente sobre las bases de este laboratorio.
python3 -B -m sprint1.almacenamiento.postgres --spark-output "$OUT" --report "$EV/postgres.json"
python3 -B -m sprint1.almacenamiento.postgres_normalized --v2 "$V2" > "$EV/postgres-normalized.json"
python3 -B -m sprint1.almacenamiento.mongo init --report "$EV/mongo-init.json"
python3 -B -m sprint1.almacenamiento.mongo load --generation "$GEN" --report "$EV/mongo-load.json"
python3 -B -m sprint1.almacenamiento.mongo load-incidents --v2 "$V2" --report "$EV/mongo-incidents.json"
python3 -B - <<'PY' | tee "$EV/db-counts.txt"
from sprint1.almacenamiento.mongo import primary
from sprint1.almacenamiento.postgres import connection
with connection(readonly=True, normalized=True) as pg:
    rows = pg.execute('SELECT count(*) FROM smartcity.observations').fetchone()[0]
with primary() as mongo:
    docs = mongo.smartcity_final.observations.count_documents({})
print('PostgreSQL:', rows, 'MongoDB:', docs)
assert rows >= 100_000 and docs >= 500_000
PY
python3 -B -m laboratorio.verificacion.verify --generation "$GEN" --spark-output "$OUT" --batch-report "$EV/batch.json" --report "$EV/verify-intermotor.json"
du -sh "$GEN" "$OUT" "${OUT}-events" | tee "$EV/result-sizes.txt"
df -h . /var/lib/docker | tee "$EV/disk-after.txt"
docker system df > "$EV/docker-after.txt"
sha256sum "$GEN/manifest.json" "$SUP/manifest.json" "$OUT/summary.json" > "$EV/manifests.sha256"
```

El verificador intermotor concilia las consultas que implementa; la comprobación explícita anterior verifica los mínimos de filas y documentos. Registrar tiempos observados, particiones, spill/shuffle y picos de disco/RAM durante la corrida; revisar el dashboard con distintos filtros y con el mapa. Evidencias de esta carpeta son locales: revisar datos, rutas y posibles secretos antes de compartir.
