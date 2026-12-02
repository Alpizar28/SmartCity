"""Huellas de código de los trabajos Spark y Hadoop."""
from hashlib import sha256
from pathlib import Path


CONSULTAS = Path(__file__).resolve().parents[1] / 'consultas'

# Cada grupo empieza con la huella actual y sigue con las versiones equivalentes.
# Las anteriores solo se aceptan mientras el archivo conserve la huella actual.
_VERSIONES_EQUIVALENTES = {
    'consultas_spark.py': (
        '36761e994f16e41ca6aaa065fee78ef91e5e380430eda70ca27f974fea1bd81c',
        '8b44a373299647023753025325723a9a3d27515b5aa6c92f14da891b134fb3b7',
        '7efac9d92bbad73aef97a8eca28d8e213a59b75ffb4ad13cadfc6233115b8d38',
        'a4f44bb5161584753e7d2a58928890790d402c8bbbb134673c8360b314cf7c0c',
    ),
    'consultas_hadoop.py': (
        'b60ac48f918bdb9b660b3a4c61bab81ee7923051c3d4c39d75733d8c8a1780c1',
        'f0de5d1a9acc92c9af518fbbdf7807a114c8a99b620e05a56520df168417237d',
        '070770e60251e69d9b70083035e1483d2c45b743e8c3c99df069038b1c3ec4e3',
    ),
    'spark_indicators.py': (
        '78ea9cfc525a93f6c4d01db8680b1baa8fb02a2f835a984b5db0e3e6fe63c3f3',
        '81b1522348558689c8f4566cc2c0dfa95ccba400db92920600f71f4ad6dad7df',
    ),
}


def coincide_huella_consulta(archivo, huella):
    actual = sha256((CONSULTAS / archivo).read_bytes()).hexdigest()
    conocida, *anteriores = _VERSIONES_EQUIVALENTES.get(archivo, (None,))
    return huella == actual or (actual == conocida and huella in anteriores)
