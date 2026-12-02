"""Carga y consultas PG01–PG10 en una base separada del laboratorio local."""
import argparse
from functools import lru_cache
from itertools import islice
import json
from pathlib import Path
import re

from psycopg.errors import DuplicateDatabase
from psycopg.rows import dict_row

from sprint1.almacenamiento.postgres import connection
from sprint1.basico.preparar_v2 import stable_id, verificar_paquete

ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / 'research/datasets/private_results/expanded-v2-2025-01'
DDL = ROOT / 'sprint1/sql/esquema-3nf.sql'
QUERIES = ROOT / 'sprint1/sql/consultas-3nf.sql'
DISTRICTS = ROOT / 'sprint1/reference/distritos-madrid.json'
TITLES = {
    'PG01': 'Sensores por tipo',
    'PG02': 'Sensores por ubicación',
    'PG03': 'Sensores activos e inactivos',
    'PG04': 'Sensores por organismo',
    'PG05': 'Ubicaciones con más sensores',
    'PG06': 'Sensores instalados por año',
    'PG07': 'Sensores sin actividad registrada',
    'PG08': 'Ranking de zonas monitoreadas (inventario sintético)',
    'PG09': 'Actividad por canal (vista SQL)',
    'PG10': 'Canales por estación (función SQL)',
}


@lru_cache(maxsize=1)
def statements():
    queries = {}
    number = None
    lines = []
    for line in QUERIES.read_text().splitlines():
        match = re.match(r'^-- (PG\d{2}):', line)
        if match:
            if number is not None:
                raise ValueError('Consulta sin punto y coma: ' + number)
            number = match.group(1)
            if number in queries:
                raise ValueError('Consulta duplicada: ' + number)
            lines = []
            continue
        if number is None or line.lstrip().startswith('--'):
            continue
        lines.append(line)
        if line.rstrip().endswith(';'):
            statement = '\n'.join(lines).strip().removesuffix(';')
            if not re.match(r'^(SELECT|WITH)\b', statement, re.IGNORECASE):
                raise ValueError('Se esperaba una consulta SELECT/CTE: ' + number)
            queries[number] = statement
            number = None
    if number is not None:
        raise ValueError('Consulta sin punto y coma: ' + number)
    if queries.keys() != TITLES.keys():
        raise ValueError('Falta alguna consulta PG01–PG10')
    return queries


