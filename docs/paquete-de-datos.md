# Paquete de datos para la evaluación

## ZIP para reproducir la entrega

Descargá [`SmartCity_DATASET_EVALUACION_PRIVADO.zip` de Google Drive](https://drive.google.com/file/d/1psHuNG7kU5ggsYXDYQ2e4VTXobb_O3IO/view?usp=sharing) y guardalo en `data/releases/` sin cambiarle el nombre.

- **Tamaño:** 233.453.890 bytes (233,5 MB), 9 archivos.
- **SHA-256:** `1b9ceecb0c304475f81860f7e670ae645441fffc9de02eb1e92d14aeb632cfbb`.
- **Contenido:** lote sellado `research/datasets/private_results/expanded-v2-2025-01/` (`madrid-draft-v2`) y los archivos `research/datasets/raw/MAD-AIR-file.attempt1.bin` y `research/datasets/raw/MAD-METEO-file.attempt1.bin`. El tráfico ya está en el lote v2. Los incidentes del lote están desidentificados y la semilla administrativa es sintética.
- **Alcance:** reproduce PostgreSQL, MongoDB, Spark y Hadoop para el laboratorio central. Los escenarios de energía, geografía histórica y suplementos usan [insumos adicionales](fuentes-complementarias.md).

## Respaldo completo de referencia

- **Archivo y ruta relativa:** `data/releases/SmartCity_DATASET_COMPLETO_PRIVADO.zip`.
- **Versión identificable:** respaldo privado sellado el `2026-10-28T00:38:22.472478+00:00`; contiene la preparación `expanded-v2-2025-01` con contrato `madrid-draft-v2`. `sprint2.preparacion.prepare` genera una proyección nueva `smartcity-analytics-v1`.
- **SHA-256:** `320ab836156e8f67235cc072108ae910551df216242ed99f48e32cda8697a76d`.
- **Tamaño:** 729.101.163 bytes comprimidos, 3.322.399.529 bytes lógicos sin comprimir, 479 entradas. No equivale a bytes de observaciones únicas; incluye originales y derivados.
- **Estructura:** `DATASET_COMPLETO_manifest.json` (ruta, bytes y SHA-256), `DATASET_COMPLETO_LEER_PRIMERO.md`, `research/datasets/raw/`, y lotes `research/datasets/private_results/`. Para Sprint 2 se usa el directorio v2 sellado y los miembros raw de aire y, con `--include-meteo`, meteorología. Tráfico de enero de 2025 entra del lote v2. PostgreSQL normalizado requiere **todos** los archivos del subdirectorio v2 (incluidas cuarentena, incidentes, semilla y ledger) para comprobar integridad antes de cargar.
- **Procedencia:** Ayuntamiento de Madrid: [aire horario](https://datos.madrid.es/dataset/201200-0-calidad-aire-horario), [tráfico histórico](https://datos.madrid.es/dataset/208627-0-transporte-ptomedida-historico), [meteorología horaria](https://datos.madrid.es/dataset/300352-0-meteorologicos-horarios) e [incidentes](https://datos.madrid.es/dataset/300228-0-accidentes-trafico-detalle). El [manifiesto de descargas](../research/datasets/02_download_manifest.csv) identifica las descargas y hashes de origen. Versiones de energía, licencias y fuentes suplementarias: [fuentes complementarias](fuentes-complementarias.md).

El respaldo completo contiene originales con datos de personas y materiales con otras condiciones de redistribución. Conservá ese respaldo en almacenamiento privado; el enlace de arriba corresponde al ZIP reducido.

## Verificación del ZIP

Desde la raíz del repositorio, con el ZIP de evaluación descargado:

```bash
(
  cd data/releases &&
  printf '%s  %s\n' 1b9ceecb0c304475f81860f7e670ae645441fffc9de02eb1e92d14aeb632cfbb \
    SmartCity_DATASET_EVALUACION_PRIVADO.zip > SmartCity_DATASET_EVALUACION_PRIVADO.zip.sha256 &&
  sha256sum -c SmartCity_DATASET_EVALUACION_PRIVADO.zip.sha256
)
```

Este comando crea el archivo de suma que usa la [guía del laboratorio](reproducir-laboratorio.md) y confirma que la descarga coincide con el ZIP de evaluación.

No es necesario extraer todos los originales: `sprint2.preparacion.prepare` abre
directamente el CSV de aire y meteo contenidos en el ZIP y coteja sus hashes.
Mantener el v2 y salidas privadas ignorados por Git. Se necesitan varios GiB
durante preparación y más para HDFS (factor 2), Docker, Parquet, MongoDB
replicado y PostgreSQL; reservar margen según la [guía del laboratorio](reproducir-laboratorio.md).

## Límites y escenarios

- Lote central: aire y meteo históricos más una muestra del tráfico madrileño
  de enero 2025 (`id % 20 == 0`). Los dispositivos físicos no se infieren
  del identificador de un canal. La ubicación de inventario no acredita
  geografía histórica sin la fuente complementaria.
- La geografía opcional de tráfico (`--traffic-geo`) requiere `pyproj` y
  `pyshp` y el ZIP oficial sellado mencionado en [fuentes complementarias](fuentes-complementarias.md).
  Conserva CRS, período y procedencia. El mapa del panel solo usa coordenadas históricas verificadas.
- Energía Madrid (edificios, mensual) y Londres (hogares, intervalos de 30
  minutos) tienen manifiestos, prefijos HDFS y productos distintos. No se
  usan para completar horas o distritos de la otra ciudad. Chicago (minutos
  de viaje) y Mauna Loa (ppm mensual) son suplementos separados y no se
  materializan como mediciones de Madrid.
