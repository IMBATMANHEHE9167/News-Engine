"""Offline support for dates in the answer key. Emit only aggregate counts."""
import csv
import json
import subprocess
from collections import Counter, defaultdict
from datetime import datetime

from v4_date_check import FIXTURE, IST, by_report, distinct_dates, distinct_score


def support(event, records, day):
    models, feeds = set(), set()
    for report in event['reports']:
        row = records.get(report['id'], {})
        for field in ('L', 'L2', 'X'):
            form = row.get(field) or {}
            if (form.get('ok') is True and form.get('dc') is True
                    and form.get('dt') == day and form.get('m')):
                models.add(form['m'])
                if row.get('s'):
                    feeds.add(row['s'])
    return ('multiple models' if len(models) > 1 else 'one model' if models else 'no match',
            'multiple feeds' if len(feeds) > 1 else 'one or fewer feeds')


def alternatives(event, records, day):
    from datetime import date
    days = set()
    for report in event['reports']:
        row = records.get(report['id'], {})
        for field in ('L', 'L2', 'X'):
            form = row.get(field) or {}
            value = form.get('dt')
            if form.get('ok') is True and form.get('dc') is True and value and value != day:
                try:
                    days.add(date.fromisoformat(value).isoformat())
                except (ValueError, TypeError):
                    continue
    return days


def audit(expected, original, events, records):
    index = by_report(events)
    groups = defaultdict(Counter)
    totals = Counter()
    disagreements = Counter()
    for answer in distinct_dates(expected)[0]:
        hits = set().union(*(index[r['id']] for r in original[answer['case_id']]['reports']))
        if len(hits) != 1:
            continue
        event = events[hits.pop()]
        if not event.get('stated') or not event.get('d'):
            continue
        day = datetime.fromisoformat(event['d'].replace('Z', '+00:00')).astimezone(IST).date().isoformat()
        outcome = 'correct' if day == answer['incident_date'] else 'wrong'
        groups[', '.join(support(event, records, day))][outcome] += 1
        totals[outcome] += 1
        other = alternatives(event, records, day)
        if other:
            disagreements[outcome] += 1
            if answer['incident_date'] in other:
                disagreements['answer_present'] += 1
                if len(other) == 1:
                    disagreements['only_alternative_correct'] += 1
    score = distinct_score(expected, original, events)
    assert all(totals[k] == score[k] for k in ('correct', 'wrong'))
    return dict(score=score, support=groups, disagreements=disagreements)


def load(ref, name):
    return json.loads(subprocess.check_output(['git', 'show', f'{ref}:data/{name}.json']))


if __name__ == '__main__':
    event = dict(reports=[dict(id='a'), dict(id='b')])
    form = dict(ok=True, dc=True, dt='2026-12-19', m='one')
    rows = {'a': dict(s='first', L=form, L2=form), 'b': dict(s='second', L=dict(form, dc='false'))}
    assert support(event, rows, form['dt']) == ('one model', 'one or fewer feeds')
    rows['b']['X'] = dict(form, m='two')
    assert support(event, rows, form['dt']) == ('multiple models', 'multiple feeds')
    assert support(event, rows, '2026-12-18')[0] == 'no match'
    assert alternatives(event, rows, form['dt']) == set()
    rows['a']['L2'] = dict(form, dt='2026-12-18')
    rows['b']['L'] = dict(form, dt='2026-02-30')
    assert alternatives(event, rows, form['dt']) == {'2026-12-18'}
    key = 'b85908a6d7a547c05ffc04ae3b4437b1bb1effe6'
    original = {e['id']: e for e in load(key, 'events')}
    with FIXTURE.open(encoding='utf-8', newline='') as file:
        expected = list(csv.DictReader(file, delimiter='\t'))
    for label, ref in [('original', key), ('current', 'origin/main')]:
        records = {r['id']: r for r in load(ref, 'incidents')}
        result = audit(expected, original, load(ref, 'events'), records)
        sha = subprocess.check_output(['git', 'rev-parse', ref], text=True).strip()
        print(f'::notice title=B1 support {label}::{sha} ' + json.dumps(result))