def catalogs_sql(catalogs, admin):
    statements = ['SET search_path=smartcity,pg_temp;']

    def insert(table, rows, types):
        columns = ','.join(field.split()[0] for field in types.split(','))
        payload = json.dumps(rows, ensure_ascii=False, allow_nan=False).replace("'", "''")
        statements.append(f'INSERT INTO {table}({columns}) SELECT {columns} FROM '
                          f"json_to_recordset('{payload}') x({types});")

    insert('sources', list(catalogs['sources'].values()), 'source_id text,name text,publisher text')
    insert('source_versions', list(catalogs['source_versions'].values()),
           'source_version text,source_id text,original_path text')
    names = json.loads(DISTRICTS.read_text())['names']
    insert('zones', [{**row, 'name': names.get(row['zone_id'], row['name'])}
                     for row in catalogs['zones'].values()], 'zone_id text,name text,level text')
    locations, stations = [], []
    for row in catalogs['stations'].values():
        location = stable_id('location', row['station_id'], 'current-inventory')
        locations.append({**row, 'location_id': location, 'inventory_version':
                          row['inventory_reference']['sha256'] if row.get('inventory_reference') else None})
        stations.append({**row, 'location_id': location})
    insert('locations', locations, 'location_id text,zone_id text,name text,latitude double precision,'
           'longitude double precision,coordinate_crs text,historical_location_verified boolean,inventory_version text')
    insert('stations', stations, 'station_id text,source_id text,source_key text,name text,location_id text,inventory_present boolean')
    types = list(catalogs['measurement_types'].values())
    categories = sorted({row['category_id'] for row in types})
    insert('sensor_categories', [{'category_id': key, 'name': f'Categoría administrativa sintética {n:02d}'}
                                 for n, key in enumerate(categories, 1)], 'category_id text,name text')
    insert('measurement_types', types, 'measurement_type text,source_id text,code text,unit text,candidate_unit text,unit_status text')
    insert('organizations', admin['organizations'], 'organization_id text,name text,responsible_person_or_role text,'
           'evidence_reference text,data_origin text,provenance jsonb')
    insert('users', admin['users'], 'user_id text,name text,email text,consent_reference text,demo_only boolean,data_origin text')
    insert('sensor_types', [{'sensor_type': 'demo-type:' + key,
                            'name': f'Tipo de dispositivo sintético {n:02d}', 'category_id': key,
                            'data_origin': 'synthetic', 'evidence_reference': 'synthetic://sprint1-3nf/types/' + str(n)}
                            for n, key in enumerate(categories, 1)],
           'sensor_type text,name text,category_id text,data_origin text,evidence_reference text')
    insert('sensors', [{**row, 'sensor_type': 'demo-type:' + row['category_id']} for row in admin['sensors']],
           'sensor_id text,name text,sensor_type text,station_id text,installation_date date,administrative_status text,'
           'status_effective_at timestamptz,organization_id text,identity_evidence_reference text,data_origin text,provenance jsonb')
    insert('channels', list(catalogs['channels'].values()),
           'channel_id text,station_id text,source_key jsonb,measurement_type text,catalog_basis text')
    if any(channel.get('sensor_id') is not None for channel in catalogs['channels'].values()):
        raise ValueError('Unexpected physical assignments in sealed dataset')
    return '\n'.join(statements)


def load(v2):
    manifest = verificar_paquete(v2)
    catalogs = json.loads((v2 / 'catalogs.json').read_text())
    admin = json.loads((v2 / 'administrative_seed.json').read_text())
    with connection(autocommit=True) as conn:
        try:
            conn.execute('CREATE DATABASE smartcity_normalized')
        except DuplicateDatabase:
            pass
    with connection(normalized=True) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('smartcity-normalized-v2'))")
        if conn.execute("SELECT to_regnamespace('smartcity')").fetchone()[0] is not None:
            raise ValueError('The normalized schema already exists; this loader does not overwrite it')
        _, begin, ddl = DDL.read_text().partition('\nBEGIN;\n')
        ddl, commit, remainder = ddl.rpartition('\nCOMMIT;')
        if not begin or not commit or remainder.strip():
            raise ValueError('Unexpected normalized DDL transaction')
        conn.execute(ddl)
        conn.execute(catalogs_sql(catalogs, admin))
        # Convierte páginas dentro de la misma transacción sin guardar otra copia del JSONL.
        statement = """
            INSERT INTO smartcity.observations
            SELECT (jsonb_populate_record(NULL::smartcity.observations, doc ||
                jsonb_build_object('observed_at', doc->'observed_at'->>'$date',
                                   'raw_locator', (doc->'raw_reference')-'sha256'))).*
            FROM jsonb_array_elements(%s::jsonb) AS records(doc)
        """
        inserted = 0
        with (v2 / 'accepted.extjsonl').open(encoding='utf-8') as rows:
            while page := list(islice(rows, 2000)):
                payload = '[' + ','.join(line.rstrip('\n') for line in page) + ']'
                inserted += conn.execute(statement, (payload,)).rowcount
        if inserted != manifest['accepted']:
            raise ValueError('Normalized load count differs from the manifest')
        conn.execute('ANALYZE smartcity.observations')
    return inserted


def query(code):
    statement = statements()[code]
    with connection(readonly=True, normalized=True) as conn:
        conn.execute("SET LOCAL statement_timeout = '8s'")
        with conn.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(statement).fetchall()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v2', type=Path, default=V2)
    args = parser.parse_args()
    print(f'Lecturas cargadas en smartcity_normalized: {load(args.v2):,}')
