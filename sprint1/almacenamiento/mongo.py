"""Colección analítica en el replica set local. No es sharding."""
import argparse
from collections import Counter
from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import time

from pymongo import MongoClient, InsertOne, UpdateOne
from pymongo.errors import ConnectionFailure, OperationFailure
from pymongo.write_concern import WriteConcern

from laboratorio.manage import DEFAULT_GENERATION, wait_until

ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / 'research/datasets/private_results/expanded-v2-2025-01'


def password():
    db_credential = os.environ.get('SMARTCITY_FINAL_PASSWORD')
    if db_credential:
        return db_credential.strip()
    return (ROOT / '.cache/final-password').read_text().strip()


def replica_ports():
    return (int(os.environ.get('SMARTCITY_MONGO1_PORT', '57027')),
            int(os.environ.get('SMARTCITY_MONGO2_PORT', '57028')))


def client(port=None):
    if port is None:
        port = replica_ports()[0]
    return MongoClient('127.0.0.1', port, username='admin', authSource='admin',
                       directConnection=True, serverSelectionTimeoutMS=5000,
                       connectTimeoutMS=5000, **{'password': password()})


def primary():
    for port in replica_ports():
        connection = client(port)
        try:
            if connection.admin.command('hello')['isWritablePrimary']:
                return connection
        except ConnectionFailure:
            connection.close()
            continue
        except OperationFailure:
            connection.close()
            raise
        connection.close()
    raise RuntimeError('No primary available in the two owned local ports')


def initialize(timeout=180):
    config = {'_id': 'scfinal', 'members': [
        {'_id': 0, 'host': 'mongo1:27017', 'priority': 2},
        {'_id': 1, 'host': 'mongo2:27017'},
        {'_id': 2, 'host': 'mongo-arbiter:27017', 'arbiterOnly': True}]}
    initiated = False

    def replica_ready():
        nonlocal initiated
        with client() as connection:
            try:
                status = connection.admin.command('replSetGetStatus')
            except ConnectionFailure:
                return None
            except OperationFailure as exc:
                if exc.code != 94:  # NotYetInitialized
                    raise
                try:
                    connection.admin.command('replSetInitiate', config)
                    initiated = True
                except ConnectionFailure:
                    return None
                except OperationFailure as retry:
                    if retry.code not in (23, 74):  # AlreadyInitialized or quorum NodeNotFound
                        raise
                return None
        expected = {member['host'] for member in config['members']}
        if status['set'] != config['_id'] or {member['name'] for member in status['members']} != expected:
            raise ValueError('Existing MongoDB replica set differs; use a separate Compose project')
        roles = sorted(member['stateStr'] for member in status['members'] if member['health'] == 1)
        if roles == ['ARBITER', 'PRIMARY', 'SECONDARY']:
            return roles
        return None

    roles = wait_until(replica_ready, 'MongoDB PRIMARY, SECONDARY and ARBITER', timeout)
    return {'status': 'READY', 'already_initialized': not initiated, 'members': roles}


