# SmartCity Analytics

Proyecto de Bases de Datos (TEC): aire, tráfico y meteorología de Madrid con PostgreSQL, MongoDB, Hadoop y Spark.

## Ejecutar el proyecto

1. Usá Python 3.11 o posterior, Docker Compose v2 y el [ZIP privado autorizado](docs/paquete-de-datos.md).
2. Seguí la [guía desde cero](docs/reproducir-laboratorio.md) para cargar el esquema y las consultas del Sprint 1, preparar el lote del Sprint 2 y validar los resultados.
3. Abrí `python -m streamlit run laboratorio/dashboard.py --server.address 127.0.0.1`. Para detener solo el laboratorio, usá `python -m laboratorio.manage stop` con el mismo nombre de proyecto.

## Dónde encontrar cada cosa

- [`sprint1/`](sprint1/): preparador v2, [SQL de PostgreSQL](sprint1/sql/), [carga de bases](sprint1/almacenamiento/) y [consultas de MongoDB](sprint1/consultas/mongo_queries.py). El material histórico de la defensa local está en `sprint1/defensa/`.
- [`sprint2/`](sprint2/): [consultas de Spark](sprint2/consultas/consultas_spark.py) y [Hadoop](sprint2/consultas/consultas_hadoop.py), [preparación de datos](sprint2/preparacion/) y [verificación de resultados](sprint2/verificacion/).
- [`laboratorio/`](laboratorio/): [dashboard](laboratorio/dashboard.py), [Docker Compose](laboratorio/compose.yaml) y verificaciones entre los cuatro motores.
- [`docs/`](docs/): [documento técnico y defensa](docs/referencia-tecnica.md), [comparación de motores](docs/comparacion-de-motores.md) y [atributos del graduado](docs/atributos-del-graduado.md).
- [`research/datasets/`](research/datasets/): manifiestos, contratos y preparación de las fuentes. Los datos locales quedan fuera de Git.
- [`tests/`](tests/): pruebas automatizadas y comprobaciones de integridad SQL.
