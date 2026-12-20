"""Read-only B1 comparison. Emit aggregate differences, never report content."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def replay(snapshot, *, use_vectors=True):
    import csv
    import v4_date_check as dates
    import cases
    import engine
    import quality
    from ml import embed

    def load(name):
        return json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/{name}.json']))

    rows = load('incidents')
    verdicts = load('pairs4')
    inputs = fingerprint([rows, verdicts])
    for row in rows:
        engine.apply_llm(row)
    categories = {item['id'] for item in engine.CATS}
    judged = [row for row in rows if row.get('c') in categories and not row.get('nx')]
    texts = []
    for row in judged:
        reading = engine.best_reading(row) or {}
        text = '. '.join(x for x in (reading.get('cl'), reading.get('s')) if x)
        texts.append(dict(id=row['id'], t=text or row['t']))
    vectors = embed(texts) if use_vectors else None
    if use_vectors and (not vectors or len(vectors) != len(judged)):
        raise RuntimeError('Incomplete meaning fingerprints')
    events, pending = cases.build(judged, vectors, verdicts)
    if os.environ.get('V4_COMPARE_EVENTS'):
        Path(os.environ['V4_COMPARE_EVENTS']).write_text(json.dumps(events))
    checks = quality.build(rows, events, verdicts, pending)
    original = json.loads(subprocess.check_output(
        ['git', 'show', 'b85908a6d7a547c05ffc04ae3b4437b1bb1effe6:data/events.json']))
    with dates.FIXTURE.open(encoding='utf-8', newline='') as source:
        expected = list(csv.DictReader(source, delimiter='\t'))
    original_index = {event['id']: event for event in original}
    scores = dates.counts(expected, original_index, events)
    distinct = dates.distinct_score(expected, original_index, events)
    offsets = dates.date_error_profile(expected, original_index, events)
    if sum(offsets.get(k, 0) for k in ('day_early', 'day_late', 'larger_gap')) != distinct['wrong']:
        raise ValueError('Date differences do not reconcile')
    distinct.update(offsets)
    if not expected or sum(sum(group.values()) for group in scores.values()) != len(expected):
        raise ValueError('Date answer key did not reconcile')
    outcomes = sorted((fingerprint(test['name']), test['ok']) for test in checks['tests'])
    groups = {}
    for event in events:
        key = fingerprint(sorted(row['id'] for row in event['reports']))
        if key in groups:
            raise ValueError('Repeated case membership')
        groups[key] = {field: fingerprint(event.get(field))
                       for field in ('c', 'a', 'd', 'stated', 'uv', 'orphan', 'o', 'p')}
    followups = sum(bool(event.get('orphan')) and not event.get('uv') for event in events)
    incidents = sum(not event.get('uv') and not event.get('orphan') for event in events)
    if incidents + followups != checks['detectors']['cases']:
        raise ValueError('Quality case total does not reconcile')
    return dict(inputs=inputs, groups=groups, tests=outcomes, reports=len(rows), dates=scores, distinct=distinct,
                pending=fingerprint(sorted(item[0] for item in pending)),
                counted=incidents, followups=followups, quality_cases=incidents + followups)


def field_changes(old, new):
    from collections import Counter
    changes = Counter()
    for key in old.keys() & new.keys():
        changes.update(field for field in old[key] if old[key][field] != new[key][field])
    return dict(changes)


def compare(before, after):
    if before['inputs'] != after['inputs'] or not before['tests']:
        raise ValueError('Missing checks or different inputs')
    old, new = before['groups'], after['groups']
    summary = dict(reports=before['reports'], counted=[before['counted'], after['counted']],
                   followups=[before['followups'], after['followups']],
                   quality_cases=[before['quality_cases'], after['quality_cases']],
                   passed=[sum(ok for _, ok in result['tests']) for result in (before, after)],
                   tests=[len(result['tests']) for result in (before, after)],
                   removed=len(old.keys() - new.keys()), added=len(new.keys() - old.keys()),
                   changed=sum(old[k] != new[k] for k in old.keys() & new.keys()),
                   fields=field_changes(old, new),
                   pending_changed=before['pending'] != after['pending'])
    print('::notice title=B1 comparison::' + json.dumps(summary))
    for label, result in [('live', before), ('test', after)]:
        totals = {key: sum(group[key] for group in result['dates'].values())
                  for key in ('correct', 'wrong', 'unknown', 'split', 'missing')}
        print(f'::notice title=B1 category date entries {label}::' + json.dumps(totals))
        print(f'::notice title=B1 distinct dates {label}::' + json.dumps(result['distinct']))
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as output:
        print('### Incident date answer key by category\n', file=output)
        print('| Bucket | Engine | Correct | Wrong | Unknown | Split | Missing |', file=output)
        print('|---|---|---:|---:|---:|---:|---:|', file=output)
        for bucket in sorted(before['dates']):
            for label, result in [('live', before), ('test', after)]:
                group = result['dates'][bucket]
                print(f'| {bucket} | {label} | {group["correct"]} | {group["wrong"]} | '
                      f'{group["unknown"]} | {group["split"]} | {group["missing"]} |', file=output)
    if os.environ.get('ARREST_DATE_TRIAL') == 'true':
        if (old.keys() != new.keys() or set(summary['fields']) - {'d', 'stated'}
                or before['pending'] != after['pending'] or before['tests'] != after['tests']
                or before['counted'] != after['counted'] or before['followups'] != after['followups']
                or after['distinct']['wrong'] > before['distinct']['wrong']
                or after['distinct']['correct'] < before['distinct']['correct']):
            raise ValueError('Unexpected change in arrest date trial')
        return
    if before != after:
        raise ValueError('B1 comparison changed, inspect before release')


if __name__ == '__main__':
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test':
        raise RuntimeError('Test branch only')
    if sys.argv[1] == 'variation':
        first, second = (json.loads(Path(path).read_text()) for path in sys.argv[2:])
        print('::notice title=B1 same engine variation::' +
              json.dumps(field_changes(first['groups'], second['groups'])))
    elif sys.argv[1] == 'compare':
        compare(*(json.loads(Path(path).read_text()) for path in sys.argv[2:]))
    else:
        Path(sys.argv[2]).write_text(json.dumps(replay(sys.argv[1], use_vectors='--no-vectors' not in sys.argv)))
