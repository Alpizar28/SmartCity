# Paquete de datos para la evaluación

## Copia usada como referencia

- **Archivo y ruta relativa:** `data/releases/SmartCity_DATASET_COMPLETO_PRIVADO.zip`.
- **Versión identificable:** respaldo privado sellado el `2026-10-28T00:38:22.472478+00:00`; contiene la preparación `expanded-v2-2025-01` con contrato `madrid-draft-v2`. `final.prepare` genera una proyección nueva `smartcity-analytics-v1`.
- **SHA-256:** `320ab836156e8f67235cc072108ae910551df216242ed99f48e32cda8697a76d`.
- **Tamaño:** 729.101.163 bytes comprimidos, 3.322.399.529 bytes lógicos sin comprimir, 479 entradas. No equivale a bytes de observaciones únicas; incluye originales y derivados.
- **Estructura:** `DATASET_COMPLETO_manifest.json` (ruta, bytes y SHA-256), `DATASET_COMPLETO_LEER_PRIMERO.md`, `research/datasets/raw/`, y lotes `research/datasets/private_results/`. Para Sprint 2 se usa el directorio v2 sellado y los miembros raw de aire y, con `--include-meteo`, meteorología. Tráfico de enero de 2025 entra del lote v2. PostgreSQL normalizado requiere **todos** los archivos del subdirectorio v2 (incluidas cuarentena, incidentes, semilla y ledger) para comprobar integridad antes de cargar.
- **Procedencia:** Ayuntamiento de Madrid: [aire horario](https://datos.madrid.es/dataset/201200-0-calidad-aire-horario), [tráfico histórico](https://datos.madrid.es/dataset/208627-0-transporte-ptomedida-historico), [meteorología horaria](https://datos.madrid.es/dataset/300352-0-meteorologicos-horarios) e [incidentes](https://datos.madrid.es/dataset/300228-0-accidentes-trafico-detalle). El [manifiesto de descargas](../research/datasets/02_download_manifest.csv) identifica las descargas y hashes de origen. Versiones de energía, licencias y fuentes suplementarias: [fuentes complementarias](fuentes-complementarias.md).

## Si se solicita reproducir la entrega desde otro entorno

El README del respaldo indica entrega solo mediante una carpeta de acceso restringido
del equipo. Este repositorio no incluye un enlace habilitado para el profesor.
El respaldo íntegro contiene originales con datos de personas y materiales con
condiciones de redistribución distintas; **no debe publicarse en GitHub ni con enlace
público**. La existencia de un archivo local no da autorización para redistribuirlo.

Para habilitar la evaluación, la persona responsable de datos debe:

1. Preparar, en un directorio nuevo, un ZIP de evaluación con la misma estructura
   interna, limitado a `research/datasets/private_results/expanded-v2-2025-01/*`,
   `research/datasets/raw/MAD-AIR-file.attempt1.bin` y
   `research/datasets/raw/MAD-METEO-file.attempt1.bin`. Revisar los archivos v2
   antes de autorizar: los incidentes usados son los desidentificados y la
   semilla administrativa está marcada sintética. No incluir originales de
   accidentes o 311, documentos académicos privados, ni secretos. Si se van
   a evaluar los escenarios de energía, añadir únicamente sus dos miembros
   de origen y un manifiesto de distribución con sus hashes y licencias:
   `research/datasets/raw/MAD-ENERGY-file.attempt1.bin` y
   `research/datasets/raw/lcl_members/LCL-June2015v2_0.csv`.
2. Verificar que se conservan los hashes de los **miembros** originales y que
   las cargas se reproducen. Publicar el **nuevo** SHA-256 del ZIP, su nombre,
   versión y tamaño en la entrega. No usar el SHA-256 del respaldo como firma
   del ZIP reducido: serán dos archivos diferentes.
3. Subir ese ZIP **aprobado** a la entrega institucional o carpeta privada de
   Drive y conceder permiso de lectura al correo institucional del profesor.
   Confirmar con la cuenta destinataria que el archivo se descarga y que el
   SHA-256 coincide. Entregar el enlace por el canal del curso, junto con el
   commit aprobado. No exigir acceso a rutas personales ni volúmenes de Docker.

## Verificación y preparación

Para verificar la **copia de referencia** ya autorizada, desde la raíz:

```bash
ZIP=data/releases/SmartCity_DATASET_COMPLETO_PRIVADO.zip
V2=research/datasets/private_results/expanded-v2-2025-01
printf '%s  %s\n' 320ab836156e8f67235cc072108ae910551df216242ed99f48e32cda8697a76d "$ZIP" | sha256sum -c -
unzip -n "$ZIP" "$V2/*"
python -m final.prepare --archive "$ZIP" --v2 "$V2" --include-meteo --output data/final
```

Para el ZIP de evaluación, usar su nombre y SHA-256 aprobados en vez de los
anteriores. Si se preparó `SmartCity_DATASET_EVALUACION_PRIVADO.zip`, colocalo
en `data/releases/` y exportá
`ZIP=data/releases/SmartCity_DATASET_EVALUACION_PRIVADO.zip` antes de seguir
la [guía del laboratorio](reproducir-laboratorio.md). El responsable de datos debe entregar
su archivo `.zip.sha256` por el canal privado del curso; desde `data/releases/`,
verificá ambos con `sha256sum -c SmartCity_DATASET_EVALUACION_PRIVADO.zip.sha256`.

No es necesario extraer todos los originales: `final.prepare` abre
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
