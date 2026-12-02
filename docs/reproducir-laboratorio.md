# Reproducir el laboratorio

## Requisitos

Necesitás Docker con Compose v2 (`up --wait`), Python 3.11 o posterior, `unzip` y
acceso al [paquete de datos](paquete-de-datos.md). Ejecutá desde la
raíz. La ruta distribuida usa Java y Spark 3.5.6 de la imagen; no requiere Java
instalado en el host. Reservá al menos 35 GiB libres como margen operativo para
la primera corrida (más las imágenes si faltan). Conviene tener 16 GiB de RAM y
ejecutar los trabajos Hadoop de forma secuencial.

## Descargar el ZIP y preparar el entorno

Para reproducir el laboratorio desde cero, usá una copia nueva del repositorio y un proyecto Compose sin volúmenes previos:

```bash
git clone https://github.com/Alpizar28/SmartCity.git
cd SmartCity
mkdir -p data/releases data/reportes-local
```

Descargá el [ZIP de evaluación](https://drive.google.com/file/d/1psHuNG7kU5ggsYXDYQ2e4VTXobb_O3IO/view?usp=sharing) en `data/releases/` y seguí el [paso de verificación del SHA-256](paquete-de-datos.md#verificación-del-zip) para crear el archivo `.zip.sha256`. Si ya hay otro laboratorio corriendo, elegí un [nombre de proyecto y puertos distintos](#reusar-y-detener-el-laboratorio).

## Preparar y procesar el lote

```bash
python3 -m venv .venv-final
source .venv-final/bin/activate
python -m pip install -r laboratorio/requirements.txt

export COMPOSE_PROJECT_NAME=smartcity-entrega-lab
mkdir -p data/releases data/reportes-local
ZIP="${ZIP:-data/releases/SmartCity_DATASET_EVALUACION_PRIVADO.zip}"
V2=research/datasets/private_results/expanded-v2-2025-01
# Colocá el paquete autorizado y su archivo .zip.sha256 en el mismo directorio.
(cd "$(dirname "$ZIP")" && sha256sum -c "$(basename "$ZIP").sha256")
unzip -tq "$ZIP"
unzip -n "$ZIP" "$V2/*"

# Espera HDFS, los dos DataNodes, los dos workers Spark, PostgreSQL y el primario de MongoDB.
python -m laboratorio.manage up
python -m laboratorio.manage status
python -m sprint2.preparacion.prepare --archive "$ZIP" --v2 "$V2" --include-meteo --output data/final
python -m laboratorio.manage upload --report data/reportes-local/upload.json
python -m laboratorio.manage upload-csv --report data/reportes-local/hdfs-csv.json
python -m laboratorio.manage demo-hdfs --report data/reportes-local/hdfs-demo.json
python -m laboratorio.manage batch --report data/reportes-local/batch.json
python -m laboratorio.manage batch-activity --report data/reportes-local/batch-activity.json
python -m laboratorio.manage batch-analytics --report data/reportes-local/batch-analytics.json
python -m laboratorio.manage spark-check-inputs --report data/reportes-local/input-hdfs-sha.json
python -m laboratorio.manage spark --spark-event-log --report data/reportes-local/spark.json
python -m sprint1.almacenamiento.postgres
python -m sprint1.almacenamiento.postgres_normalized
python -m sprint1.almacenamiento.mongo load --report data/reportes-local/mongo.json
python -m sprint1.almacenamiento.mongo load-incidents --report data/reportes-local/incidents.json
python -m sprint1.consultas.mongo_queries
python -m laboratorio.verificacion.verify --report data/reportes-local/verify.json
python -m laboratorio.verificacion.compare
python - <<'PY' > data/reportes-local/batch-analytics.tsv
import json
from laboratorio.manage import hdfs

with open('data/reportes-local/batch-analytics.json') as report:
    print(hdfs('dfs', '-cat', json.load(report)['result_pattern']), end='')
PY
python -m sprint2.verificacion.verify_spark --generation data/final --spark-output data/spark-cluster \
  --hadoop-report data/reportes-local/batch-analytics.json \
  --hadoop-tsv data/reportes-local/batch-analytics.tsv --verify-hadoop-hdfs
python -m streamlit run laboratorio/dashboard.py --server.address 127.0.0.1
```

## Comprobar la reproducción

- `laboratorio.verificacion.compare` debe indicar `PASS`: **3.128.152 observaciones** y **14 grupos** por fuente, tipo y unidad cotejados en los cuatro motores.
- `sprint2.verificacion.verify_spark` debe informar **25 productos Parquet** para el lote central, temperatura cotejada con Hadoop y `hdfs_bytes_verified` para su TSV.
- Abrí [el dashboard local](http://127.0.0.1:8501) y elegí **Consultar por → Tecnología**. Revisá `PG01–PG10`, `MG01–MG10`, las cinco consultas de Hadoop y las vistas `SP01–SP10`. **Consultar por → KPI → Movilidad** muestra velocidad promedio (`SP11`) y congestión promedio (`SP12`).
- El lote observado identifica canales, no dispositivos físicos. En las consultas de sensores, el dashboard muestra datos sintéticos donde corresponde o el resultado por canal.

## Reusar y detener el laboratorio

Conservá el mismo `COMPOSE_PROJECT_NAME`, puertos y secretos para usar un laboratorio
ya creado. Los valores por defecto, todos publicados en `127.0.0.1`, son:
`SMARTCITY_POSTGRES_PORT=55446`, `SMARTCITY_MONGO1_PORT=57027`,
`SMARTCITY_MONGO2_PORT=57028`, `SMARTCITY_HDFS_UI_PORT=19870` y
`SMARTCITY_SPARK_UI_PORT=18080`. Si alguno está ocupado, exportá otros
valores **antes** de arrancar y usá el mismo entorno para los clientes Python y el panel.
No reutilicés el nombre o el puerto de otra instalación.

Ejemplo sin secretos para reutilizar un conjunto alterno de puertos (la
contraseña y la llave local se generan al ejecutar `up`):

```bash
export COMPOSE_PROJECT_NAME=smartcity-entrega-lab
export SMARTCITY_POSTGRES_PORT=55456 SMARTCITY_MONGO1_PORT=57127 SMARTCITY_MONGO2_PORT=57128
export SMARTCITY_HDFS_UI_PORT=19880 SMARTCITY_SPARK_UI_PORT=18090
```

`up` puede repetirse sobre el mismo proyecto; `ready` verifica un laboratorio ya
arrancado y completa la inicialización de MongoDB si falta. Para equipos lentos,
`up --wait-timeout 300` amplía el tiempo de espera por fase. Si falla, revisá
`status`, los logs del proyecto y `ready`; no borres volúmenes ni cambies sus
secretos. Las contraseñas/llave generadas quedan en `.cache/`; si usás
`SMARTCITY_FINAL_PASSWORD` o `SMARTCITY_REPL_KEY`, conservá los mismos valores
en el mismo proyecto. Spark usa UID/GID del usuario local por defecto; si los
sobrescribís con `SMARTCITY_UID` y `SMARTCITY_GID`, deben poder leer/escribir los
directorios montados de `data/`.

Los comandos de cálculo no sobrescriben generaciones, informes ni un histórico
HDFS preexistente. Para ejecutar otro lote completo, usá **otra copia de trabajo
y otro proyecto Compose**, con puertos libres. Para detener solo el laboratorio
de esta sesión, `python -m laboratorio.manage stop` conserva sus contenedores y volúmenes.
Si se interrumpe `sprint1.almacenamiento.mongo load` después de registrar el lote, repetí el comando
con el mismo `observations.jsonl` y una ruta de informe nueva. MongoDB coteja
el identificador y el hash de cada documento y agrega solo las lecturas pendientes.
Un lote distinto o registros parciales sin manifiesto requieren un entorno nuevo.
Hadoop Streaming usa MapReduce **local** y lee HDFS replicado; Spark sí utiliza
los dos workers del laboratorio. Ambos nodos de HDFS y los dos workers comparten host.
Los verificadores requieren informes de Hadoop nuevos con el hash del JSONL y del
mapper/reducer de la misma corrida. Los informes históricos sin esos campos no
permiten acreditar que se verificó la misma generación.

Los escenarios de energía, geografía, CO₂ y recorridos se preparan por separado.
Ver [fuentes y ejecución](fuentes-complementarias.md).

## Esquema y demostraciones del Sprint 1

`python -m sprint1.almacenamiento.postgres_normalized` carga el v2 sellado en `smartcity_normalized`.
Con el laboratorio arriba, `docker compose exec` debe usar el mismo proyecto y
archivo Compose. Para ejecutar el SQL de integridad desde la raíz sin copiarlo al
contenedor y sin conservar las filas de prueba:

```bash
python - <<'PY'
from pathlib import Path
from laboratorio.manage import compose

print(compose('exec', '-T', 'postgres', 'psql', '-U', 'smartcity', '-d',
              'smartcity_normalized', '-v', 'ON_ERROR_STOP=1',
              input_text=Path('tests/integration/postgres_3nf.sql').read_text()).stdout)
PY
```

En el panel, PostgreSQL expone PG01–PG10 y MongoDB expone MG01–MG10. Para CRUD
de MongoDB usá los [ejemplos aislados](referencia-tecnica.md#consultas-y-evidencia)
en una base local del laboratorio. `scripts/validar_v2.py` pertenecía al flujo
histórico; la guía actual usa `laboratorio.verificacion.verify` y `sprint2.verificacion.verify_spark`.
