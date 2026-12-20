"""Offline support for dates in the answer key. Emit only aggregate counts."""
import csv
import hashlib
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


def date_votes(event, records, fields=('L', 'L2', 'X')):
    from datetime import date
    reports = defaultdict(set)
    feeds = defaultdict(set)
    for report in event['reports']:
        row = records.get(report['id'], {})
        for field in fields:
            form = row.get(field) or {}
            value = form.get('dt')
            if form.get('ok') is True and form.get('dc') is True and value:
                try:
                    value = date.fromisoformat(value).isoformat()
                except (ValueError, TypeError):
                    continue
                reports[report['id']].add(value)
                if row.get('s'):
                    feeds[row['s']].add(value)
    return reports, feeds


def expert_choice(event, records, day):
    reports, _ = date_votes(event, records)
    experts, _ = date_votes(event, records, ('X',))
    if len(reports) == 1 and experts:
        return next(iter(next(iter(experts.values()))))
    return day


def dispute(event, records, day):
    reports, feeds = date_votes(event, records)
    days = set().union(*reports.values())
    within = any(len(values) > 1 for values in reports.values())
    across = len(reports) > 1 and len(days) > 1
    kind = 'both' if within and across else 'within' if within else 'across' if across else 'unmatched'
    votes = Counter(next(iter(values)) for values in feeds.values() if len(values) == 1)
    # Count each feed once. A split feed abstains. Require an absolute majority
    # of all feeds with dated readings, including those that abstained.
    choice = next((d for d, n in votes.items() if n >= 2 and n * 2 > len(feeds)), day)
    return days - {day}, kind, choice


def audit(expected, original, events, records):
    index = by_report(events)
    groups = defaultdict(Counter)
    totals = Counter()
    disagreements = Counter()
    conflicts = defaultdict(Counter)
    trial = defaultdict(Counter)
    expert = defaultdict(Counter)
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
        other, kind, choice = dispute(event, records, day)
        if other:
            conflicts[kind][outcome] += 1
            partition = hashlib.sha256(event['id'].encode()).digest()[0] % 2
            if kind == 'within':
                selected = expert_choice(event, records, day)
                result = ('same' if selected == day else 'gain' if selected == answer['incident_date']
                          else 'loss' if outcome == 'correct' else 'still_wrong')
                expert[partition][result] += 1
            group = trial[partition]
            group['disputed'] += 1
            if choice != day:
                group['gain' if choice == answer['incident_date'] else
                      'loss' if outcome == 'correct' else 'still_wrong'] += 1
            disagreements[outcome] += 1
            if answer['incident_date'] in other:
                disagreements['answer_present'] += 1
                if len(other) == 1:
                    disagreements['only_alternative_correct'] += 1
    score = distinct_score(expected, original, events)
    assert all(totals[k] == score[k] for k in ('correct', 'wrong'))
    return dict(score=score, support=groups, disagreements=disagreements,
                conflicts=conflicts, feed_trial=trial, expert_trial=expert)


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
    assert dispute(event, rows, form['dt'])[0] == set()
    rows['a']['L2'] = dict(form, dt='2026-12-18')
    rows['b']['L'] = dict(form, dt='2026-02-30')
    assert dispute(event, rows, form['dt']) == ({'2026-12-18'}, 'both', form['dt'])
    assert dispute(dict(reports=[dict(id='a')]), rows, form['dt'])[1] == 'within'
    assert expert_choice(event, rows, '2026-12-18') == '2026-12-18'
    assert expert_choice(dict(reports=[dict(id='b')]), rows, '2026-12-18') == form['dt']
    assert expert_choice(dict(reports=[dict(id='a')]), rows, form['dt']) == form['dt']
    rows['a']['L'] = rows['a']['L2']
    assert dispute(event, rows, form['dt']) == ({'2026-12-18'}, 'across', form['dt'])
    event['reports'].append(dict(id='c'))
    rows['c'] = dict(s='first', L=rows['a']['L'])
    assert dispute(event, rows, form['dt'])[2] == form['dt']
    rows['c']['s'] = 'third'
    assert dispute(event, rows, form['dt'])[2] == '2026-12-18'
    key = 'b85908a6d7a547c05ffc04ae3b4437b1bb1effe6'
    original = {e['id']: e for e in load(key, 'events')}
    with FIXTURE.open(encoding='utf-8', newline='') as file:
        expected = list(csv.DictReader(file, delimiter='\t'))
    for label, ref in [('original', key), ('current', 'origin/main')]:
        records = {r['id']: r for r in load(ref, 'incidents')}
        result = audit(expected, original, load(ref, 'events'), records)
        sha = subprocess.check_output(['git', 'rev-parse', ref], text=True).strip()
        print(f'::notice title=B1 support {label}::{sha} ' + json.dumps(result))
