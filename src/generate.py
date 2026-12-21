"""Deterministic data generated once per size and reused by both loaders."""
import argparse
import hashlib
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

SIZES = {'small': (500, 2000, 10000), 'large': (5000, 20000, 100000)}

def generate(size, seed=2026):
    nc, np, ne = SIZES[size]
    r = random.Random(seed)
    customers = [(i, f'Customer {i:05d}') for i in range(1, nc + 1)]
    warehouses = [(i, f'Warehouse {i:02d}', f'City {i % 7 + 1}') for i in range(1, 21)]
    statuses = ['delivered'] * round(np * .82) + ['in_transit'] * round(np * .12)
    statuses += ['created'] * (np - len(statuses))
    r.shuffle(statuses)
    parcels = [(i, r.randint(1, nc), statuses[i-1], r.randint(50, 30000)) for i in range(1, np+1)]
    events = []
    base = datetime(2026, 1, 1)
    for i in range(1, ne + 1):
        # Parcel 1 has exactly 30 events; last 10% of parcels have none.
        pid = 1 if i <= 30 else 2 + int(r.random() ** 2 * (int(np * .9) - 1))
        wid = 1 + int(r.random() ** 2 * 20)
        kind = r.choices(['accepted', 'arrived', 'departed', 'delivered'], [1, 4, 4, 1])[0]
        stamp = (base + timedelta(seconds=r.randrange(30 * 86400))).strftime('%Y-%m-%d %H:%M:%S')
        events.append((i, pid, wid, kind, stamp))
    return dict(customers=customers, warehouses=warehouses, parcels=parcels, tracking_events=events)

def save(size, seed, directory):
    data = generate(size, seed)
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f'{size}.json').write_bytes(payload)
    return data, hashlib.sha256(payload).hexdigest()

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--size', choices=SIZES, required=True)
    p.add_argument('--seed', type=int, default=2026)
    p.add_argument('--out', type=Path, default=Path('data'))
    a = p.parse_args()
    _, digest = save(a.size, a.seed, a.out)
    print(digest)
