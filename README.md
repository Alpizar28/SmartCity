# SmartCity Analytics

Proyecto de Bases de Datos (TEC): aire, tráfico y meteorología de Madrid con PostgreSQL, MongoDB, Hadoop y Spark.

## Ejecutar el proyecto

1. Cloná el repositorio y entrá a `SmartCity/`. Necesitás Python 3.11 o posterior, Docker con Compose v2, `unzip` y espacio libre para los datos y los volúmenes.
2. Descargá el [ZIP reducido de evaluación](https://drive.google.com/file/d/1psHuNG7kU5ggsYXDYQ2e4VTXobb_O3IO/view?usp=sharing), guardalo en `data/releases/` y [verificá su SHA-256](docs/paquete-de-datos.md#verificación-del-zip).
3. Seguí la [guía desde cero](docs/reproducir-laboratorio.md) para generar el lote, ejecutarlo en los cuatro motores y comprobar los resultados.
4. Abrí el [dashboard local](http://127.0.0.1:8501) y elegí **Consultar por → Tecnología** para ver PostgreSQL, MongoDB, Spark o Hadoop.

## Dónde encontrar cada cosa

- [`sprint1/`](sprint1/): preparador v2, [SQL de PostgreSQL](sprint1/sql/), [carga de bases](sprint1/almacenamiento/) y [consultas de MongoDB](sprint1/consultas/mongo_queries.py). El material histórico de la defensa local está en `sprint1/defensa/`.
- [`sprint2/`](sprint2/): [consultas de Spark](sprint2/consultas/consultas_spark.py) y [Hadoop](sprint2/consultas/consultas_hadoop.py), [preparación de datos](sprint2/preparacion/) y [verificación de resultados](sprint2/verificacion/).
- [`laboratorio/`](laboratorio/): [dashboard](laboratorio/dashboard.py), [Docker Compose](laboratorio/compose.yaml) y verificaciones entre los cuatro motores.
- [`docs/`](docs/): [documento técnico y defensa](docs/referencia-tecnica.md), [comparación de motores](docs/comparacion-de-motores.md) y [atributos del graduado](docs/atributos-del-graduado.md).
- [`research/datasets/`](research/datasets/): manifiestos, contratos y preparación de las fuentes. Los datos locales quedan fuera de Git.
- [`tests/`](tests/): pruebas automatizadas y comprobaciones de integridad SQL.
