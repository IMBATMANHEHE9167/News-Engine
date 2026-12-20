"""Counterfactual replay for B1. Consume saved judgments only. Print aggregate measurements."""
import csv
import json
import subprocess
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import combinations, product

import cases
import engine
import quality
from ml import embed
from v4_date_check import FIXTURE, by_report, distinct_dates, distinct_score

KEY = 'b85908a6d7a547c05ffc04ae3b4437b1bb1effe6'


def load(ref, name):
    return json.loads(subprocess.check_output(['git','show',f'{ref}:data/{name}.json']))


def targets(reference, original, events):
    index = by_report(events)
    joined = defaultdict(list)
    for row in distinct_dates(reference)[0]:
        members = {item['id'] for item in original[row['case_id']]['reports']}
        matches = set().union(*(index[k] for k in members))
        if len(matches) == 1:
            joined[matches.pop()].append((row['incident_date'],members))
    for pos, sides in joined.items():
        for (a,left),(b,right) in combinations(sides,2):
            if a == b:
                continue
            ids = {r['id'] for r in events[pos]['reports']}
            assert not left & right
            yield left & ids, right & ids


def membership(events):
    return {frozenset(r['id'] for r in event['reports']) for event in events}


def run():
    ref = subprocess.check_output(['git','rev-parse','origin/main'],text=True).strip()
    original = {r['id']:r for r in load(KEY,'events')}
    with FIXTURE.open(encoding='utf-8',newline='') as f:
        reference = list(csv.DictReader(f,delimiter='\t'))
    live, prior = load(ref,'pairs4'), load(KEY,'pairs4')
    published = load(ref,'events')
    groups = list(targets(reference, original, published))
    pairs = {cases.pair_key(a,b) for left,right in groups for a,b in product(left,right)}
    changes = {key for key in pairs if live.get(key)=='same' and prior.get(key) in (None,False)}
    assert changes and not changes.intersection(cases.REVIEWED_DISTINCT_PAIRS)
    rows = load(ref,'incidents')
    for row in rows:
        engine.apply_llm(row)
    categories = {c['id'] for c in engine.CATS}
    judged = [r for r in rows if r.get('c') in categories and not r.get('nx')]
    texts = []
    for row in judged:
        reading = engine.best_reading(row) or {}
        text = '. '.join(x for x in (reading.get('cl'),reading.get('s')) if x)
        texts.append(dict(id=row['id'],t=text or row['t']))
    vectors = embed(texts)
    assert vectors and len(vectors) == len(judged)
    print('::notice title=Trial scope::'+json.dumps(dict(snapshot=ref,groups=len(groups),links=len(changes))))
    base, queue = None, None
    for mode in ('live','prior negatives only','prior absent only','restore all six'):
        votes = live.copy()
        for key in changes:
            if prior.get(key) is False and mode in ('prior negatives only','restore all six'):
                votes[key] = False
            if key not in prior and mode in ('prior absent only','restore all six'):
                del votes[key]
        events, pending = cases.build(deepcopy(judged),vectors,votes)
        checks = quality.build(deepcopy(rows),events,votes,pending)
        current = membership(events)
        waiting = {p[0] for p in pending}
        if base is None:
            base, queue = current, waiting
        index = by_report(events)
        outcomes = Counter()
        for left,right in groups:
            a,b = ({i for k in side for i in index[k]} for side in (left,right))
            outcomes['fragmented' if len(a)!=1 or len(b)!=1 else 'joined' if a==b else 'separated'] += 1
        result = dict(counted=sum(not e.get('uv') and not e.get('orphan') for e in events),
                      followups=sum(not e.get('uv') and bool(e.get('orphan')) for e in events),
                      removed=len(base-current),added=len(current-base),outcomes=outcomes,
                      additional_pending=len(waiting-queue),passed=checks['passed'],tests=len(checks['tests']),
                      reference=distinct_score(reference,original,events),
                      published_difference=len(current.symmetric_difference(membership(published))))
        assert result['counted'] + result['followups'] == checks['detectors']['cases']
        print('::notice title=Link trial '+mode+'::'+json.dumps(result))


if __name__ == '__main__':
    run()