def load(generation):
    manifest = json.loads((generation / 'manifest.json').read_text())
    source = generation / 'observations.jsonl'
    digest = hashlib.sha256()
    with source.open('rb') as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    file_hash = digest.hexdigest()
    if file_hash != manifest['output_hashes']['observations.jsonl']:
        raise ValueError('Changed analytical generation')
    started = time.perf_counter()
    with primary() as connection:
        db = connection.get_database('smartcity_final', write_concern=WriteConcern('majority', wtimeout=60000))
        previous = db.runs.find_one({'_id': file_hash})
        resuming = previous is not None and previous.get('status') == 'LOADING'
        if previous and not resuming:
            if db.observations.count_documents({}) != manifest['count']:
                raise ValueError('Published collection count changed')
            return {'status': 'PASS', 'idempotent_reuse': True, 'count': manifest['count']}
        if db.runs.find_one({'_id': {'$ne': file_hash}}) or (not previous and db.observations.estimated_document_count()):
            raise ValueError('Existing incomplete/different data: use a new isolated environment, no overwrite')
        if previous and previous['count'] != manifest['count']:
            raise ValueError('Incomplete Mongo generation manifest mismatch')
        if 'observations' not in db.list_collection_names():
            db.create_collection('observations', check_exists=False, validator={'$jsonSchema': {
                'bsonType': 'object', 'required': ['_id', 'channel_id', 'observed_at', 'value', 'record_hash', 'schema_version'],
                'properties': {'_id': {'bsonType': 'string'}, 'value': {'bsonType': ['double', 'int', 'long']},
                    'schema_version': {'enum': ['smartcity-analytics-v1']}, 'record_hash': {'bsonType': 'string'}}}})
        if not previous:
            # Un solo marcador permite reanudar el mismo archivo sin admitir otro lote.
            db.runs.create_index('slot', unique=True, sparse=True)
            db.runs.insert_one({'_id': file_hash, 'slot': 'observations',
                                'count': manifest['count'], 'status': 'LOADING'})
        batch = []
        count = 0
        with source.open() as stream:
            for line in stream:
                row = json.loads(line)
                row['local_hour'] = datetime.fromisoformat(row['original_time']).hour
                if resuming:
                    batch.append(UpdateOne({'_id': row['_id'], 'record_hash': row['record_hash']},
                                           {'$setOnInsert': row}, upsert=True))
                else:
                    batch.append(InsertOne(row))
                if len(batch) == 2000:
                    db.observations.bulk_write(batch, ordered=True)
                    count += len(batch)
                    batch = []
                    if count % 100000 == 0:
                        print('Mongo replicated records:', count, flush=True)
        if batch:
            db.observations.bulk_write(batch, ordered=True)
            count += len(batch)
        db.observations.create_index([('channel_id', 1), ('observed_at', 1)], unique=True)
        db.observations.create_index([('measurement_type', 1), ('source_day', 1), ('local_hour', 1)])
        db.observations.create_index([('zone_id', 1), ('measurement_type', 1)])
        if count != manifest['count'] or db.observations.count_documents({}) != count:
            raise ValueError('Mongo count mismatch')
        groups = list(db.observations.aggregate([{'$group': {'_id': '$measurement_type',
            'count': {'$sum': 1}, 'sum': {'$sum': '$value'}, 'min': {'$min': '$value'}, 'max': {'$max': '$value'}}}],
            allowDiskUse=True))
        for group in groups:
            ref = manifest['reference_by_measurement'][group['_id']]
            if group['count'] != ref['count'] or group['min'] != ref['min'] or group['max'] != ref['max']:
                raise ValueError('Mongo independent extrema/count mismatch')
            if not math.isclose(group['sum'], ref['sum'], rel_tol=1e-9, abs_tol=1e-6):
                raise ValueError('Mongo independent sum mismatch')
        db.runs.update_one({'_id': file_hash, 'count': count, 'status': 'LOADING'}, {'$set': {'status': 'PASS'}})
        status = connection.admin.command('replSetGetStatus')
        members = [{key: item.get(key) for key in ('name', 'health', 'stateStr', 'optimeDate')}
                   for item in status['members']]
        return {'status': 'PASS', 'count': count, 'independent_reference_verified': True,
                'elapsed_seconds': time.perf_counter() - started, 'members': members,
                'limits': 'Replica set: two data-bearing nodes + arbiter on one host; not sharding'}


def query(measurement, start, end, zone, hour_start=0, hour_end=23):
    match = {'measurement_type': measurement, 'source_day': {'$gte': str(start), '$lte': str(end)},
             'local_hour': {'$gte': hour_start, '$lte': hour_end}}
    if zone is not None:
        match['zone_id'] = zone
    with primary() as connection:
        rows = list(connection.smartcity_final.observations.aggregate([
            {'$match': match}, {'$group': {'_id': {'source_day': '$source_day', 'zone_id': '$zone_id', 'unit': '$unit'},
                'count': {'$sum': 1}, 'total_value': {'$sum': '$value'}, 'min': {'$min': '$value'},
                'max': {'$max': '$value'}, 'demo_events': {'$sum': {'$toInt': '$demo_event'}}}},
            {'$sort': {'_id.source_day': 1}}], maxTimeMS=10000, allowDiskUse=True))
        return [{**row['_id'], **{key: value for key, value in row.items() if key != '_id'}} for row in rows]


