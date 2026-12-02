# Referencia técnica y ejemplos

## Flujo de datos

`final.prepare` valida las fuentes y produce observaciones JSONL y un manifiesto.
HDFS almacena el lote; Hadoop Streaming publica conteos y Spark genera productos
Parquet, incluido el ranking de distritos. PostgreSQL carga agregados de Spark
y conserva el esquema 3FN del Sprint 1 en una base separada. MongoDB carga las
observaciones y los incidentes en colecciones distintas. El panel consulta cada
motor por su ruta correspondiente.

## Entradas del laboratorio

- El [Compose de la entrega](../final/compose.yaml) se opera con `python -m final.manage`. Es el único entorno Compose de la versión actual.
- [`final/prepare.py`](../final/prepare.py) usa el [contrato de preparación](../research/datasets/scripts/phase5_contract.py) y el [diccionario de unidades](../research/datasets/results/phase3/madrid_dictionary_provenance.json). Los manifiestos y rutas históricas se conservan para comprobar hashes.
- [`final/postgres_normalized.py`](../final/postgres_normalized.py) verifica el lote sellado antes de cargar el modelo 3FN y ejecuta las consultas PG01–PG10.

## Consultas y evidencia

- **PostgreSQL:** [esquema 3FN](../final/sql/esquema-3nf.sql), [dependencias funcionales](dependencias-funcionales-3nf.json), [PG01–PG10](../final/sql/consultas-3nf.sql) y [pruebas de integridad](../tests/integration/postgres_3nf.sql).
- **MongoDB:** [MG01–MG10 del laboratorio](../final/mongo_queries.py), [CRUD aislado](ejemplos/crud-mongodb-aislado.js) y [ejemplos sobre documentos sintéticos](ejemplos/consultas-mongodb-datos-sinteticos.js). Para el CRUD, desde `mongosh` conectado a `smartcity_final`, ejecutá `globalThis.GUARDAR = true; load('docs/ejemplos/crud-mongodb-aislado.js')`. Los documentos académicos sintéticos no forman parte de las mediciones de Madrid.
- **Hadoop y Spark:** en la [guía del laboratorio](reproducir-laboratorio.md) están los comandos para generar evidencia HDFS, MapReduce, Spark y el cotejo de resultados.

Las versiones anteriores del entorno y de los validadores se pueden consultar en el historial de Git (`fea8a9a`). En `sprint1/` solo queda el [preparador v2](../sprint1/basico/preparar_v2.py): el manifiesto sellado exige su ruta y su SHA-256 originales.
