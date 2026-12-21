"""Build a test-only case and report graph. Do not serialize raw reports or article text."""
import csv
import json
import re
import subprocess
from collections import Counter, defaultdict
from urllib.parse import urlsplit
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import engine
from v4_archive import valid_clock
from v4_station_check import station_key, station_candidate


IST = timezone(timedelta(hours=5, minutes=30))
FORCES = {'pune_city', 'pune_rural', 'pimpri_chinchwad', 'other'}


def stations():
    def read(name):
        with Path(__file__).with_name(name).open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))
    evidence = defaultdict(list)
    for item in read('station_force_evidence.csv'):
        evidence[station_key(item['station'])].append(item)
    names = {k:v[0]['station'] for k,v in evidence.items()}
    transfers = {station_key(r['station']) for r in read('station_force_transfers.csv')}
    aliases, since = {}, {}
    for row in read('station_name_evidence.csv'):
        canonical = names[station_key(row['station'])]
        if names.setdefault(station_key(row['published_name']), canonical) != canonical:
            raise ValueError('Conflicting station alias')
        key = station_key(row['published_name'])
        aliases[key] = station_key(row['station'])
        since[key] = min(since.get(key, '9999-12-31'), date.fromisoformat(row['source_date']).isoformat())
    return names, evidence, aliases, since, transfers


def review(item, reading, catalog):
    names, evidence, aliases, since, transfers = catalog
    key = station_key(reading.get('ps') or '')
    if key not in names or since.get(key,'') > item['published']:
        return
    item['station'] = names[key]
    candidate = station_candidate(reading, evidence, aliases, transfers)
    if (not candidate or not item.get('reported') or item.get('date_accepted') is not True
            or since.get(key,'') > item['reported']):
        return
    sources = {urlsplit(r['source']).hostname.removeprefix('www.') for r in evidence[aliases.get(key,key)]
               if date.fromisoformat(r['source_date']).isoformat() <= item['reported']}
    if len(sources) >= 2:
        item.update(candidate=candidate, publishers=sorted(sources))


def identifier(key):
    if not isinstance(key, str) or not re.fullmatch('[a-z0-9]{1,16}', key):
        raise ValueError('Invalid graph identifier')
    return key