def incident_documents(v2):
    manifest = json.loads((v2 / 'preparation.json').read_text())
    raw = (v2 / 'incidents.extjsonl').read_bytes()
    fingerprint = hashlib.sha256(raw).hexdigest()
    if fingerprint != manifest['output_hashes']['incidents.extjsonl']:
        raise ValueError('Changed incident file')
    documents = []
    for line in raw.splitlines():
        row = json.loads(line)
        day = date.fromisoformat(row['reported_date'])
        if (row['source_id'] != 'MAD-CRASH' or row['data_origin'] != 'observed'
                or row['person_fields_removed'] is not True or day.year != manifest['incident_year']):
            raise ValueError('Unexpected incident provenance or year')
        documents.append({'_id': row['_id'], 'reported_date': day.isoformat(),
                          'category': row['category'], 'zone_id': row['zone_id']})
    if (not documents or len({row['_id'] for row in documents}) != len(documents)
            or len(documents) != manifest['incidents']
            or Counter(row['category'] for row in documents) != manifest['incident_categories']):
        raise ValueError('Incident counts do not match the manifest')
    return fingerprint, documents


def load_incidents(v2):
    fingerprint, documents = incident_documents(v2)
    with primary() as connection:
        db = connection.get_database('smartcity_final', write_concern=WriteConcern('majority', wtimeout=60000))
        previous = db.incident_import.find_one({'_id': 'v2'})
        if previous and previous['sha256'] != fingerprint:
            raise ValueError('Another incident generation is already registered')
        db.incident_import.update_one({'_id': 'v2', 'sha256': fingerprint},
                                      {'$setOnInsert': {'status': 'loading'}}, upsert=True)
        db.incidents.create_index('reported_date')
        db.incidents.create_index([('zone_id', 1), ('reported_date', 1)])
        # Un mismo ID con contenido distinto debe fallar, no sobrescribirse.
        result = db.incidents.bulk_write([UpdateOne(row, {'$setOnInsert': row}, upsert=True)
                                          for row in documents])
        count = db.incidents.count_documents({})
        if count != len(documents):
            raise ValueError('Unexpected documents in the incidents collection')
        db.incident_import.update_one({'_id': 'v2', 'sha256': fingerprint},
                                      {'$set': {'status': 'PASS', 'count': count}})
    return {'status': 'PASS', 'count': count, 'inserted': result.upserted_count, 'sha256': fingerprint}


def incident_coverage():
    with primary() as connection:
        db = connection.smartcity_final
        if not db.incident_import.find_one({'_id': 'v2', 'status': 'PASS'}):
            return None
        rows = list(db.incidents.aggregate([{'$group': {'_id': None,
            'first': {'$min': '$reported_date'}, 'last': {'$max': '$reported_date'},
            'zones': {'$addToSet': '$zone_id'}}}], maxTimeMS=5000))
    if not rows:
        return None
    row = rows[0]
    return date.fromisoformat(row['first']), date.fromisoformat(row['last']), row['zones']


def incidents_by_category(start, end, zone=None):
    match = {'reported_date': {'$gte': start.isoformat(), '$lte': end.isoformat()}}
    if zone is not None:
        match['zone_id'] = zone
    with primary() as connection:
        return list(connection.smartcity_final.incidents.aggregate([
            {'$match': match},
            {'$group': {'_id': '$category', 'count': {'$sum': 1}}},
            {'$sort': {'count': -1, '_id': 1}},
        ], maxTimeMS=5000))


def measurement_extrema(measurement, unit, start, end, zone=None):
    match = {'measurement_type': measurement, 'unit': unit,
             'source_day': {'$gte': start.isoformat(), '$lte': end.isoformat()}}
    if zone is not None:
        match['zone_id'] = zone
    with primary() as connection:
        rows = list(connection.smartcity_final.observations.aggregate([
            {'$match': match},
            {'$group': {'_id': None, 'count': {'$sum': 1},
                        'min': {'$min': '$value'}, 'max': {'$max': '$value'}}},
        ], maxTimeMS=8000))
    return rows[0] if rows else None


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'load', 'load-incidents'])
    parser.add_argument('--generation', type=Path, default=DEFAULT_GENERATION)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--v2', type=Path, default=V2, help='Source folder for load-incidents')
    args = parser.parse_args()
    if args.report.exists():
        parser.error('Use a new evidence path')
    if args.action == 'init':
        result = initialize()
    elif args.action == 'load-incidents':
        result = load_incidents(args.v2)
    else:
        result = load(args.generation)
    with args.report.open('x') as stream:
        json.dump(result, stream, indent=2, default=str)
    print('Evidence:', args.report)
