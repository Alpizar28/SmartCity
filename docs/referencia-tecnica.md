# Referencia técnica y ejemplos

## Problema y alcance

El proyecto organiza observaciones urbanas con formatos y coberturas distintas para consultar series de aire, clima y tráfico, localizar concentraciones de eventos derivados y distinguir inventario de actividad. El objetivo es demostrar cómo se complementan los cuatro motores. Los casos de energía, CO₂ y recorridos conservan sus propios períodos y geografías. Las [fuentes, licencias y límites del paquete](paquete-de-datos.md) y de los [escenarios complementarios](fuentes-complementarias.md) identifican las versiones de entrada.

## Flujo de datos

`sprint2.preparacion.prepare` valida las fuentes y produce observaciones JSONL y un manifiesto.
HDFS almacena el lote; Hadoop Streaming publica conteos y Spark genera productos
Parquet, incluido el ranking de distritos. PostgreSQL carga agregados de Spark
y conserva el esquema 3FN del Sprint 1 en una base separada. MongoDB carga las
observaciones y los incidentes en colecciones distintas. El panel consulta cada
motor por su ruta correspondiente.

```mermaid
flowchart LR
    ZIP[ZIP privado y lote v2 sellado] --> ETL[Preparación y cuarentena]
    ETL --> FS[HDFS: JSONL histórico y manifiesto]
    FS --> MR[MapReduce local: conteos y analítica]
    FS --> SP[Spark: transformaciones y Parquet]
    ZIP --> PG3[PostgreSQL: esquema 3FN v2]
    ZIP --> MO[MongoDB: incidentes desidentificados]
    ETL --> MO
    SP --> PGA[PostgreSQL: agregados para consultas]
    SP --> UI[Streamlit]
    MR --> UI
    MO --> UI
    PG3 --> UI
    PGA --> UI
```

El JSONL registra identificador estable de medición, canal, fecha UTC, día civil, unidad y referencia al archivo/registro original. La preparación controla unicidad por identificador e identidad natural. Registra las horas de aire y meteorología rechazadas por bandera, unidad, valor o reloj; el tráfico conserva la cuarentena v2 y no se vuelve a sumar el aire de enero ya incluido en el histórico. HDFS ofrece almacenamiento replicado, MongoDB consulta el detalle documental y Spark concentra las transformaciones de lote. PostgreSQL solo duplica la proyección necesaria para las consultas rápidas y conserva el esquema histórico v2 como base separada.

## Modelo conceptual

```mermaid
erDiagram
    ZONA o|--o{ UBICACION : contiene
    UBICACION o|--o{ ESTACION : localiza
    ESTACION ||--o{ CANAL : identifica
    ESTACION ||--o{ SENSOR : aloja
    CATEGORIA ||--o{ TIPO_SENSOR : clasifica
    TIPO_SENSOR o|--o{ SENSOR : describe
    ORGANISMO o|--o{ SENSOR : administra
    SENSOR o|--o{ CANAL : vincula
    CANAL ||--o{ OBSERVACION : registra
    MAGNITUD ||--o{ CANAL : mide
    USUARIO {
        string id
        string correo
    }
```

El usuario es un registro administrativo independiente. La estación identifica un punto municipal, el canal una serie y el sensor un dispositivo; la unión canal–sensor solo existe con evidencia o dentro de una demostración aislada. `observation_contract` recompone procedencia, fuente y unidad desde sus catálogos. Los atributos que dependen de tipo, estación o fuente se guardan en esas relaciones; la identidad propia de cada observación incluye una restricción única sobre canal e instante. Ver [dependencias funcionales](dependencias-funcionales-3nf.json) y [DDL](../sprint1/sql/esquema-3nf.sql) para las claves candidatas y restricciones exactas.

| Entidad | Atributos representativos, tipos y restricciones | Origen |
| --- | --- | --- |
| `sensors` | ID y nombre `text`, tipo y organismo FK, instalación `date` anulable, estado `active`/`inactive` o desconocido | Inventario académico sintético |
| `locations`, `zones` | IDs `text`, distrito por FK, latitud/longitud `double precision` en pareja y rango, CRS `text` | Inventario municipal, con vigencia histórica no acreditada por defecto |
| `sensor_categories`, `sensor_types` | ID/nombre `text`, categoría por FK en el tipo | Clasificación demostrativa; no equivale a unidades ni magnitudes |
| `users`, `organizations` | ID/nombre `text`, correo `text` único, responsable `text`, marca de procedencia | Semilla académica |
| `channels`, `observations` | FK a estación y magnitud, clave de procedencia `jsonb`, instante `timestamptz`, valor finito `double precision`, identidad única por canal e instante | Air/Traffic Madrid, v2; sensor no inferido |

