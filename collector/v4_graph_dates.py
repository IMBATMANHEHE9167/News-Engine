"""Measure disagreement signals against the fixed B1 key. Emit only aggregate totals."""
import csv
import json
import subprocess
from collections import Counter, defaultdict

from v4_date_check import FIXTURE, by_report, distinct_dates, distinct_score
from v4_graph_preview import build, day, stations, link_evidence


def comparison_value(data, field):
    import engine
    value = data.get(field)
    if field == 'tm':
        return engine.reading_clock(data) or None
    if field == 'n':
        return value if type(value) is int and value >= 0 else None
    return value if value and value not in ('none_or_unknown', 'unknown') else None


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


def single_evidence(case, event, rows, target, outcome, totals):
    """One reported day can still come from a case with several reports."""
    from datetime import date
    dated, = [r for r in case['reports'] if r.get('reported')]
    selected = day(event['d']) if event.get('stated') and event.get('d') else None
    def count(name):
        totals[name][outcome] += 1
    count('one source' if len(case['reports']) == 1 else 'multiple sources')
    count('chosen from single claim' if selected == dated['reported'] else 'other or missing')
    if selected == dated['published']:
        count('publication day selected')
    if dated.get('date_accepted'):
        count('accepted claim')
    if selected and abs((date.fromisoformat(selected)-date.fromisoformat(target)).days) == 1:
        count('one day error')
    proposals = defaultdict(set)
    joint = set()
    other_reports = set()
    same_report = set()
    for report in case['reports']:
        row = rows[report['id']]
        local = set()
        for field in ('L', 'L2', 'X'):
            reading = row.get(field) or {}
            value = reading.get('dt')
            if reading.get('ok') is not True or not value or value == selected:
                continue
            try:
                if date.fromisoformat(value).isoformat() != value or value > report['published']:
                    continue
            except (ValueError, TypeError):
                continue
            proposals['certain reader' if reading.get('dc') is True else 'uncertain reader'].add(value)
            if reading.get('dc') is True:
                local.add(value)
                (same_report if report['id'] == dated['id'] else other_reports).add(value)
        rules = row.get('R0') or {}
        if rules.get('ip') and rules.get('i') and rules['i'] != selected:
            proposals['explicit rules'].add(rules['i'])
            if rules['i'] in local:
                joint.add(rules['i'])
    if selected:
        for label, values in [('same source',same_report), ('another source',other_reports),
                              ('same source reader and rules agree',joint)]:
            if len(values) == 1:
                count(label + ' unique alternative')
                if target in values:
                    count(label + ' could repair')
        if len(joint) == 1 and selected == dated['published']:
            count('agreement against publication day')
            if target in joint:
                count('agreement against publication day could repair')
    for label, values in proposals.items():
        count(label + ' differs')
        if values == {target}:
            count(label + ' uniquely matches reference')
    if not proposals:
        count('no alternative')


def publication_probe(events, cases, rows, targets, hits):
    """Select without the answer key, then score and separate out-of-sample cases."""
    import engine
    from datetime import date
    minimum = engine.R['llm'].get('valid_from', engine.R['llm']['version'])
    counts = defaultdict(Counter)
    for pos, (event, case) in enumerate(zip(events, cases, strict=True)):
        dated = [r for r in case['reports'] if r.get('reported')]
        if len(dated) != 1 or not event.get('stated') or not event.get('d'):
            continue
        chosen = day(event['d'])
        if chosen != dated[0]['published']:
            continue
        proposals = defaultdict(set)
        for report in case['reports']:
            row = rows[report['id']]
            rules = row.get('R0') or {}
            other = rules.get('i')
            if not rules.get('ip') or not other or not engine.valid_day(other) or other == chosen:
                continue
            gap = (date.fromisoformat(report['published']) - date.fromisoformat(other)).days
            if gap < 0:
                continue
            for field in ('L','L2','X'):
                reading = row.get(field) or {}
                if reading.get('ok') is not True or reading.get('dc') is not True or reading.get('dt') != other:
                    continue
                checks = {
                    'different report': report['id'] != dated[0]['id'],
                    'not accepted': not dated[0].get('date_accepted') or dated[0]['reported'] != chosen,
                    'not counted': case['status'] != 'counted' or row.get('nx') or row.get('uv'),
                    'old reading': (reading.get('v') or 0) < minimum,
                    'category mismatch': engine.fam(reading.get('c')) != engine.fam(row.get('c')),
                    'outside window': gap > 60 and row.get('k') != 'f',
                    'footage': gap == 0 and not engine.reading_clock(reading) and engine.FOOTAGE_UPDATE.search(row['t']),
                }
                proposals[other].add(tuple(k for k,v in checks.items() if v))
        if len(proposals) != 1:
            continue
        candidate, alternatives = next(iter(proposals.items()))
        outcome = ('unscored' if not hits.get(pos) else 'shared' if len(hits[pos]) != 1 else
                   'would fix' if candidate in targets[pos] else 'would break' if chosen in targets[pos] else 'still wrong')
        counts['all'][outcome] += 1
        if () in alternatives:
            counts['eligible'][outcome] += 1
        else:
            for reason in set().union(*alternatives):
                counts[reason][outcome] += 1
    print('::notice title=Publication alternate guards::'+json.dumps(counts))


