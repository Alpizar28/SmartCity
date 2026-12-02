# SmartCity Analytics

Proyecto de Bases de Datos (TEC): aire, tráfico y meteorología de Madrid con PostgreSQL, MongoDB, Hadoop y Spark.

## Ejecutar el proyecto

1. Usá Python 3.11 o posterior, Docker Compose v2 y el [ZIP privado autorizado](docs/paquete-de-datos.md).
2. Seguí la [guía desde cero](docs/reproducir-laboratorio.md) para cargar el esquema y las consultas del Sprint 1, preparar el lote del Sprint 2 y validar los resultados.
3. Abrí `streamlit run final/dashboard.py --server.address 127.0.0.1`. Para detener solo el laboratorio, usá `python -m final.manage stop` con el mismo nombre de proyecto.

## Dónde encontrar cada cosa

- [`final/`](final/): preparación, procesamiento, panel y verificadores.
- [`docs/`](docs/): [documento técnico y defensa](docs/referencia-tecnica.md), [comparación de motores](docs/comparacion-de-motores.md) y [atributos del graduado](docs/atributos-del-graduado.md).
- [`sprint1/`](sprint1/): preparador del paquete v2 utilizado por el esquema 3FN.
- [`research/datasets/`](research/datasets/): manifiestos, contratos y preparación de las fuentes. Los datos locales quedan fuera de Git.
- [`tests/`](tests/): pruebas automatizadas y comprobaciones de integridad SQL.