## Modelo documental

```text
smartcity_final
  observations  {_id, channel_id, sensor_id?, observed_at, value, unit,
                 zone_id?, demo_event, raw_reference: {path, sha256, row, ...}}
       │ _id compartido para lecturas que disparan la regla
       └── demo_alerts {_id, zone_id, source_day, emitted_at, official_alert: false}
  incidents     {_id, reported_date, category, zone_id?}
  runs          {_id: sha256_observations, count}
smartcity_final_academic
  sensor_types ← sensors ← readings
  dynamic_information    {campos variables de la demostración}
```

Los eventos críticos se consultan como lecturas con `demo_event`; los accidentes son independientes. El validador de `observations` comprueba campos requeridos, tipo numérico y versión de contrato; el índice compuesto impide duplicados por canal e instante. Los documentos son semiestructurados y la procedencia anidada puede variar con la fuente. Las alertas son una reproducción local y la replicación no implica sharding.

## Procesamiento, resultados y decisiones

Hadoop Streaming agrupa observaciones por canal y mes, calcula temperatura histórica en °C y agrega eventos por distrito conocido. Se puede demostrar la API de sensores con datos académicos; el lote real no identifica dispositivos físicos. Spark calcula productos diarios y horarios, correlación de NO₂ y ozono de la misma estación e instante, anomalías por z-score y comparación 2025–2026 pareada por canal y franja. Los lotes se sellan con hashes; los verificadores comprueban subconjuntos equivalentes entre motores, sin equiparar cantidades de filas de resumen con entradas originales.

Los [experimentos](comparacion-de-motores.md) explican la selección de motores y sus costes. Un índice relacional sirve a consultas selectivas; los documentos sirven a lecturas heterogéneas; HDFS aporta bloques y réplicas; Spark evita llevar todo el lote a una consulta interactiva. Ninguna réplica en la misma máquina protege de una caída del host. La correlación no prueba causalidad y los eventos de umbral no son avisos oficiales.

## Entradas del laboratorio

- El [Compose compartido](../laboratorio/compose.yaml) se opera con `python -m laboratorio.manage`. Es el único entorno Compose de la versión actual.
- [`sprint2/preparacion/prepare.py`](../sprint2/preparacion/prepare.py) usa el [contrato de preparación](../research/datasets/scripts/phase5_contract.py) y el [diccionario de unidades](../research/datasets/results/phase3/madrid_dictionary_provenance.json). Los manifiestos históricos conservan sus rutas y hashes originales.
- [`sprint1/almacenamiento/postgres_normalized.py`](../sprint1/almacenamiento/postgres_normalized.py) verifica el lote sellado antes de cargar el modelo 3FN y ejecuta las consultas PG01–PG10.

## Consultas y evidencia

- **PostgreSQL:** [esquema 3FN](../sprint1/sql/esquema-3nf.sql), [dependencias funcionales](dependencias-funcionales-3nf.json), [PG01–PG10](../sprint1/sql/consultas-3nf.sql) y [pruebas de integridad](../tests/integration/postgres_3nf.sql).
- **MongoDB:** [MG01–MG10 del laboratorio](../sprint1/consultas/mongo_queries.py), [CRUD aislado](ejemplos/crud-mongodb-aislado.js) y [ejemplos sobre documentos sintéticos](ejemplos/consultas-mongodb-datos-sinteticos.js). Para el CRUD, desde `mongosh` conectado a `smartcity_final`, ejecutá `globalThis.GUARDAR = true; load('docs/ejemplos/crud-mongodb-aislado.js')`. Los documentos académicos sintéticos no forman parte de las mediciones de Madrid.
- **Hadoop y Spark:** [consultas para copiar y pegar](consultas-spark-hadoop.md) y [guía del laboratorio](reproducir-laboratorio.md) para generar y cotejar evidencia.