def conflict_summary(cases, hits, targets):
    """Separate reference coverage from agreement about report identity."""
    counts = defaultdict(Counter)
    for pos, case in enumerate(cases):
        if not case.get('link_status', '').endswith('disagreement'):
            continue
        group = counts[case['status'] + ' ' + case['link_status']]
        group['cases'] += 1
        outcomes = hits.get(pos, [])
        label = ('unscored' if not outcomes else outcomes[0] if len(outcomes) == 1
                 else 'shared different dates' if len(targets[pos]) > 1 else 'shared same date')
        group[label] += 1
        neighbors = defaultdict(set)
        for edge in case['links']:
            if edge['same']:
                neighbors[edge['left']].add(edge['right'])
                neighbors[edge['right']].add(edge['left'])
        conflicts = [edge for edge in case['links'] if not edge['same']]
        assert conflicts
        bridged = sum(bool(neighbors[e['left']] & neighbors[e['right']]) for e in conflicts)
        group['opposing pairs'] += len(conflicts)
        group['pairs with common match'] += bridged
        if bridged == len(conflicts):
            group['all conflicts have common match'] += 1
        if case.get('date_dispute') == 'accepted_dates':
            group['accepted dates ' + label] += 1
    return counts


def audit(expected, original, events, cases, rows=None):
    assert len(cases) == len(events)
    index = by_report(events)
    totals, hits = Counter(), defaultdict(list)
    targets = defaultdict(set)
    groups, disagreements = defaultdict(Counter), defaultdict(Counter)
    signals = defaultdict(Counter)
    single = defaultdict(Counter)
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
        group = stage_group(case['reports'])
        groups[group][outcome] += 1
        if group == 'single report' and rows is not None:
            target, = targets[pos]
            single_evidence(case, events[pos], rows, target, outcome, single)
        for field in case['differences']:
            signals[field][outcome] += 1
        if 'reported' in case['differences']:
            disagreements[case['status']][outcome] += 1
            signals[case['date_dispute']][outcome] += 1
    assert signals['accepted_dates'] + signals['unconfirmed_dates'] == signals['reported']
    if rows is not None:
        print('::notice title=Conflicting pair references::'+json.dumps(conflict_summary(cases, hits, targets)))
        publication_probe(events, cases, rows, targets, hits)
        assert single['one source'] + single['multiple sources'] == groups['single report']
        print('::notice title=Single date evidence::'+json.dumps(single))
    collisions = sum(len(v) for v in hits.values() if len(v)>1)
    for outcome in ('correct','wrong','unknown'):
        assert sum(v[outcome] for v in shared.values()) + sum(v[outcome] for v in groups.values()) == totals[outcome]
    assert sum(sum(v.values()) for v in groups.values()) + collisions + totals['missing'] + totals['split'] == baseline['scored']
    return dict(reference=totals, shared_target_excluded=collisions, shared_targets=shared, matched_cases=len(hits),
                by_stage=groups, date_disputes=disagreements, overlapping_signals=signals)


def vote(value):
    if value is True:
        return 'fast same'
    if value is False:
        return 'fast different'
    return {'same':'expert same','diff':'expert different',None:'absent'}.get(value,'other')


