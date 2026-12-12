"""Measure station-name coverage of dated newspaper evidence on a saved report snapshot."""
import csv
import json
import re
import subprocess
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import engine


def station_key(name):
    name = unicodedata.normalize('NFC', name).casefold()
    return re.sub(r'\s+(?:police station|पोलीस ठाणे|पोलिस ठाणे)$', '', ' '.join(name.split()))


def coverage(rows, evidence):
    counts = Counter()
    for row in rows:
        reading = engine.verdict(row)
        if not isinstance(reading, dict) or not reading.get('ok'):
            continue
        name = station_key(reading.get('ps') or '')
        if not name:
            counts['no station in settled reading'] += 1
            continue
        observations = evidence.get(name, [])
        if not observations:
            counts['no exact station match'] += 1
        elif len({item['force_as_reported'] for item in observations}) > 1:
            counts['different forces in dated evidence'] += 1
        else:
            counts['station name matches evidence'] += 1
    return counts


if __name__ == '__main__':
    evidence = defaultdict(list)
    path = Path(__file__).with_name('station_force_evidence.csv')
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for item in csv.DictReader(stream):
            date.fromisoformat(item['source_date'])
            if not item['source'].startswith(('https://', 'http://')) or not item['force_as_reported']:
                raise ValueError('Incomplete station evidence')
            evidence[station_key(item['station'])].append(item)
    assert 'bhosari' in evidence and 'bhosari midc' in evidence
    assert station_key(' Bhosari  MIDC Police Station ') == 'bhosari midc'
    assert station_key('Bhosari police chowki') not in evidence
    snapshot = '9367548c80ee6f0f30d9b967d260b2906c6b9d4a'
    rows = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json']))
    counts = coverage(rows, evidence)
    if not counts['station name matches evidence']:
        raise ValueError('No station evidence matched the saved readings')
    print(f'::notice title=Station evidence coverage::{len(evidence)} station names, {json.dumps(counts)}')
