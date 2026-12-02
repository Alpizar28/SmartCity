# Comparación de los cuatro motores

**Pregunta:** ¿cuántas observaciones hay por fuente, tipo de medición y unidad? Se usó el lote central sellado de Madrid: **3.128.152 observaciones, 14 grupos**. Se preservó la unidad de cada grupo. Los cuatro resultados se cotejaron clave por clave con el manifiesto.

| Motor | Cómo obtiene el conteo | Para qué elegirlo y qué cuesta |
| --- | --- | --- |
| PostgreSQL 16.6 | `GROUP BY` y `SUM(count)` sobre 205.828 filas horarias materializadas | Integridad relacional y consultas frecuentes; preparar e indexar los agregados añade trabajo y espacio. |
| MongoDB 7.0.16 | `$group` y `$sum: 1` sobre 3.128.152 documentos | Registros heterogéneos y consultas documentales; agrupar todo el detalle requiere recorrer la colección. Dos miembros con datos y árbitro; sin sharding. |
| Hadoop 3.4.1 | Streaming agrupa el JSONL en HDFS: 62 bloques con dos copias | Almacenamiento replicado y procesamiento por lotes; hay coste de réplica, arranque y shuffle. MapReduce corrió en modo local. |
| Spark 3.5.6 | DataFrames agrupa el mismo JSONL de HDFS con dos workers y publica los resultados | Transformaciones y análisis en paralelo; leer JSONL, distribuir trabajo y publicar Parquet añade coste de arranque y ejecución. |

**Resultado:** aire **1.795.027**, meteorología **676.195**, tráfico **656.930**. Ejemplo de un grupo: **353.694 lecturas de temperatura en °C** en cada motor. Son lecturas, no sensores físicos.

## Experimento sobre observaciones sin preagregar

Una misma operación en los cuatro motores: contar por `source_id`, `measurement_type` y `unit`. La muestra determinista toma las primeras **10.000 observaciones de cada fuente** del lote sellado. Cada motor recibe las mismas **30.000 filas** (una por observación), con solo esas tres columnas, sin preagregados ni índices por esos campos. PostgreSQL usa una tabla temporal, MongoDB una colección exclusiva del ensayo y Hadoop y Spark comparten el mismo JSONL cargado en HDFS.

Se hacen tres corridas consecutivas por motor, sin descartar la primera, y se comprueba cada grupo en cada corrida. La carga se registra por separado. El tiempo de consulta incluye recuperar el resultado: Hadoop arranca un job por corrida y lo lee de HDFS; PostgreSQL y MongoDB reutilizan la conexión y Spark reutiliza el driver, pero vuelve a leer el JSONL en cada consulta. El laboratorio corrió en un host de 8 CPU lógicas y 13 GiB de RAM; cada worker Spark y el NameNode tienen límite de una CPU. No se vaciaron cachés entre corridas; la muestra mide el coste de esta operación corta, no escalamiento ni rendimiento de producción.

**Resultado:** las 12 corridas coincidieron con el conteo de referencia: 10.000 lecturas por cada uno de los tres grupos de la muestra. Esta muestra tiene un tipo de medición por fuente; el cotejo del lote completo de arriba sí cubre los 14 grupos.

| Motor | Carga (s) | Mediana de consulta (s) | Mín.–máx. (s) |
| --- | ---: | ---: | ---: |
| PostgreSQL | 0,056 | 0,008 | 0,008–0,016 |
| MongoDB | 0,533 | 0,016 | 0,016–0,021 |
| Hadoop | 13,084 (HDFS compartido) | 16,829 | 16,804–18,316 |
| Spark | Usa la misma carga HDFS | 6,923 | 0,808–9,776 |

**Conclusión para la defensa:** en este conteo pequeño, las bases consultaron más rápido; Hadoop y Spark pagaron el coste de ejecutar un trabajo. La variación de Spark entre corridas muestra por qué una sola medición no basta. Esta prueba no permite extrapolar el orden de rendimiento a trabajos grandes.

**Reproducir:** con un [lote preparado](reproducir-laboratorio.md), servicios arriba y el `COMPOSE_PROJECT_NAME` del laboratorio exportado, ejecutá `python -m final.benchmark`. El informe JSON registra el SHA-256 del insumo, los conteos, las cargas y los tiempos individuales, medianas y rangos. Para repetir solo el cotejo del lote completo ya procesado, ejecutá `python -m final.compare`.