def day(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Timestamp lacks time zone')
    return stamp.astimezone(IST).date().isoformat()


def claim(report, row, names, restricted):
    item = dict(id=identifier(report['id']), published=day(report['d']))
    if restricted or row.get('uv'):
        return item
    if row.get('stage') in engine.STORY_STAGES:
        item['stage'] = row['stage']
    reading = engine.verdict(row)
    if not isinstance(reading, dict) or reading.get('ok') is not True:
        return item
    force = (reading.get('facts') or {}).get('registering_force')
    if force in FORCES:
        item['force'] = force
    if reading.get('dc') is True and reading.get('dt'):
        try:
            value = date.fromisoformat(reading['dt']).isoformat()
            if value <= item['published']:
                item['reported'] = value
                item['date_accepted'] = bool(row.get('ip')) and row.get('i') == value
        except (ValueError, TypeError):
            pass
    if reading.get('pd') in ('morning','afternoon','evening','night'):
        item['period'] = reading['pd']
    # Never export the exact time or infer a period from a publication timestamp.
    if reading.get('tm') and valid_clock(reading['tm']):
        item['clock_recorded'] = True
    review(item, reading, names)
    return item


def differences(reports):
    """Compare only known values. A difference may describe separate stages of a case."""
    return [field for field in ('reported','period','station','force')
            if len({r[field] for r in reports if r.get(field)}) > 1]


def date_dispute(reports):
    if len({r['reported'] for r in reports if r.get('reported')}) < 2:
        return None
    confirmed = {r['reported'] for r in reports if r.get('reported') and r.get('date_accepted') is True}
    return 'accepted_dates' if len(confirmed) >= 2 else 'unconfirmed_dates'


def build(events, rows, meta, names):
    source = {r['id']: r for r in rows}
    if len(source) != len(rows):
        raise ValueError('Duplicate source ID')
    areas = {r['id']: r['name'] for r in meta['areas']}
    categories = {c['id'] for c in meta['cats']}
    cases, linked, case_ids = [], set(), set()
    for event in events:
        key = identifier(event['id'])
        if key in case_ids or event['c'] not in categories or not event['reports']:
            raise ValueError('Invalid or repeated case')
        case_ids.add(key)
        status = 'pending' if event.get('uv') else 'follow-up' if event.get('orphan') else 'counted'
        restricted = event['c'] == 'missing_person' or status == 'pending'
        case = dict(id=key, category=event['c'], status=status, reports=[])
        if event.get('stated') is True and not restricted:
            case['day'] = day(event['d'])
        if not restricted and event.get('a') in areas:
            case['area'] = areas[event['a']]
        for report in event['reports']:
            rid = report['id']
            if rid in linked or rid not in source:
                raise ValueError('Duplicate membership or missing source')
            linked.add(rid)
            row = source[rid]
            case['reports'].append(claim(report, row, names, restricted or row.get('c') == 'missing_person'))
        case['differences'] = differences(case['reports'])
        case['date_dispute'] = date_dispute(case['reports'])
        assert bool(case['date_dispute']) == ('reported' in case['differences'])
        cases.append(case)
    return cases


def station_review_list(rows, catalog, out):
    """Group undecided readings using known labels only, never arbitrary extracted strings."""
    names, evidence, aliases, _, transfers = catalog
    labels = {
        'airport':'Airport', 'lonavala':'Lonavala', 'baramati':'Baramati', 'supa':'Supa',
        'lohegaon':'Lohegaon', 'mahalunge':'Mahalunge', 'dattawadi':'Dattawadi',
        'viman nagar':'Viman Nagar', 'mulshi':'Mulshi', 'baramati rural':'Baramati Rural',
    }
    counts = Counter()
    total = 0
    for row in rows:
        reading = engine.verdict(row)
        if not isinstance(reading,dict) or not reading.get('ok'):
            continue
        total += 1
        key = station_key(reading.get('ps') or '')
        canonical = aliases.get(key,key)
        if (reading.get('facts') or {}).get('registering_force') or station_candidate(reading,evidence,aliases,transfers):
            continue
        if not key:
            group = ('No station supplied','Check original article')
        elif canonical in transfers:
            group = (names[canonical],'Registration date needed after transfer')
        elif canonical in evidence:
            reason = ('District needed' if len({v['force_as_reported'] for v in evidence[canonical]}) > 1
                      else 'Outside the three local forces')
            group = (names[canonical],reason)
        elif key in labels:
            group = (labels[key],'Exact station or jurisdiction needed')
        else:
            group = ('Other unmatched labels','Review source wording')
        counts[group] += 1
    path = out / 'station-review.csv'
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['Station or label','Reason for hold','Reports'])
        for (label,reason),count in counts.most_common():
            writer.writerow([label,reason,count])
    with path.open(encoding='utf-8', newline='') as f:
        assert sum(int(r['Reports']) for r in csv.DictReader(f)) == sum(counts.values())
    print('::notice title=Station review list::'+json.dumps(dict(settled=total,held=sum(counts.values()),
          groups={label:n for (label,_),n in counts.items()})))


def link_evidence(cases, rows, votes):
    """Expose saved pair decisions only. A shared case alone is not a direct vote."""
    from itertools import combinations
    withheld = {r['id'] for r in rows if r.get('uv') or r.get('nx') or r.get('c') == 'missing_person'}
    totals = Counter()
    for case in cases:
        ids = [r['id'] for r in case['reports']]
        links = []
        case['links'] = links
        if case['status'] == 'pending' or case['category'] == 'missing_person' or withheld.intersection(ids):
            status = 'withheld'
        elif len(ids) == 1:
            status = 'one report'
        else:
            for a,b in combinations(sorted(ids), 2):
                vote = votes.get(a+'|'+b)
                if vote is True or vote is False:
                    label = 'first review'
                    same = vote
                elif vote in ('same','diff'):
                    label = 'expert review'
                    same = vote == 'same'
                else:
                    continue
                links.append(dict(left=a,right=b,review=label,same=same))
            matches = defaultdict(set)
            for edge in links:
                if edge['same']:
                    matches[edge['left']].add(edge['right'])
                    matches[edge['right']].add(edge['left'])
            for edge in links:
                if not edge['same']:
                    edge['common'] = sorted(matches[edge['left']] & matches[edge['right']])
            if any(not edge['same'] and edge['review']=='expert review' for edge in links):
                status = 'expert disagreement'
            elif any(not edge['same'] for edge in links):
                status = 'first review disagreement'
            elif not links:
                status = 'no saved decision'
            else:
                status = 'matching decisions only'
        case['link_status'] = status
        totals[status] += 1
    assert sum(totals.values()) == len(cases)
    return totals


