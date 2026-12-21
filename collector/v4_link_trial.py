"""Counterfactual replay for B1. Consume saved judgments only. Print aggregate measurements."""
import csv
import json
import os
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


def publication_changes(events, records):
    """Select from baseline evidence only, before consulting any reference answers."""
    from datetime import date
    minimum = engine.R['llm'].get('valid_from', engine.R['llm']['version'])
    changes = {}
    for event in events:
        if event.get('uv') or event.get('orphan') or not event.get('stated') or event['c'] == 'missing_person':
            continue
        dated = []
        for report in event['reports']:
            row = records[report['id']]
            chosen = engine.verdict(row)
            if (row.get('uv') or row.get('nx') or row.get('c') == 'missing_person'
                    or not isinstance(chosen, dict) or chosen.get('ok') is not True or chosen.get('dc') is not True):
                continue
            stamp = engine.valid_day(chosen.get('dt'))
            pub = engine.day_str(engine.day_of(report['d']))
            if stamp and stamp <= pub:
                dated.append((row, stamp, pub))
        if len(dated) != 1:
            continue
        row, stamp, pub = dated[0]
        if not row.get('ip') or not stamp == pub == row.get('i') == engine.day_str(engine.day_of(event['d'])):
            continue
        rules = row.get('R0') or {}
        alternate = engine.valid_day(rules.get('i'))
        if not rules.get('ip') or not alternate or alternate >= pub:
            continue
        gap = (date.fromisoformat(pub) - date.fromisoformat(alternate)).days
        if gap > 60 and row.get('k') != 'f':
            continue
        for key in ('L','L2','X'):
            form = row.get(key) or {}
            if (form.get('ok') is True and form.get('dc') is True and form.get('dt') == alternate
                    and (form.get('v') or 0) >= minimum and engine.fam(form.get('c')) == engine.fam(row['c'])):
                assert row['id'] not in changes
                changes[row['id']] = alternate
                break
    return changes


def trial_builder(mode):
    """Change only the join veto, preserving votes and review priorities."""
    from pathlib import Path
    import importlib.util
    source = Path(cases.__file__).read_text(encoding='utf-8')
    anchor = '        inside = {ids[m] for m in members[ri]}\n'
    assert source.count(anchor) == 1
    veto = {
        'expert veto': 'hard',
        'first veto': 'soft',
        'unbridged first veto': 'soft',
    }[mode]
    added = f'''        for m in members[rj]:
            for other in {veto}.get(ids[m], set()) & inside:
'''
    if mode == 'unbridged first veto':
        added += '''                if any(E.same(verdicts.get(pair_key(ids[m], ids[k]))) and
                       E.same(verdicts.get(pair_key(other, ids[k])))
                       for k in members[ri] + members[rj] if ids[k] not in (ids[m], other)):
                    continue
'''
    added += '                return False\n'
    path = Path(os.environ['RUNNER_TEMP']) / (mode.replace(' ', '_') + '.py')
    path.write_text(source.replace(anchor, anchor + added), encoding='utf-8')
    spec = importlib.util.spec_from_file_location(path.stem, path)
    trial = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trial)
    return trial.build


def evidence(key, records, prior):
    """Compare only presence and agreement. Never print identifying values."""
    from datetime import date
    pair = [records[rid] for rid in key.split('|')]
    result = {'previous': 'different' if prior.get(key) is False else 'absent'}
    if any(row.get('uv') or row.get('nx') or row.get('c') == 'missing_person' for row in pair):
        return dict(result, withheld=True)
    readings = [engine.best_reading(row) or {} for row in pair]
    for field in ('c','a','stage','pd','tm','w','n','o'):
        sources = pair if field in ('c','a','stage') else readings
        a,b = [engine.reading_clock(r) if field == 'tm' else r.get(field) for r in sources]
        if any(v in (None,'','none_or_unknown','unknown') or
               (field == 'n' and (type(v) is not int or v < 0)) for v in (a,b)):
            continue
        result[field] = 'same' if a == b else 'different'
    if all(r.get('ip') and engine.valid_day(r.get('i')) for r in pair):
        a,b = (date.fromisoformat(r['i']) for r in pair)
        result['accepted_gap'] = abs((a-b).days)
        result['rules_support'] = sum(bool((r.get('R0') or {}).get('ip')) and
                                      r['R0'].get('i') == r['i'] for r in pair)
    return result