Las versiones anteriores del entorno y de los validadores se pueden consultar en el historial de Git (`fea8a9a`). El [preparador v2](../sprint1/basico/preparar_v2.py) conserva su ruta y su SHA-256 originales porque el manifiesto sellado los exige. El material histórico de la defensa local está en `sprint1/defensa/`.

### Resultados de referencia

| Componente | Resultado medido el 1 de diciembre de 2026 (Costa Rica) |
| --- | --- |
| Preparación | 3.128.152 observaciones reales únicas: 1.795.027 de aire, 676.195 de meteorología y 656.930 de tráfico de enero de 2025. JSONL de 4.140.344.386 bytes, SHA-256 `f55b9388e277855e345300001d06c0dcbb085e021d7fb9a3d4554c1dee9c6c04`. Se excluyeron 91.959 duplicados del lote de aire v2 ya representados en el histórico. |
| PostgreSQL | PG01–PG10 e integridad en 3FN con 748.889 lecturas reales; en la base analítica, 205.828 filas horarias y 8.586 diarias representan la generación Spark. |
| MongoDB | 3.128.152 documentos en dos miembros de datos y un árbitro; 14.388 incidentes desidentificados. MG10: 29 canales, 10.841 excedencias, máximo 20.969 veh/h; las 32 lecturas iguales a 2.000 no se incluyen. |
| Hadoop | `fsck` verificó los 62 bloques del JSONL completo, con dos réplicas en el mismo host. Hadoop Streaming leyó de HDFS y ejecutó MapReduce en modo local: 17,07 °C sobre 353.694 lecturas y 10.841 eventos en 14 distritos. |
| Spark | Leyó las 3.128.152 observaciones de HDFS con dos workers en un host y publicó 25 productos Parquet del lote central. La correlación NO₂–ozono fue −0,650215 sobre 186.110 pares; la comparación interanual usó 700.295 pares únicos. |
| Validación | `laboratorio.verificacion.compare` cotejó los 14 grupos y el conteo total en los cuatro motores. `laboratorio.verificacion.verify` verificó los resultados filtrados de NO₂ y tráfico; `sprint2.verificacion.verify_spark` comprobó los 25 productos Parquet, la temperatura y la identidad del TSV de Hadoop con su salida en HDFS. La corrida con energía y suplementos se documenta por separado en [fuentes complementarias](fuentes-complementarias.md). |

El lote central completo se verificó con los cuatro motores en el mismo Compose, con Spark y Hadoop leyendo de HDFS. Para repetirlo desde otro equipo, se necesita acceso al [paquete de evaluación](paquete-de-datos.md). Los dispositivos físicos no se deducen de canales. Los indicadores de CO₂ de Mauna Loa, recorridos de Chicago y energía horaria de Londres conservan sus ámbitos; no estiman los respectivos indicadores de Madrid. Las alertas ambientales son excedencias académicas de PM2.5. El [desglose de requisitos, consultas, fórmulas y evidencias](https://github.com/Alpizar28/SmartCity/blob/3fb2d9bbcb6f3255f2cf4a7db6ae44298edd4819/docs/auditoria-de-entrega.md) se conserva en el historial.

### Demostración en vivo

1. Con el lote cargado según la [guía](reproducir-laboratorio.md), ejecutar `python -m laboratorio.manage ready` y abrir el dashboard. Distinguir dispositivos, canales y estaciones.
2. Mostrar PG08 (CTE y ventana), PG09 (vista), PG10 (función) y MG10 con umbral estricto. Usar MG08 para distinguir incidentes de alertas de laboratorio.
3. Ejecutar `python -m laboratorio.manage demo-hdfs --report data/reportes-local/demo-defensa.json` con un nombre nuevo. Mostrar `dfsadmin -report`, `fsck` y la temperatura publicada por Hadoop. Explicar por qué dos réplicas en el mismo host no equivalen a dos máquinas.
4. Mostrar el resumen y las tareas por executor de Spark, SP03–SP10, los filtros y el mapa con cartografía preparada. Cerrar con la [comparación de motores](comparacion-de-motores.md) y explicar qué cambiaría al aumentar el volumen: bloques y réplicas, particiones, espacio de shuffle y concurrencia de consultas.
