# SmartCity Analytics

Proyecto de Bases de Datos (TEC): aire, tráfico y meteorología de Madrid con PostgreSQL, MongoDB, Hadoop y Spark.

## Ejecutar el proyecto

1. Usá Python 3.11 o posterior, Docker Compose v2 y el [ZIP privado autorizado](docs/paquete-de-datos.md).
2. Seguí la [guía desde cero](docs/reproducir-laboratorio.md) para cargar el esquema y las consultas del Sprint 1, preparar el lote del Sprint 2 y validar los resultados.
3. Abrí `streamlit run final/dashboard.py --server.address 127.0.0.1`. Para detener solo el laboratorio, usá `python -m final.manage stop` con el mismo nombre de proyecto.

## Defensa con el laboratorio cargado

1. Verificá los servicios con `python -m final.manage ready` y abrí el panel con el comando indicado arriba.
2. Mostrá **Temperatura promedio histórica** en Hadoop y **Evolución temporal** en Spark. El mapa usa coordenadas verificadas para el período si se preparó el lote con la cartografía opcional.
3. Filtrá **Intensidad de tráfico** en PostgreSQL. En MongoDB, mostrá **Accidentes** y **Filtros combinados y canales sobre el umbral**. Cerrá con la [comparación de motores](docs/comparacion-de-motores.md).

HDFS almacena dos copias en el mismo host; MapReduce corre en modo local y Spark usa dos workers. Los canales no equivalen a sensores físicos.

## Dónde encontrar cada cosa

- [`final/`](final/): preparación, procesamiento, panel y verificadores.
- [`docs/`](docs/): [documento técnico](docs/referencia-tecnica.md), [atributos del graduado](docs/atributos-del-graduado.md), [matriz de auditoría](docs/auditoria-de-entrega.md), [paquete de datos](docs/paquete-de-datos.md) y [fuentes complementarias](docs/fuentes-complementarias.md).
- [`research/datasets/`](research/datasets/): manifiestos, contratos y preparación de las fuentes. Los datos locales quedan fuera de Git.
- [`tests/`](tests/): pruebas automatizadas y comprobaciones de integridad SQL.