def dated_links(rows, votes):
    """Select from all expert matches using the current evidence only."""
    eligible = {}
    for row in rows:
        if (row.get('stage') != 'new_incident' or row.get('nx') or row.get('uv')
                or row.get('c') == 'missing_person' or not row.get('ip')):
            continue
        stamp = engine.valid_day(row.get('i'))
        rules = row.get('R0') or {}
        reader = engine.verdict(row)
        if (stamp and rules.get('ip') and rules.get('i') == stamp
                and isinstance(reader, dict) and reader.get('ok') is True
                and reader.get('dc') is True and reader.get('dt') == stamp):
            eligible[row['id']] = stamp
    result = set()
    for key, vote in votes.items():
        if vote != 'same' or key in cases.REVIEWED_DISTINCT_PAIRS:
            continue
        a,b = key.split('|')
        if a in eligible and b in eligible and eligible[a] != eligible[b]:
            result.add(key)
    return result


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
    dates_only = os.getenv('PUBLICATION_TRIAL') == 'true'
    modes = ('live','publication alternative') if dates_only else ('live','prior negatives only','prior absent only','restore all six')
    conflict = os.getenv('CONFLICT_TRIAL') == 'true'
    individual = os.getenv('SINGLE_LINK_TRIAL') == 'true'
    dated = os.getenv('DATED_LINK_TRIAL') == 'true'
    if dated:
        assert not individual and not conflict and not dates_only
        selected_links = dated_links(rows, live)
        modes = ('live', 'dated matches', 'outside discovery')
    if individual:
        assert not conflict and not dates_only
        records = {r['id']:r for r in rows}
        labels = {f'pair {n}':key for n,key in enumerate(sorted(changes),1)}
        modes = ('live', *labels)
    if conflict:
        assert not dates_only
        modes = ('live','expert veto','first veto','unbridged first veto')
    for mode in modes:
        votes = live.copy()
        if dated and mode != 'live':
            modified = selected_links if mode == 'dated matches' else selected_links - pairs
            votes.update(dict.fromkeys(modified, False))
        if individual and mode != 'live':
            selected = labels[mode]
            if selected in prior:
                votes[selected] = prior[selected]
            else:
                del votes[selected]
            assert {k for k in changes if votes.get(k) != live[k]} == {selected}
        for key in changes:
            if prior.get(key) is False and mode in ('prior negatives only','restore all six'):
                votes[key] = False
            if key not in prior and mode in ('prior absent only','restore all six'):
                del votes[key]
        replay = deepcopy(rows)
        replacements = {}
        if mode == 'publication alternative':
            records = {r['id']:r for r in replay}
            replacements = publication_changes(baseline_events, records)
            for key, stamp in replacements.items():
                records[key]['i'] = stamp
        builder = trial_builder(mode) if conflict and mode != 'live' else cases.build
        events, pending = builder([r for r in replay if r.get('c') in categories and not r.get('nx')],vectors,votes)
        checks = quality.build(replay,events,votes,pending)
        current = membership(events)
        waiting = {p[0] for p in pending}
        if base is None:
            base, queue = current, waiting
            baseline_events = events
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
        if individual and mode != 'live':
            result['evidence'] = evidence(selected, records, prior)
            result['requeued'] = selected in waiting
        if dated and mode != 'live':
            result.update(modified=len(modified), discovery=len(modified & pairs),
                          new_reviews=len(modified & waiting))
        if dates_only or conflict or individual or dated:
            def days(batch):
                return {frozenset(r['id'] for r in e['reports']): (e.get('stated'),e['d']) for e in batch}
            before, after = days(baseline_events), days(events)
            result.update(replacements=len(replacements),
                          changed_days=sum(before[k]!=after[k] for k in before.keys() & after.keys()),
                          dropped_pending=len(queue-waiting))
            if dates_only or mode == 'live':
                assert checks['passed'] == len(checks['tests'])
            if mode == 'live':
                assert before == days(published)
        print('::notice title=Link trial '+mode+'::'+json.dumps(result))


if __name__ == '__main__':
    run()