def shared_profiles(expected, original, cases, verdicts, previous, rows):
    """Count links between historical groups, without exposing their identifiers or text."""
    from datetime import date
    from itertools import combinations, product
    import engine
    index = by_report(cases)
    groups = defaultdict(list)
    for row in distinct_dates(expected)[0]:
        keys = {r['id'] for r in original[row['case_id']]['reports']}
        positions = set().union(*(index[k] for k in keys))
        if len(positions) == 1:
            groups[positions.pop()].append((row['incident_date'],keys))
    result = []
    for pos, entries in groups.items():
        reports = {r['id']:r for r in cases[pos]['reports']}
        for (d1,k1),(d2,k2) in combinations(sorted(entries,key=lambda entry:entry[0]),2):
            if d1 == d2:
                continue
            left, right = k1 & reports.keys(), k2 & reports.keys()
            if left & right:
                raise ValueError('Historical groups shared report IDs')
            extra = set(reports) - left - right
            def link(a,b):
                v = verdicts.get('|'.join(sorted((a,b))))
                return 'same' if engine.same(v) else 'different' if v in (False,'diff') else 'unknown'
            def fields(keys, field):
                return {reports[k][field] for k in keys if reports[k].get(field)}
            def side(keys, own, other):
                dates = Counter(reports[k].get('reported') for k in keys)
                return dict(size=len(keys),own=dates[own],other=dates[other],unknown=dates[None],
                            stages=Counter(reports[k].get('stage','unknown') for k in keys))
            bridges = sum(all(any(link(k,r)=='same' for r in keys) for keys in (left,right)) for k in extra)
            links = Counter(link(a,b) for a,b in product(left,right))
            transitions = Counter()
            for a,b in product(left,right):
                key = '|'.join(sorted((a,b)))
                before, after = vote(previous.get(key)), vote(verdicts.get(key))
                if before != 'absent' or after != 'absent':
                    transitions[before+' to '+after] += 1
            assert sum(links.values()) == len(left)*len(right)
            overlap = {}
            for field in ('station','period','published','stage'):
                a,b = fields(left,field),fields(right,field)
                overlap[field] = 'unknown' if not a or not b else 'shared' if a&b else 'disjoint'
            def values(keys, field, *, raw=False):
                found = set()
                for k in keys:
                    data = rows[k] if raw else engine.best_reading(rows[k]) or {}
                    value = comparison_value(data, field)
                    if value is not None:
                        found.add(value)
                return found
            for field in ('c','s','a','w','tm','va','n','o'):
                a,b = (values(keys,field,raw=field in ('c','s','a')) for keys in (left,right))
                overlap[field] = 'unknown' if not a or not b else 'shared' if a&b else 'disjoint'
            for field in ('vn','an'):
                a,b = ([name for k in keys for name in (engine.best_reading(rows[k]) or {}).get(field,[]) if len(name)>=2]
                       for keys in (left,right))
                overlap[field] = 'unknown' if not a or not b else 'shared' if engine.names_meet(a,b,set()) else 'disjoint'
            categories = sorted({rows[k]['c'] for k in left | right if rows[k].get('c') in {c['id'] for c in engine.CATS}})
            result.append(dict(gap=(date.fromisoformat(d2)-date.fromisoformat(d1)).days,
                               earlier=side(left,d1,d2),later=side(right,d2,d1),extras=len(extra),
                               links=links,bridges=bridges,overlap=overlap,votes=transitions,categories=categories))
    return result


def main():
    assert comparison_value({'n':0}, 'n') == 0
    assert comparison_value({'tm':'00:00'}, 'tm') == '00:00'
    for bad in (-1, True, '2', [], 1.5, None):
        assert comparison_value({'n':bad}, 'n') is None
    assert comparison_value({'tm':'10:75'}, 'tm') is None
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
    rows = load(rev,'incidents')
    cases = build(events,rows,load(rev,'meta'),stations())
    votes = load(rev,'pairs4')
    link_evidence(cases, rows, votes)
    sample = [dict(status='counted',category='theft',reports=[dict(id=k) for k in 'abc'])]
    link_evidence(sample, [], {'a|b':'diff','a|c':True,'b|c':'same'})
    test = conflict_summary(sample, {0:['wrong','correct']}, {0:{'x','y'}})['counted expert disagreement']
    assert test['shared different dates'] == test['all conflicts have common match'] == 1
    link_evidence(sample, [], {'a|b':False,'b|c':'same'})
    test = conflict_summary(sample, {}, {})['counted first review disagreement']
    assert test['unscored'] == 1 and not test['pairs with common match']
    print('::notice title=Graph reference audit::'+rev+' '+json.dumps(
        audit(expected, original, events, cases, {r['id']:r for r in rows})))
    assert [vote(x) for x in (True, False, 'same','diff',None)] == [
        'fast same','fast different','expert same','expert different','absent']
    previous = load(key,'pairs4')
    profiles = shared_profiles(expected, original, cases, votes,previous,{r['id']:r for r in rows})
    print('::notice title=Shared case evidence::'+json.dumps(profiles))


if __name__ == '__main__':
    main()
