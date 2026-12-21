"""48 cells, 96 warmups, 336 measured SELECT + fetchall operations."""
import argparse
import csv
import hashlib
import json
import os
import platform
import re
import sqlite3
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg
from generate import save

ROOT = Path(__file__).resolve().parents[1]

def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')

def csv_write(path, rows):
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

def queries():
    source = (ROOT / 'sql/queries.sql').read_text(encoding='utf-8')
    parts = re.split(r'-- (Q\d+)\s*\n', source)
    return dict(zip(parts[1::2], [s.strip().rstrip(';') for s in parts[2::2]]))

def execute(conn, engine, sql, params=None):
    if engine == 'PostgreSQL':
        sql = re.sub(r':(\w+)', r'%(\1)s', sql)
    return conn.execute(sql, params or {})

def load(conn, engine, data):
    schema = (ROOT / f'sql/schema_{engine.lower()}.sql').read_text(encoding='utf-8')
    if engine == 'SQLite':
        conn.executescript(schema)
    else:
        conn.execute('CREATE SCHEMA IF NOT EXISTS parceltrack_benchmark')
        conn.execute('SET search_path TO parceltrack_benchmark')
        for table in reversed(list(data)):
            conn.execute(f'DROP TABLE IF EXISTS {table} CASCADE')
        conn.execute(schema)
    for table, rows in data.items():
        if engine == 'PostgreSQL':
            with conn.cursor().copy(f'COPY {table} FROM STDIN') as cp:
                for row in rows:
                    cp.write_row(row)
        else:
            conn.executemany(f'INSERT INTO {table} VALUES ({",".join(["?"] * len(rows[0]))})', rows)
    conn.commit()
    conn.execute('ANALYZE')
    conn.commit()

def normalized(rows, unordered=False):
    result = [tuple(x.strftime('%Y-%m-%d %H:%M:%S') if isinstance(x, datetime) else x for x in row) for row in rows]
    return sorted(result) if unordered else result

