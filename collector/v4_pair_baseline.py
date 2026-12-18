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


def replay(snapshot):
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
    vectors = embed(texts)
    if not vectors or len(vectors) != len(judged):
        raise RuntimeError('Incomplete meaning fingerprints')
    events, pending = cases.build(judged, vectors, verdicts)
    checks = quality.build(rows, events, verdicts, pending)
    outcomes = sorted((fingerprint(test['name']), test['ok']) for test in checks['tests'])
    groups = {}
    for event in events:
        key = fingerprint(sorted(row['id'] for row in event['reports']))
        if key in groups:
            raise ValueError('Repeated case membership')
        groups[key] = fingerprint([event.get(field) for field in ('c', 'a', 'd', 'uv', 'orphan', 'o', 'p')])
    return dict(inputs=inputs, groups=groups, tests=outcomes, reports=len(rows),
                pending=fingerprint(sorted(item[0] for item in pending)),
                counted=sum(not event.get('uv') and not event.get('orphan') for event in events))


def compare(before, after):
    if before['inputs'] != after['inputs'] or not before['tests']:
        raise ValueError('Missing checks or different inputs')
    old, new = before['groups'], after['groups']
    summary = dict(reports=before['reports'], counted=[before['counted'], after['counted']],
                   passed=[sum(ok for _, ok in result['tests']) for result in (before, after)],
                   tests=[len(result['tests']) for result in (before, after)],
                   removed=len(old.keys() - new.keys()), added=len(new.keys() - old.keys()),
                   changed=sum(old[k] != new[k] for k in old.keys() & new.keys()),
                   pending_changed=before['pending'] != after['pending'])
    print('::notice title=B1 comparison::' + json.dumps(summary))
    if before != after:
        raise ValueError('B1 comparison changed, inspect before release')


if __name__ == '__main__':
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test':
        raise RuntimeError('Test branch only')
    if sys.argv[1] == 'compare':
        compare(*(json.loads(Path(path).read_text()) for path in sys.argv[2:]))
    else:
        Path(sys.argv[2]).write_text(json.dumps(replay(sys.argv[1])))
