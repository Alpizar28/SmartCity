#!/usr/bin/python
# coding: utf-8
"""Hadoop Streaming: conteos por fuente, tipo y unidad. Compatible con Python 2 y 3."""
from __future__ import print_function
from decimal import Decimal
from itertools import groupby
import json
import math
import sys

TRAFFIC_THRESHOLD = 2000


def mapper(lines):
    for line in lines:
        row = json.loads(line)
        key = '|'.join([row['source_id'], row['measurement_type'], row['unit']])
        print(key + '\t1')


def activity_mapper(lines):
    for line in lines:
        row = json.loads(line)
        print('channel|%s|%s\t1' % (row['channel_id'], row['source_day'][:7]))
        if row['demo_event'] and row['zone_id']:
            print('event|%s\t1' % row['zone_id'])


def reducer(lines):
    """Streaming entrega las claves ordenadas."""
    previous = None
    total = 0
    for line in lines:
        key, value = line.rstrip('\n').split('\t')
        if previous is not None and key != previous:
            print(previous + '\t' + str(total))
            total = 0
        previous = key
        total += int(value)
    if previous is not None:
        print(previous + '\t' + str(total))


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return not math.isnan(value) and not math.isinf(value)
    except OverflowError:
        return False


def analytics_mapper(lines):
    for line in lines:
        row = json.loads(line)
        month = row['source_day'][:7]
        source, kind, unit = (row[key] for key in ('source_id', 'measurement_type', 'unit'))
        channel = row['channel_id']
        origin = row.get('data_origin', 'unknown')
        sensor = row.get('sensor_id')
        # Los vínculos de sensores vienen del contrato de entrada, no se infieren del canal.
        identities = [('channel', channel)]
        if sensor and origin in ('observed', 'synthetic'):
            identities.append(('sensor', sensor))
        else:
            print('unlinked|%s|%s\t1' % (origin, month))
        value = row.get('value')
        valid = finite_number(value)
        meteo = source == 'MAD-METEO' and kind == 'MAD-METEO:83'
        for scope, identity in identities:
            print('count|%s|%s|%s\t1' % (scope, origin, identity))
            if valid and (not meteo or unit == 'degC'):
                print('monthly|%s|%s|%s|%s|%s|%s|%s\t%s' %
                      (scope, origin, identity, month, source, kind, unit, value))
        if meteo and origin == 'observed':
            if unit == 'degC' and valid:
                print('temperature|all|%s|%s\t%s' % (kind, unit, value))
                print('temperature|%s|%s|%s\t%s' % (month, kind, unit, value))
            else:
                reason = 'unit' if unit != 'degC' else 'value'
                print('temperature_rejected|%s|%s\t1' % (month, reason))
        if (origin == 'observed' and source == 'MAD-TRAFFIC' and kind == 'MAD-TRAFFIC:intensidad' and unit == 'veh/h'
                and row.get('demo_event') is True and valid and value > TRAFFIC_THRESHOLD):
            zone = row.get('zone_id')
            if zone:
                print('event_demo|%s|%s|known|%s\t1' % (source, month, zone))
            else:
                print('event_demo|%s|%s|unknown\t1' % (source, month))


def analytics_reducer(lines):
    records = (line.rstrip('\n').split('\t', 1) for line in lines)
    rankings = {}
    for key, group in groupby(records, lambda row: row[0]):
        product = key.split('|', 1)[0]
        if product in ('monthly', 'temperature'):
            count, total = 0, Decimal(0)
            for _, value in group:
                count += 1
                total += Decimal(value)
            print('%s\t%s\t%s\t%s' % (key, count, total, total / count))
        else:
            count = sum(int(value) for _, value in group)
            print('%s\t%s\t\t' % (key, count))
            if product == 'count':
                _, scope, origin, identity = key.split('|')
                rankings.setdefault((scope, origin), []).append((identity, count))
    # Un reducer genera un ranking global; solo retiene un conteo por identidad.
    for (scope, origin), counts in sorted(rankings.items()):
        previous, rank = None, 0
        for identity, count in sorted(counts, key=lambda item: (-item[1], item[0])):
            if count != previous:
                rank += 1
                previous = count
            print('rank|%s|%s|%s|%s\t%s\t\t' % (scope, origin, rank, identity, count))


if __name__ == '__main__':
    actions = {'map': mapper, 'map-activity': activity_mapper, 'reduce': reducer,
               'map-analytics': analytics_mapper, 'reduce-analytics': analytics_reducer}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise SystemExit('Usage: batch.py map|map-activity|reduce|map-analytics|reduce-analytics')
    actions[sys.argv[1]](sys.stdin)
