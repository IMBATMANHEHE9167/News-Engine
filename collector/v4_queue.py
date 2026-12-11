"""Build a text-free inventory from a single saved snapshot, with no provider calls."""
import json
import subprocess
from collections import Counter
from pathlib import Path


def inventory(snapshot):
    def load(name):
        return json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/{name}.json']))

    triage = load('triage')
    sources = {'incidents': load('incidents'), 'organised': load('ocreports'),
               'situations': load('sitreports'), 'history': triage['hist']}
    live = {row['id'] for row in triage['wait']}
    reports = {}
    versions = Counter()
    for name, rows in sources.items():
        for row in rows:
            rid = row['id']
            if not isinstance(rid, str) or not rid:
                raise ValueError('Empty report identifier')
            year = (row.get('d') or '')[:4]
            entry = reports.setdefault(rid, {'sources': {}, 'live_waiting': rid in live})
            entry['sources'][name] = {'year': year if year.isdigit() else 'unknown',
                                      'bucket': row.get('c') or row.get('k') or 'unclassified'}
            if name == 'incidents':
                version = (row.get('L') or {}).get('v')
                entry['reading_version'] = version
                versions[str(version)] += 1
    print('::notice title=Stored reading versions::' + json.dumps(versions))
    for name, rows in sources.items():
        years = Counter(entry['sources'][name]['year'] for entry in reports.values() if name in entry['sources'])
        print(f'::notice title=Queue {name}::{len(rows)} rows, {sum(years.values())} unique IDs, {dict(sorted(years.items()))}')
    shared = sum(len(entry['sources']) > 1 for entry in reports.values())
    print(f'::notice title=Queue total::{len(reports)} distinct IDs, {shared} shared across sources, '
          f'{sum(entry["live_waiting"] for entry in reports.values())} also awaiting live screening')
    return {'snapshot': snapshot, 'reports': reports}


if __name__ == '__main__':
    revision = subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip()
    result = inventory(revision)
    path = Path('archive-inventory.json')
    path.write_text(json.dumps(result, sort_keys=True), encoding='utf-8')
    if json.loads(path.read_text(encoding='utf-8')) != result:
        raise ValueError('Archive inventory failed round-trip validation')
    print(f'::notice title=Inventory verified::{revision}')
