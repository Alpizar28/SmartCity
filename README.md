# SmartCity Analytics

Proyecto de Bases de Datos (TEC): aire, tráfico y meteorología de Madrid con PostgreSQL, MongoDB, Hadoop y Spark.

## Defensa con el laboratorio cargado

1. Verificá los servicios con `python -m final.manage ready` y abrí el panel con `streamlit run final/dashboard.py`.
2. Mostrá **Temperatura promedio histórica** en Hadoop (**17,07 °C**) y **Evolución temporal** en Spark. Como respaldo, el **Mapa de estaciones verificadas** permite filtrar por distrito.
3. Filtrá **Intensidad de tráfico** en PostgreSQL; en MongoDB, mostrá **Accidentes por categoría**. Cerrá con la [comparación de motores](docs/comparacion-de-motores.md).

HDFS almacena dos copias en el mismo host; MapReduce corre en modo local y Spark usa dos workers. Los canales no equivalen a sensores físicos.

## Dónde encontrar cada cosa

- [`final/`](final/): preparación, procesamiento, panel y verificadores.
- [`docs/`](docs/): [reproducir el laboratorio](docs/reproducir-laboratorio.md), [paquete de datos](docs/paquete-de-datos.md) y [fuentes complementarias](docs/fuentes-complementarias.md).
- [`research/datasets/`](research/datasets/): manifiestos, contratos y preparación de las fuentes. Los datos locales quedan fuera de Git.
- [`tests/`](tests/): pruebas automatizadas y comprobaciones de integridad SQL.