def source_summary(reports, entries, categories, out):
    """Join by report ID only. Do not equate shared source membership with a second incident."""
    labels = {'incidents':'Incident feed', 'organised':'Organised crime',
              'situations':'Current Situations', 'past_situations':'Archived Situations', 'history':'Screening queue'}
    linked = {r['id']:r for r in reports}
    assert len(linked) == len(reports) and linked.keys() <= entries.keys()
    totals, connected, combinations, states = Counter(), Counter(), Counter(), Counter()
    table = Counter()
    for key, entry in entries.items():
        sources = dict(entry['sources'])
        if entry.get('history_refs'):
            sources['older'] = dict(year=entry['history_year'],bucket='unclassified')
            states[entry['state']] += 1
        if key in linked:
            assert 'incidents' in sources
        names = []
        for origin, detail in sorted(sources.items()):
            label = 'Older headlines' if origin == 'older' else labels[origin]
            names.append(label)
            totals[label] += 1
            if key in linked:
                connected[label] += 1
            year = detail['year'] if re.fullmatch('[0-9]{4}',detail['year']) else 'unknown'
            bucket = detail['bucket'] if detail['bucket'] in categories else 'unclassified'
            table[label,year,bucket,'linked' if key in linked else 'outside cases'] += 1
        assert names
        combinations[' + '.join(names)] += 1
        if key in linked:
            linked[key]['sources'] = names
    assert sum(combinations.values()) == len(entries)
    assert connected['Incident feed'] == len(reports)
    assert sum(states.values()) == totals['Older headlines']
    assert sum(table.values()) == sum(totals.values())
    with (out / 'source-coverage.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['source','source_year','stored_category','case_link','reports'])
        writer.writerows([*k,n] for k,n in sorted(table.items()))
    with (out / 'unique-reports.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['source_combination','distinct_reports'])
        writer.writerows(sorted(combinations.items()))
    return dict(total=len(entries), counts=totals, linked=connected, older=states)


def review_flow(rows, states, entries, out):
    """Keep primary decisions, final case membership and archive eligibility separate."""
    from v4_queue import reading_basis
    table, totals, gaps, plans = Counter(), Counter(), Counter(), Counter()
    for row in rows:
        key = row['id']
        entry = entries[key]
        status = states.get(key, 'outside')
        primary = (row.get('L') or {}).get('ok') is True
        plan = entry.get('settled_plan', 'held')
        accepted = plan != 'held'
        linked = status in ('counted', 'follow-up')
        if accepted and (row.get('nx') or row.get('uv')):
            raise ValueError('Excluded or pending report in settled queue')
        basis = reading_basis(row)
        if accepted and basis != entry['decision_basis']:
            raise ValueError('Inconsistent deciding reader')
        if linked and not accepted:
            gaps[basis] += 1
        if accepted:
            plans[plan] += 1
        label = 'primary yes' if primary else 'primary no or unknown'
        table[label,status,basis,plan] += 1
        totals[label + (' linked' if linked else ' outside or pending')] += 1
    assert sum(table.values()) == len(rows)
    assert sum(plans.values()) == sum('settled_plan' in e for e in entries.values())
    with (out / 'review-flow.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['initial_reading','case_status','decision_basis','archive_plan','reports'])
        writer.writerows([*key,n] for key,n in sorted(table.items()))
    return dict(membership=totals, linked_without_plan=gaps, settled=plans)


def case_reach(cases, entries, out):
    """Estimate possible coverage before fetching any articles. Count each case once."""
    totals, table, candidates = Counter(), Counter(), 0
    for case in cases:
        plans = Counter(entries[r['id']].get('settled_plan', 'held') for r in case['reports'])
        n = plans['needs_article_check']
        candidates += n
        status = case['status']
        reach = 'multiple candidates' if n > 1 else 'one candidate' if n else 'no candidate'
        totals[status + ' / ' + reach] += 1
        if n and case['differences']:
            totals[status + ' / candidates with differences'] += 1
        table[status,case['category'],case.get('day','unknown')[:4] if 'day' in case else 'unknown',
              reach, bool(plans['publisher_paused']), bool(case['differences'])] += 1
    assert sum(table.values()) == len(cases)
    assert candidates == sum(e.get('settled_plan') == 'needs_article_check' for e in entries.values())
    with (out / 'case-article-coverage.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['status','category','incident_year','article_check_candidates',
                         'includes_paused_source','reports_differ','cases'])
        writer.writerows([*key,n] for key,n in sorted(table.items()))
    return totals


def checks():
    sample = dict(status='counted',category='theft',reports=[dict(id=k) for k in 'cba'])
    votes = {'a|b':False,'a|c':'same','a|z':True}
    assert link_evidence([sample], [], votes) == {'first review disagreement':1}
    assert len(sample['links']) == 2 and sample['links'][0]['same'] is False
    assert sample['links'][0]['common'] == []
    link_evidence([sample], [], {**votes, 'b|c':True, 'b|z':'same'})
    assert sample['links'][0]['common'] == ['c']
    assert all('common' not in edge for edge in sample['links'] if edge['same'])
    assert link_evidence([sample], [], dict(votes, **{'b|c':'diff'})) == {'expert disagreement':1}
    assert link_evidence([sample], [dict(id='a',uv=True)], votes) == {'withheld':1}
    assert sample['links'] == []
    a = dict(reported='2026-01-01',date_accepted=True)
    b = dict(reported='2026-01-02',date_accepted=False)
    assert date_dispute([a,{},a]) is None
    assert date_dispute([a,b,a]) == 'unconfirmed_dates'
    assert date_dispute([a,b,dict(b,date_accepted=True)]) == 'accepted_dates'
    assert differences([{},dict(period='morning'),dict(period='morning')]) == []
    assert differences([dict(candidate='a',stage='arrest'),dict(candidate='b',stage='verdict')]) == []
    assert differences([dict(period='night',reported='2026-01-01'),dict(period='morning',
                       reported='2026-01-02')]) == ['reported','period']
    from unittest.mock import patch
    row = dict(id='abc', d='2025-12-31T20:00:00Z', t='private', stage='arrest', c='theft')
    event = dict(id='abc', c='theft', reports=[row], d=row['d'], stated=False, a='one')
    meta = dict(areas=[dict(id='one', name='Area')], cats=[dict(id='theft'), dict(id='missing_person')])
    for clock, period, expected in [('10:30','unknown',{'clock_recorded':True}),
            ('','morning',{'period':'morning'}), ('24:00','private',{}),
            ('00:00','night',{'period':'night','clock_recorded':True})]:
        with patch.object(engine, 'verdict', return_value=dict(ok=True, tm=clock, pd=period)):
            for restricted in (True,False):
                out = claim(row, row, ({},{},{},{},set()), restricted)
                assert out == dict(id='abc',published='2026-01-01') | (
                    {} if restricted else dict(stage='arrest',**expected))
    with patch.object(engine, 'verdict', return_value=dict(ok=True, ps='private', dc='false',
                      dt='2025-12-20', facts=dict(registering_force='private'))):
        result, = build([event], [row], meta, ({},{},{},{},set()))
        assert 'private' not in json.dumps(result) and 'day' not in result
        assert result['reports'] == [dict(id='abc', published='2026-01-01', stage='arrest')]
        for changes in (dict(c='missing_person'), dict(uv=1)):
            held, = build([dict(event, **changes)], [row], meta, {})
            assert 'area' not in held and set(held['reports'][0]) == {'id','published'}
        for events, rows in [([event], []), ([event], [row, row]), ([event, dict(event,id='two')], [row])]:
            try:
                build(events, rows, meta, ({},{},{},{},set()))
            except ValueError:
                continue
            raise AssertionError('Invalid source linkage accepted')
    refs = [dict(source='https://a.invalid/1', source_date='2025-01-01', force_as_reported='Pune City'),
            dict(source='https://b.invalid/2', source_date='2025-02-01', force_as_reported='Pune City')]
    for stamp, transfers, force, allowed in [('2025-01-31',set(),None,False),
            ('2025-02-01',set(),None,True), ('2025-03-01',{'example'},None,False),
            ('2025-03-01',set(),'pune_rural',False), (None,set(),None,False)]:
        item = dict(reported=stamp,published='2025-03-01',date_accepted=True)
        review(item, dict(ok=True,ps='Example',facts=dict(registering_force=force)),
               ({'example':'Example'}, {'example':refs}, {}, {}, transfers))
        assert ('candidate' in item) == allowed and 'force' not in item
    with patch.object(engine, 'verdict', return_value=dict(ok=True,dc=True,dt='2025-03-01',ps='Example')):
        for explicit, stamp, expected in [(1,'2025-03-01',True),(0,'2025-03-01',False),(1,'2025-02-28',False)]:
            source = claim(row, dict(row, i=stamp, ip=explicit),
                           ({'example':'Example'}, {'example':refs}, {}, {}, set()), False)
            assert source['reported'] == '2025-03-01' and source['date_accepted'] is expected
            assert ('candidate' in source) == expected


if __name__ == '__main__':
    checks()
    ref = subprocess.check_output(['git','rev-parse','origin/main'], text=True).strip()
    def load(name):
        return json.loads(subprocess.check_output(['git','show',f'{ref}:data/{name}.json']))
    rows = load('incidents')
    meta = load('meta')
    cases = build(load('events'), rows, meta, stations())
    evidence = link_evidence(cases, rows, load('pairs4'))
    conflicts = Counter((c['link_status'], c['status'], c['date_dispute'] or 'no date conflict')
                        for c in cases if c['link_status'].endswith('disagreement'))
    print('::notice title=Disagreements by evidence::'+json.dumps({' / '.join(k):n for k,n in conflicts.items()}))
    print('::notice title=Case pair decisions::'+json.dumps(dict(
        groups=evidence, decisions=sum(len(c['links']) for c in cases))))
    quality = load('quality')
    counts = Counter(c['status'] for c in cases)
    assert counts['counted'] + counts['follow-up'] == quality['detectors']['cases']
    assert quality['passed'] == len(quality['tests'])
    reports = [r for c in cases for r in c['reports']]
    dates = Counter('accepted' if r.get('date_accepted') else 'unconfirmed' if 'reported' in r
                    else 'unavailable' for r in reports)
    assert all(r.get('date_accepted') for r in reports if r.get('candidate'))
    print('::notice title=Graph date evidence::'+json.dumps(dates))
    coverage = {k:sum(k in r for r in reports) for k in
                ('stage','station','force','reported','candidate','period','clock_recorded')}
    timing = Counter(('both' if 'period' in r else 'clock only') if r.get('clock_recorded')
                     else ('period only' if 'period' in r else 'neither') for r in reports)
    assert timing['both'] + timing['period only'] == coverage['period']
    assert timing['both'] + timing['clock only'] == coverage['clock_recorded']
    print('::notice title=Graph timing::' + json.dumps(timing))
    changed = [c for c in cases if c['differences']]
    print('::notice title=Date dispute groups::'+json.dumps(Counter(
        c['status']+' '+c['date_dispute'] for c in changed if c['date_dispute'])))
    print('::notice title=Graph differences::' + json.dumps(dict(
        total=len(changed), by_status=Counter(c['status'] for c in changed),
        fields=Counter(k for c in changed for k in c['differences']))))
    assert all(not r.get('force') and len(r['publishers']) >= 2 for r in reports if r.get('candidate'))
    info = dict(snapshot=ref, cases=counts, reports=len(reports), outside=len(rows)-len(reports), coverage=coverage)
    print('::notice title=Graph preview::' + json.dumps(info))
    out = Path('graph-preview')
    out.mkdir(exist_ok=True)
    station_review_list(rows, stations(), out)
    import io, os
    from contextlib import redirect_stdout
    from unittest.mock import patch
    from v4_queue import inventory as archive_inventory
    with patch.dict(os.environ, REVIEW_PAGES='false', GITHUB_STEP_SUMMARY=os.devnull), redirect_stdout(io.StringIO()):
        archive = archive_inventory(ref)
    allowed = {v['id'] for v in meta['cats'] + meta['sitkinds']}
    assert all(re.fullmatch('[a-zA-Z0-9_-]+',name) and not name.startswith('-') for name in allowed)
    from v4_situation_history import extend
    before = len(archive['reports'])
    history = extend(ref, archive['reports'], {v['id'] for v in meta['sitkinds']}, out)
    assert len(archive['reports']) == before + history['archived'] - history['already_in_other_sources']
    print('::notice title=Situations history::'+json.dumps(history))
    info['sources'] = source_summary(reports,archive['reports'],allowed,out)
    print('::notice title=Source coverage::'+json.dumps(info['sources']))
    states = {r['id']: c['status'] for c in cases for r in c['reports']}
    print('::notice title=Review flow::'+json.dumps(review_flow(rows, states, archive['reports'], out)))
    print('::notice title=Possible case coverage::'+json.dumps(case_reach(cases, archive['reports'], out)))
    from v4_queue import stored_fields
    form = Counter()
    with (out / 'reading-coverage.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['case_status','older_headline','incident_reports','confirmed_current_form',
                         'confirmed_other_or_unknown_form','excluded_or_unconfirmed','with_saved_form_fact'])
        for status in ('counted','follow-up','pending','outside'):
            for older in (True, False):
                group = [row for row in rows if states.get(row['id'], 'outside') == status
                         and bool(archive['reports'][row['id']].get('history_refs')) == older]
                if not group:
                    continue
                metrics = Counter(stored_fields(group)['totals'])
                current = metrics['matching_form']
                other = metrics['confirmed'] - current
                assert current + other + metrics['excluded_or_unconfirmed'] == len(group)
                writer.writerow([status,older,len(group),current,other,
                                 metrics['excluded_or_unconfirmed'],metrics['any_form_fact']])
                form.update(metrics)
    assert form == Counter(stored_fields(rows)['totals'])
    print('::notice title=Incident reading evidence::'+json.dumps(form))
    categories = {c['id'] for c in meta['cats']}
    inventory = Counter()
    for row in rows:
        category = row.get('c') if row.get('c') in categories else 'other'
        state = states.get(row['id'])
        if state is None:
            state = 'excluded by reader' if row.get('nx') else 'outside category' if category == 'other' else 'unlinked'
        inventory[category,day(row['d'])[:4],state] += 1
    reasons = Counter()
    for (_,_,status), n in inventory.items():
        reasons[status] += n
    assert sum(reasons.values()) == len(rows)
    assert sum(reasons[k] for k in ('excluded by reader','outside category','unlinked')) == info['outside']
    print('::notice title=Report coverage::' + json.dumps(reasons))
    with (out / 'reports-by-publication-year.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['report_category','publication_year','membership','reports'])
        writer.writerows([*k,n] for k,n in sorted(inventory.items()))
    by_year = Counter((c['category'], c.get('day','unknown')[:4] if 'day' in c else 'unknown', c['status'])
                      for c in cases)
    assert sum(by_year.values()) == len(cases)
    with (out / 'cases-by-year.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['category','incident_year','status','cases'])
        writer.writerows([*k, n] for k,n in sorted(by_year.items()))
    data = json.dumps(dict(info=info, cases=cases), separators=(',',':')).replace('<', r'\u003c')
    template = Path(__file__).with_name('v4_graph_preview.html').read_text(encoding='utf-8')
    (out / 'index.html').write_text(template.replace('/*GRAPH_DATA*/', data), encoding='utf-8')
