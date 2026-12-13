"""Run the case engine on the stored reports without fetching anything or asking the AI, and report what it finds.
Used to test a change before it goes live (engine-test.yml, on the engine-test branch)."""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import engine as E
import cases as C
import quality as Q
from ml import embed
import llm

sample = {'kind': 'new_incident', 'type': 'violence', 'registering_force': 'pune_rural',
          'round_up': 'no', 'items_recovered': 0, 'cases_solved': False,
          'alcohol_involved': 'not_stated', 'reported_motive': 'unsupported'}
saved = json.loads(json.dumps(llm.compact(sample, 'test')))
if saved.get('facts') != {'registering_force': 'pune_rural', 'round_up': 'no', 'items_recovered': 0}:
    raise ValueError('Common reading fields failed save/reload')
if 'facts' in llm.compact({'kind': 'new_incident'}, 'test'):
    raise ValueError('Missing answers must remain unknown on older readings')
prior = dict(kind='development', prior_incidents_between_parties=['threat', 'threat'],
             prior_incident_date='2026-06-02', minor_roles=['carrier', 'unsupported'])
if json.loads(json.dumps(llm.compact(prior, 'test')))['facts'] != {
        'prior_incidents_between_parties': ['threat'], 'prior_incident_date': '2026-06-02',
        'minor_roles': ['carrier']}:
    raise ValueError('Prior history or role answers failed save/reload')
cyber = dict(kind='development', type='cyber', called_1930='yes', minutes_to_1930=0,
             complaint_date='2026-02-30', last_transfer_date='2026-05-14',
             refunded_rupees=False, frozen_rupees=25000, hit_and_run='yes')
if json.loads(json.dumps(llm.compact(cyber, 'test')))['facts'] != {
        'called_1930': 'yes', 'minutes_to_1930': 0, 'last_transfer_date': '2026-05-14',
        'frozen_rupees': 25000}:
    raise ValueError('Category-specific answers failed validation or save/reload')
disclosure = dict(kind='new_incident', type='women', disclosure_context='helpline',
                  days_to_complaint=0, intimate_images_involved='not_stated', drug_only_value_rupees=2000)
if json.loads(json.dumps(llm.compact(disclosure, 'test')))['facts'] != {
        'disclosure_context': 'helpline', 'days_to_complaint': 0}:
    raise ValueError('Disclosure context or complaint delay failed save/reload')
registration = dict(kind='development', type='kidnap', initial_registration='missing_person',
                    forced_upi_transfer='not_stated', person_returned='no', repeat_fire_site='yes')
if json.loads(json.dumps(llm.compact(registration, 'test')))['facts'] != {
        'initial_registration': 'missing_person', 'person_returned': 'no'}:
    raise ValueError('Original registration or return status failed save/reload')

DATA = Path(__file__).resolve().parent.parent / 'data'
items = json.loads((DATA / 'incidents.json').read_text('utf-8'))
t = time.time()
fraud_channels = {}
if channel_file := os.environ.get('V4_ARTICLE_FRAUD_CHANNELS'):
    fraud_channels = json.loads(Path(channel_file).read_text(encoding='utf-8'))
for r in items:
    if fraud_channels.get(r['id']) in E.FRAUD_CATEGORIES:
        r['fc'] = fraud_channels[r['id']]
    E.apply_llm(r)
cats = {c['id'] for c in E.CATS}
judged = [r for r in items if r.get('c') in cats and not r.get('nx')]
v = [E.verdict(r) for r in items]
print('reports %d, judged %d, ruled out by AI %d, unverified %d (second %d, expert %d, unread %d)' % (
    len(items), len(judged), sum(1 for r in items if r.get('nx')), sum(1 for r in items if r.get('uv')),
    v.count('second'), v.count('expert'), v.count(None)))


def meaning(r):
    L = E.best_reading(r) or {}
    return '. '.join(x for x in (L.get('cl', ''), L.get('s', '')) if x) or r['t']


vec = embed([dict(id=r['id'], t=meaning(r)) for r in judged])
t1 = time.time()
if (DATA / 'pairs4.json').exists():
    verdicts = json.loads((DATA / 'pairs4.json').read_text('utf-8'))
else:
    verdicts = {k: v for k, v in json.loads((DATA / 'pairs3.json').read_text('utf-8')).items() if v in ('same', 'diff')}
ev, ask = C.build(judged, vec, verdicts)
if output := os.environ.get('V4_TEST_EVENTS'):
    Path(output).write_text(json.dumps(ev, ensure_ascii=False), encoding='utf-8')
print('cases %d (counted %d, unverified %d, developments only %d); pairs for the judge %d; build %.1fs' % (
    len(ev), sum(1 for e in ev if not e.get('uv') and not e.get('orphan')), sum(1 for e in ev if e.get('uv')),
    sum(1 for e in ev if e.get('orphan')), len(ask), time.time() - t1))