def validate_constraints(conn, engine):
    # SAVEPOINT keeps this check independent from the loading transaction.
    if engine == 'PostgreSQL':
        conn.execute('BEGIN')
    statements = ["INSERT INTO parcels VALUES (-1,1,'created',0)",
                  "INSERT INTO parcels VALUES (-1,-999,'created',10)",
                  "INSERT INTO customers VALUES (-1,NULL)",
                  "INSERT INTO customers VALUES (1,'duplicate')"]
    for sql in statements:
        conn.execute('SAVEPOINT constraint_check')
        failed = False
        try:
            conn.execute(sql)
        except (sqlite3.IntegrityError, psycopg.IntegrityError):
            failed = True
        finally:
            conn.execute('ROLLBACK TO SAVEPOINT constraint_check')
            conn.execute('RELEASE SAVEPOINT constraint_check')
        assert failed, (engine, sql)
    conn.commit()

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--dsn', default=os.environ.get('PARCELTRACK_DSN', 'host=127.0.0.1 port=55432 dbname=parceltrack user=parceltrack'))
    p.add_argument('--seed', type=int, default=2026)
    a = p.parse_args()
    out = ROOT / 'results'
    out.mkdir(exist_ok=True)
    plans = out / 'plans'
    plans.mkdir(exist_ok=True)
    raw, summary, checks, costs, metadata = [], [], [], [], {}
    qs = queries()
    params = dict(parcel_id=1, event_type='arrived', start='2026-01-10 00:00:00', end='2026-01-12 00:00:00')
    env = dict(os=platform.platform(), python=sys.version, sqlite=sqlite3.sqlite_version,
               client='psycopg '+psycopg.__version__, clock='perf_counter',
               warmups=2, repetitions=7, seed=a.seed, params=params,
               run_utc=datetime.now(__import__('datetime').timezone.utc).isoformat())
    if platform.system() == 'Windows':
        env['hardware'] = json.loads(subprocess.check_output(['powershell','-NoProfile','-Command',
            '@{cpu=(Get-CimInstance Win32_Processor).Name; ram_bytes=(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory; disks=@(Get-PhysicalDisk | Select-Object FriendlyName,MediaType)} | ConvertTo-Json -Depth 4'], text=True))
    with psycopg.connect(a.dsn, autocommit=True, prepare_threshold=None) as pg:
        pg.execute("SET timezone TO 'UTC'")
        env['postgresql'] = pg.execute('SELECT version()').fetchone()[0]
        env['postgres_settings'] = dict(pg.execute("SELECT name,setting FROM pg_settings WHERE name IN ('shared_buffers','work_mem','effective_cache_size','random_page_cost','max_parallel_workers_per_gather','jit','TimeZone','fsync','synchronous_commit')").fetchall())
        env['postgres_setting_units'] = dict(pg.execute("SELECT name,unit FROM pg_settings WHERE name IN ('shared_buffers','work_mem','effective_cache_size')").fetchall())
        for size in ['small','large']:
            data, digest = save(size, a.seed, ROOT / 'data')
            assert data == __import__('generate').generate(size, a.seed)
            path = ROOT / 'data' / f'{size}.sqlite'
            if path.exists():
                path.unlink()
            sq = sqlite3.connect(path)
            sq.execute('PRAGMA foreign_keys=ON')
            metadata[size] = dict(counts={k:len(v) for k,v in data.items()}, sha256=digest,
                 delivered_fraction=sum(r[2]=='delivered' for r in data['parcels'])/len(data['parcels']),
                 selected_parcel=1, selected_parcel_events=sum(r[1]==1 for r in data['tracking_events']))
            assert metadata[size]['selected_parcel_events'] == 30
            env['sqlite_settings'] = {k:sq.execute('PRAGMA '+k).fetchall() for k in ['foreign_keys','journal_mode','synchronous','cache_size','page_size','temp_store','automatic_index']}
            baseline = {}
            for engine, conn in [('PostgreSQL',pg), ('SQLite',sq)]:
                load(conn, engine, data)
                validate_constraints(conn, engine)
                # Full table equality is checked outside all timings.
                for table in data:
                    actual = normalized(conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall())
                    assert actual == [tuple(row) for row in data[table]], (engine,table)
                for state in ['A','B']:
                    if state == 'B':
                        index_sql = re.sub(r'--[^\n]*', '', (ROOT / 'sql/indexes.sql').read_text())
                        for stmt in index_sql.split(';'):
                            if not re.search(r'CREATE INDEX',stmt):
                                continue
                            start = time.perf_counter()
                            conn.execute(stmt)
                            conn.commit()
                            ms = (time.perf_counter()-start)*1000
                            costs.append(dict(engine=engine,size=size,index=re.search(r'CREATE INDEX (\w+)',stmt)[1],ms=ms))
                        conn.execute('ANALYZE')
                        conn.commit()
                    for q, sql in qs.items():
                        cur = conn.cursor()
                        adapted = re.sub(r':(\w+)', r'%(\1)s',sql) if engine=='PostgreSQL' else sql
                        times = []
                        for rep in range(-2,7):
                            start = time.perf_counter()
                            cur.execute(adapted,params)
                            rows = cur.fetchall()
                            ms = (time.perf_counter()-start)*1000
                            if rep >= 0:
                                times.append(ms)
                                raw.append(dict(engine=engine,size=size,events=len(data['tracking_events']),state=state,query=q,repeat=rep+1,ms=ms,rows=len(rows)))
                        cur.close()
                        canon = normalized(rows,q=='Q2')
                        if q not in baseline:
                            baseline[q] = canon
                        assert canon == baseline[q], (size,engine,state,q)
                        assert canon, q
                        checksum = hashlib.sha256(json.dumps(canon,ensure_ascii=False).encode()).hexdigest()
                        checks.append(dict(engine=engine,size=size,state=state,query=q,rows=len(rows),sha256=checksum,equal=True))
                        summary.append(dict(engine=engine,size=size,events=len(data['tracking_events']),state=state,query=q,median_ms=statistics.median(times),min_ms=min(times),max_ms=max(times)))
                        if size == 'large':
                            prefix = 'EXPLAIN (ANALYZE, BUFFERS) ' if engine=='PostgreSQL' else 'EXPLAIN QUERY PLAN '
                            plan = execute(conn,engine,prefix+sql,params).fetchall()
                            (plans/f'{engine}_{state}_{q}.txt').write_text('\n'.join(' | '.join(map(str,row)) for row in plan),encoding='utf-8')
                        print(size,engine,state,q,round(statistics.median(times),3),flush=True)
                    conn.commit()
            sq.close()
    assert len(raw)==336 and len(summary)==48 and len(checks)==48
    csv_write(out/'raw.csv',raw)
    csv_write(out/'summary.csv',summary)
    csv_write(out/'index_build.csv',costs)
    write_json(out/'validation.json',checks)
    write_json(out/'datasets.json',metadata)
    write_json(out/'environment.json',env)
    print('SUCCESS: 336 measurements, 48 matching results, 24 plans.')

if __name__ == '__main__':
    main()
