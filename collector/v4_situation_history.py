"""Reconstruct the latest saved state per Situations ID, including rows no longer retained."""
import csv
import json
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone


def compact(row, kinds):
    kind = row.get('k')
    category = kind if kind in kinds else 'unclassified'
    stamp = datetime.fromisoformat(row['d'].replace('Z','+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Situations publication date has no time zone')
    year = str(stamp.astimezone(timezone(timedelta(hours=5,minutes=30))).year)
    reading = row.get('S')
    status = ('excluded' if row.get('nx') else 'accepted reading' if isinstance(reading,dict)
              and reading.get('ok') is True else 'other reading' if reading else 'no saved reading')
    return dict(year=year, bucket=category, status=status)


def historical_rows(lines, kinds):
    # Git emits newest diffs first. Accept only complete JSON rows, never log any row content.
    latest, versions = {}, Counter()
    changes = set()
    for line in lines:
        if not line.startswith(b'+') or line.startswith(b'+++ '):
            continue
        raw = line[1:].strip().rstrip(b',')
        if raw in (b'',b'[',b']',b'[]'):
            continue
        decoded = json.loads(raw)
        for row in decoded if isinstance(decoded,list) else [decoded]:
            key = row['id']
            if not isinstance(key,str) or not key:
                raise ValueError('Invalid historical Situations ID')
            saved = compact(row,kinds)
            versions[key] += 1
            if latest.setdefault(key,saved) != saved:
                changes.add(key)
    return latest, versions, changes


def checks():
    def line(**updates):
        row = dict(id='a', d='2025-12-31T19:00:00Z', k='strike', t='private', S={'ok':True})
        return b'+' + json.dumps(row | updates).encode() + b','
    latest, versions, changes = historical_rows(
        [b'+++ b/data/sitreports.json',line(nx=1),line(),line(id='b',k='private',S=None),b'-{}'],{'strike'})
    assert versions == {'a':2,'b':1} and changes == {'a'}
    assert latest['a'] == dict(year='2026',bucket='strike',status='excluded')
    assert latest['b']['status']=='no saved reading' and 'private' not in json.dumps(latest)


def extend(ref, entries, kinds, out):
    checks()
    command = ['git','log','--first-parent','--no-renames','--format=','-U0',ref,'--','data/sitreports.json']
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        latest, versions, changes = historical_rows(process.stdout,kinds)
        if process.wait():
            raise RuntimeError('Situations history unavailable')
    active = {k for k,v in entries.items() if 'situations' in v['sources']}
    current = json.loads(subprocess.check_output(['git','show',ref+':data/sitreports.json']))
    assert len(active) == len(current) and active <= latest.keys()
    assert all(compact(row,kinds)==latest[row['id']] for row in current)
    table = Counter()
    shared = 0
    for key, state in latest.items():
        retained = key in active
        if not retained:
            shared += key in entries
            entries.setdefault(key,{'sources':{}})['sources']['past_situations'] = state
        table[state['year'],state['bucket'],'current' if retained else 'archived',state['status']] += 1
    assert sum(table.values())==len(latest)
    with (out / 'situations-history.csv').open('w', newline='',encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['publication_year_ist','last_saved_category','retention','last_saved_reading','reports'])
        writer.writerows([*k,n] for k,n in sorted(table.items()))
    return dict(current=len(active), archived=len(latest)-len(active), distinct=len(latest),
                already_in_other_sources=shared, changed_state=len(changes), additions=sum(versions.values()))