old = json.loads((DATA / 'events.json').read_text('utf-8'))
print('before: %d incidents (%d counted)' % (len(old), sum(1 for e in old if not e.get('orphan'))))
from collections import Counter
_tiers = lambda es: dict(Counter((e['p'][3] if e.get('p') else 'a') for e in es if e.get('a') and not e.get('uv')))
print('PLACES cases with an area (x named spot, n neighbourhood, a area only): before %s  after %s' % (_tiers(old), _tiers(ev)))
# Every case this engine joins or splits compared with the stored cases, for checking by hand.
_was = {r['id']: e.get('id') or e['reports'][-1]['id'] for e in old for r in e['reports']}
_now = {r['id']: n_ for n_, e in enumerate(ev) for r in e['reports']}
_merged = [e for e in ev if len({_was.get(r['id']) for r in e['reports'] if r['id'] in _was}) > 1]
_split = Counter(len({_now[r['id']] for r in e['reports'] if r['id'] in _now}) for e in old)
print('CASES joined from several stored cases: %d; stored cases now split: %d; conflict sets for the cluster judge: %d (%d reports)' % (
    len(_merged), sum(v for k, v in _split.items() if k > 1), len(C.CLUSTERS), sum(map(len, C.CLUSTERS))))
for e in sorted(_merged, key=lambda e: e['last'], reverse=True)[:25]:
    print('  JOINED %s %s %s:' % (e['d'][:10], e['c'], e.get('a')))
    for r in e['reports'][:6]:
        print('     [%s] %s | %s' % (_was.get(r['id']), r['t'][:90], (r.get('p') or ['-'])[0]))
for c in C.CLUSTERS[:10]:
    print('  CONFLICT SET: ' + ' || '.join(next(r['t'][:60] for r in judged if r['id'] == x) for x in c[:4]))
q = Q.build(items, ev, verdicts, ask)
if audit := os.environ.get('V4_SPLIT_AUDIT'):
    owners = {}
    for event in ev:
        if event.get('uv'):
            continue
        case_id = min(report['id'] for report in event['reports'])
        for report in event['reports']:
            for tokens in (E.best_reading(report) or {}).get('vn') or []:
                if len(tokens) >= 2:
                    owners.setdefault(tuple(tokens), {}).setdefault(case_id, []).append(report['id'])
    flags = [sorted(min(ids) for ids in groups.values()) for groups in owners.values() if len(groups) > 1]
    assert len(flags) == q['detectors']['split_cases']
    Path(audit).write_text(json.dumps(flags))
if output and (summary := os.environ.get('GITHUB_STEP_SUMMARY')):
    required = ('weapon_text', 'historical_followup', 'standalone_followup', 'followup_link', 'separate_reports',
                'merged_reports', 'merge_after_expert', 'outcome_conflict', 'case_date_context', 'excluded_death_text',
                'recovered_fatal_report', 'restored_death_privacy', 'counted_reports_separately', 'report_category',
                'fraud_channel', 'fraud_article', 'intoxicant_headline', 'disappearance_text', 'missing_privacy',
                'bribery_text', 'bribery_headline', 'bribery_disagreement')
    names = {t['name'] for t in Q.GOLD['tests'] if t.get('v4_required') or any(key in t for key in required)}
    observed = {t['name']: t for t in q['tests'] if t['name'] in names}
    passed = {name for name, result in observed.items() if result['ok']}
    with Path(summary).open('a', encoding='utf-8') as file:
        file.write('## v4 regression checks\n\n')
        for name in sorted(names):
            file.write(f"- {'Pass' if name in passed else 'Fail'} — {name}\n")
        file.write('\n')
    failed = names - passed
    if failed:
        for name in sorted(failed):
            detail = observed.get(name, {}).get('detail', 'check result missing')
            print(f'::error title=V4 regression::{name}. {detail}', file=sys.stderr)
        sys.exit(1)
print(json.dumps(q, ensure_ascii=False, indent=1)[:12000])
print('sample judge pairs:')
for k, a, b in ask[:12]:
    print('  %s\n    %s' % (a['t'][:110], b['t'][:110]))
print('total %.1fs' % (time.time() - t))


# Why reports are (or are not) together: for each pattern in DIAG, every matching report and every pair among them.
import re as _re
from itertools import combinations
for pat in [p for p in os.environ.get('DIAG', '').split(';;') if p]:
    rx = _re.compile(pat, _re.I)
    rs = [r for r in judged if rx.search(r['t'])]
    where = {r['id']: n for n, e in enumerate(ev) for r in e['reports']}
    print('\nDIAG %s: %d reports' % (pat, len(rs)))
    for r in rs:
        L = E.best_reading(r) or {}
        print('  %s case=%s pub=%s i=%s ip=%s c=%s a=%s k=%s o=%s vn=%d an=%d Lo=%s | %s' % (
            r['id'], where.get(r['id']), r['d'][:10], r.get('i'), r.get('ip'), r['c'], r.get('a'), r.get('k'), r.get('o'),
            len(L.get('vn') or []), len(L.get('an') or []), L.get('o'), r['t'][:70]))
        e_ = ev[where[r['id']]] if r['id'] in where else None
        for o in (e_['reports'] if e_ else []):
            if o['id'] != r['id']:
                print('      with %s %s %s | %s' % (o['id'], o['d'][:10], o.get('c'), o['t'][:80]))
    for a, b in combinations(rs, 2):
        La, Lb = E.best_reading(a) or {}, E.best_reading(b) or {}
        s = sum(p * q for p, q in zip(vec[a['id']], vec[b['id']])) if vec and a['id'] in vec and b['id'] in vec else 0
        print('   %s~%s sim=%.2f verdict=%s victims_meet=%s' % (a['id'], b['id'], s, verdicts.get(C.pair_key(a['id'], b['id'])),
              E.names_meet(La.get('vn') or [], Lb.get('vn') or [], set())))
