"""Run the benchmark's shared SQL on raw HDFS rows from a Spark driver."""
import json
import sys
from time import perf_counter

from pyspark.sql import SparkSession


if __name__ == '__main__':
    path, query, repetitions, *columns = sys.argv[1:]
    spark = SparkSession.builder.appName('SmartCity count benchmark').getOrCreate()
    try:
        spark.read.schema(', '.join(f'{key} STRING' for key in columns)).json(path).createOrReplaceTempView('observations')
        timings = []
        results = []
        for _ in range(int(repetitions)):
            started = perf_counter()
            results.append([list(row) for row in spark.sql(query).collect()])
            timings.append(perf_counter() - started)
        print('BENCHMARK ' + json.dumps({'counts': results, 'query_seconds': timings}), flush=True)
    finally:
        spark.stop()
