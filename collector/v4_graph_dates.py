"""Measure disagreement signals against the fixed B1 key. Emit only aggregate totals."""
import csv
import json
import subprocess
from collections import Counter, defaultdict

from v4_date_check import FIXTURE, by_report, distinct_dates, distinct_score
from v4_graph_preview import build, day, stations


def stage_group(reports):
    dated = [r for r in reports if r.get('reported')]
    if len({r['reported'] for r in dated}) < 2:
        return 'no date' if not dated else 'single report' if len(dated) == 1 else 'agreement'
    stages = defaultdict(set)
    for row in dated:
        if not row.get('stage'):
            return 'unknown stage'
        stages[row['stage']].add(row['reported'])
    if len(stages) == 1:
        return 'same stage'
    return 'within and across' if any(len(v)>1 for v in stages.values()) else 'across only'


def audit(expected, original, events, cases):
    assert len(cases) == len(events)
    index = by_report(events)
    totals, hits = Counter(), defaultdict(list)
    targets = defaultdict(set)
    groups, disagreements = defaultdict(Counter), defaultdict(Counter)
    signals = defaultdict(Counter)
    for item in distinct_dates(expected)[0]:
        matches = set().union(*(index[r['id']] for r in original[item['case_id']]['reports']))
        if len(matches) != 1:
            totals['split' if matches else 'missing'] += 1
            continue
        pos, = matches
        event, case = events[pos], cases[pos]
        assert event['id'] == case['id']
        chosen = day(event['d']) if event.get('stated') and event.get('d') else None
        outcome = 'unknown' if not chosen else 'correct' if chosen == item['incident_date'] else 'wrong'
        totals[outcome] += 1
        hits[pos].append(outcome)
        targets[pos].add(item['incident_date'])
    shared = defaultdict(Counter)
    for pos, outcomes in hits.items():
        if len(outcomes) < 2:
            continue
        group = 'different reference dates' if len(targets[pos]) > 1 else 'same reference date'
        shared[group]['cases'] += 1
        shared[group]['minimum unresolved references'] += len(targets[pos])-1
        shared[group].update(outcomes)
        for signal in cases[pos]['differences']:
            shared[group]['different '+signal] += 1
    baseline = distinct_score(expected, original, events)
    assert all(totals[k] == baseline[k] for k in ('correct','wrong','unknown','split','missing'))
    for pos, outcomes in hits.items():
        if len(outcomes) != 1:
            continue
        case = cases[pos]
        outcome, = outcomes
        groups[stage_group(case['reports'])][outcome] += 1
        for field in case['differences']:
            signals[field][outcome] += 1
        if 'reported' in case['differences']:
            disagreements[case['status']][outcome] += 1
    collisions = sum(len(v) for v in hits.values() if len(v)>1)
    for outcome in ('correct','wrong','unknown'):
        assert sum(v[outcome] for v in shared.values()) + sum(v[outcome] for v in groups.values()) == totals[outcome]
    assert sum(sum(v.values()) for v in groups.values()) + collisions + totals['missing'] + totals['split'] == baseline['scored']
    return dict(reference=totals, shared_target_excluded=collisions, shared_targets=shared, matched_cases=len(hits),
                by_stage=groups, date_disputes=disagreements, overlapping_signals=signals)


def main():
    a = dict(reported='2026-12-01',stage='new_incident')
    b = dict(reported='2026-12-02',stage='arrest')
    assert stage_group([a,{}]) == 'single report'
    assert stage_group([a,dict(a,stage='arrest')]) == 'agreement'
    assert stage_group([a,b]) == 'across only'
    assert stage_group([a,b,dict(a,stage='arrest')]) == 'within and across'
    assert stage_group([a,dict(b,stage='new_incident')]) == 'same stage'
    assert stage_group([a,dict(b,stage=None)]) == 'unknown stage'
    old = {k:dict(reports=[dict(id=k)]) for k in ('a','b','c','d')}
    new = [dict(id='one',d='2026-12-01T06:30:00Z',stated=True,reports=[dict(id=k) for k in old])]
    example = [dict(case_id=k,incident_date='2026-12-0'+n,bucket='all') for k,n in zip(old,'1123')]
    result = audit(example,old,new,[dict(id='one',differences=['reported'])])
    assert not result['by_stage'] and result['shared_target_excluded'] == 4
    assert result['shared_targets']['different reference dates'] == dict(
        cases=1,correct=2,wrong=2,**{'minimum unresolved references':2,'different reported':1})
    key = 'b85908a6d7a547c05ffc04ae3b4437b1bb1effe6'
    def load(ref, name):
        return json.loads(subprocess.check_output(['git','show',ref+':data/'+name+'.json']))
    original = {e['id']:e for e in load(key,'events')}
    with FIXTURE.open(encoding='utf-8',newline='') as stream:
        expected = list(csv.DictReader(stream,delimiter='\t'))
    rev = subprocess.check_output(['git','rev-parse','origin/main'],text=True).strip()
    events = load(rev,'events')
    cases = build(events,load(rev,'incidents'),load(rev,'meta'),stations())
    print('::notice title=Graph reference audit::'+rev+' '+json.dumps(audit(expected, original, events, cases)))


if __name__ == '__main__':
    main()
