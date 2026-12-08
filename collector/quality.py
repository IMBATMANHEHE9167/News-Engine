"""Quality checks, every run (data/quality.json, shown on the page).

1. Permanent error tests (golden.json): every error ever found by hand stays a test, so it can never quietly return.
2. Detectors that look for the same KINDS of error across all the data, including ones nobody has spotted yet:
   - split cases: two cases whose reports name the same victim;
   - date spread: a case whose new-incident reports disagree on the day by more than three days;
   - lookalikes: close pairs still waiting for the AI judge;
   - non-incident wording: counted cases whose headlines read like policy, buildings, statistics or features;
   - area disagreement: the AI reading places a report in another area than its case;
   - silent days: days with far fewer incidents than usual (a gap in the sources, or in dating);
   - source gaps: days on which a paper that usually has incident reports has none;
   - unverified: reports not yet read or still waiting for a second reading.
Examples of each go into the file, so a person (or Claude) can see and fix the cause rather than the case."""
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import engine as E
import cases as C

DATA = Path(__file__).resolve().parent.parent / 'data'
GOLD = json.loads(Path(__file__).with_name('golden.json').read_text('utf-8'))
NOT_EVENT = re.compile(r'\b(building|infrastructure|policy|policies|statistics|data shows|awareness|drive against|campaign|'
                       r'seminar|workshop|guidelines|advisory|set up|inaugurat|tender|budget|survey|report card|ranking|'
                       r'how to|explainer|opinion|editorial|column)\b', re.I)


def _day(e):
    return e['d'][:10]


def build(items, events, verdicts, ask):
    try:
        OCG = json.loads((DATA / 'groups.json').read_text('utf-8'))
    except (OSError, ValueError):
        OCG = {}
    counted = [e for e in events if not e.get('uv')]
    protected = {r['id'] for e in events for r in e['reports']
                 if e['c'] == 'missing_person' or r['c'] == 'missing_person'}
    out = dict(updated=E.iso(datetime.now(timezone.utc)), tests=[], detectors={}, examples={})

    def caption(r):
        return E.public_missing_report(r)['t'] if r.get('id') in protected else r['t']

    # 1. Permanent tests.
    def holders(pat):
        rx = re.compile(pat, re.I)
        return [e for e in counted if any(rx.search(r['t']) for r in e['reports'])]
    for t in GOLD['tests']:
        if 'one_case' in t:
            hs = [e for e in holders(t['one_case']) if not e.get('orphan')] or holders(t['one_case'])
            # A case held as "being checked" for more than 3 hours (the judge has had a run) counts too: a test must not
            # pass only because the repeat is hidden.
            rx1, late = re.compile(t['one_case'], re.I), E.iso(datetime.now(timezone.utc) - timedelta(hours=3))
            hs = hs + [e for e in events if e.get('uv') and not e.get('orphan') and max(r['d'] for r in e['reports']) < late
                       and any(rx1.search(r['t']) for r in e['reports'])]
            ok = len(hs) <= 1
            detail = '%d cases' % len(hs) if not ok else 'one case' if hs else 'no matching reports yet'
            bad = [[caption(r) for r in e['reports'][:3]] for e in hs[1:6]] if not ok else []
        elif 'apart' in t:
            a, b = (re.compile(p, re.I) for p in t['apart'])
            hs = [e for e in counted if any(a.search(r['t']) for r in e['reports']) and any(b.search(r['t']) for r in e['reports'])]
            ok, detail, bad = not hs, '%d mixed cases' % len(hs) if hs else 'kept apart', [[caption(r) for r in e['reports'][:3]] for e in hs[:5]]
        elif 'not_incident' in t:
            hs = holders(t['not_incident'])
            ok, detail, bad = not hs, '%d counted' % len(hs) if hs else 'not counted', [caption(e['reports'][0]) for e in hs[:5]]
        elif 'region' in t:
            pat, want = t['region']
            hs = [e for e in holders(pat) if not e['a'] or E.AREA[e['a']]['r'] != want]
            ok, detail, bad = not hs, ', '.join(sorted({E.AREA[e['a']]['name'] if e['a'] else 'no area' for e in hs})) or 'right part of the district', [caption(e['reports'][0]) for e in hs[:5]]
        elif 'connected' in t:
            hs = holders(t['connected'])
            ok = any(e.get('rel') for e in hs)
            detail = 'connected: ' + '; '.join(sorted({(r.get('r') or '') + ' ' + (r.get('cl') or '') for e in hs for r in e.get('rel') or []}))[:160] if ok else 'no connection recorded' if hs else 'no matching reports yet'
            bad = [] if ok else [caption(e['reports'][0]) for e in hs[:3]]
        elif 'counted' in t:
            hs = holders(t['counted'])
            ok = any(not e.get('orphan') for e in hs)
            detail = 'counted' if ok else 'not counted (later development only)' if hs else 'no matching reports yet'
            bad = [caption(e['reports'][0]) for e in hs[:3]] if not ok else []
        elif 'not_fatal' in t:
            hs = [e for e in holders(t['not_fatal']) if e.get('o') == 'fatal']
            ok, detail, bad = not hs, '%d marked as a death' % len(hs) if hs else 'no death marked', [caption(e['reports'][0]) for e in hs[:5]]
        elif 'situation_placed' in t:
            rx = re.compile(t['situation_placed'], re.I)
            try:
                sits = json.loads((DATA / 'situations.json').read_text('utf-8'))
            except (OSError, ValueError):
                sits = []
            hs = [g for g in sits if any(rx.search(r.get('t', '')) for r in g.get('reports', []))]
            bad_ = [g for g in hs if not g.get('a')]
            ok, detail, bad = bool(hs) and not bad_, 'placed' if hs and not bad_ else 'not placed' if hs else 'not found', [g['reports'][0]['t'] for g in bad_[:3]]
        elif 'organised' in t:
            rx = re.compile(t['organised'], re.I)
            got = [r for g in (OCG.get('groups') or []) for r in (g.get('reports') or []) if rx.search(r.get('t', ''))]
            ok, detail, bad = bool(got), 'listed' if got else 'not listed', []
        elif 'placed' in t or 'situation_at' in t:
            # Drawn on the right spot: every counted case (or situation) holding a matching report has a place of this
            # precision ('x' a named spot, 'n' a neighbourhood) within max_m metres of the true point.
            sit = 'situation_at' in t
            pat, lat, lon, max_m = (t['situation_at'] if sit else t['placed'])[:4]
            want = ((t['situation_at'] if sit else t['placed'])[4:] or ['x'])[0]
            if sit:
                rx = re.compile(pat, re.I)
                try:
                    sits = json.loads((DATA / 'situations.json').read_text('utf-8'))
                except (OSError, ValueError):
                    sits = []
                hs = [g for g in sits if any(rx.search(r.get('t', '')) for r in g.get('reports', []))]
            else:
                hs = holders(pat)
            if want == 'a':             # no report names the spot: never drawn as an exact dot
                far = [g for g in hs if g.get('p') and g['p'][3] == 'x']
            else:
                far = [g for g in hs if not g.get('p') or g['p'][3] != want or E.PL.km(g['p'][1], g['p'][2], lat, lon) * 1000 > max_m]
            ok = bool(hs) and not far
            where = lambda g: ('%s (%s), %d m off' % (g['p'][0], g['p'][3], E.PL.km(g['p'][1], g['p'][2], lat, lon) * 1000)
                               if g.get('p') else 'area centre of %s' % (E.AREA[g['a']]['name'] if g.get('a') else 'no area'))
            detail = ('%d placed right' % len(hs) if ok else '; '.join(where(g) for g in far[:3])) if hs else 'no matching reports yet'
            bad = [caption(g['reports'][0])[:120] for g in far[:3]]
        elif 'place' in t:
            # The resolver on its own: a place phrase in an area -> the right point at the right precision ('a': none).
            phrase, area, lat, lon, max_m, want = t['place']
            got = E.PL.resolve(phrase, area)
            if want == 'a':
                ok = got is None
            else:
                ok = bool(got) and got['tier'] == want and E.PL.km(got['lat'], got['lon'], lat, lon) * 1000 <= max_m
            detail = ('%s (%s, %s), %d m off' % (got['name'], got['tier'], got['id'], E.PL.km(got['lat'], got['lon'], lat, lon) * 1000)
                      if got else 'area only')
            bad = [] if ok else [phrase]
        elif 'type' in t:
            pat, want = t['type']
            hs = [e for e in holders(pat) if e['c'] != want]
            ok, detail, bad = not hs, ', '.join(sorted({e['c'] for e in hs})) or 'right type', [caption(e['reports'][0]) for e in hs[:5]]
        elif 'report_category' in t:
            report_id, want = t['report_category']
            matches = [(e['c'], r['c']) for e in events for r in e['reports'] if r['id'] == report_id]
            ok = matches == [(want, want)]
            detail = ', '.join(f'{case_category}/{report_category}' for case_category, report_category in matches) or 'missing report'
            bad = [] if ok else [report_id]
        elif 'disappearance_text' in t:
            category, headline, summary, want = t['disappearance_text']
            got = E.disappearance_category(category, headline, summary)
            ok, detail, bad = got == want, got, []
        elif 'bribery_text' in t:
            category, headline, summary, want = t['bribery_text']
            got = E.bribery_category(category, headline, summary)
            ok, detail, bad = got == want, got, []
        elif 'bribery_headline' in t:
            headline, want = t['bribery_headline']
            got = E.classify(headline)
            ok, detail, bad = got == want, got or 'outside tally', []
        elif 'bribery_disagreement' in t:
            record = dict(t='Official accused of taking a bribe', c='extortion', tg='extortion',
                          L=dict(ok=True, c='extortion', s='The official was accused of taking a bribe.'),
                          L2=dict(ok=True, c='cyber', s='The report describes a fake payment link.', v=E.R['llm']['version']))
            got = E.verdict(record)
            ok, detail, bad = got == 'expert', 'still requires an expert' if got == 'expert' else 'settled too early', []
        elif 'missing_privacy' in t:
            report = dict(id='example', s='news', d='2026-08-01T12:00:00Z', c='missing_person',
                          t='Original headline', u='https://example.test/article', en='Identifying translation',
                          p=['Exact spot'], L={'s': 'Identifying detail'})
            got = E.public_missing_report(report)
            want = dict(id='example', s='news', d='2026-08-01T12:00:00Z', c='missing_person', t='Missing-person report')
            ok, detail, bad = got == want, 'public report fields: ' + ', '.join(sorted(got)), []
        elif 'intoxicant_headline' in t:
            headline, want = t['intoxicant_headline']
            got = E.classify(headline)
            ok, detail, bad = got == want, got or 'outside tally', []
        elif 'fraud_channel' in t:
            headline, summary, current, want = t['fraud_channel']
            got = E.fraud_category(current, headline, summary)
            ok, detail, bad = got == want, got, []
        elif 'fraud_article' in t:
            headline, text, reading_category, want_channel, want_category = t['fraud_article']
            published = '2026-07-12T12:00:00Z'
            report = E.assess(headline, 'https://example.test/pune/article', text, published, home=True)
            if report:
                report.update(t=headline, d=published, L={'ok': True, 'c': reading_category})
                E.apply_llm(report)
            report = report or {}
            channel, category = report.get('fc'), report.get('c')
            ok = channel == want_channel and category == want_category and not report.get('uv')
            detail, bad = f'article channel {channel}, category {category}', []
        elif 'weapon_text' in t:
            headline, reading, article, want = t['weapon_text']
            got = E.reported_weapon(headline, reading, article)
            ok, detail, bad = got == want, 'weapon: %s' % got, []
        elif 'excluded_death_text' in t:
            headline, proposed, reason, want = t['excluded_death_text']
            reading = E.recover_excluded_death(headline, {'ok': False, 'why': reason}, proposed)
            got = reading.get('c') if reading['ok'] else None
            ok, detail, bad = got == want, got or 'excluded', []
        elif 'restored_death_privacy' in t:
            headline, age, minor, want = t['restored_death_privacy']
            got = E.public_recovered_death_title({'t': headline, 'c': 'accident', 'o': 'fatal'},
                                                 {'ok': False, 'why': 'suicide_or_natural_death', 'va': age, 'j': minor})
            ok, detail, bad = got == want, got or 'original headline', []
        elif 'recovered_fatal_report' in t:
            report_id, category = t['recovered_fatal_report']
            matches = [(e, r) for e in events for r in e['reports'] if r['id'] == report_id]
            if len(matches) == 1:
                event, report = matches[0]
                ok = report['c'] == category and report.get('o') == 'fatal' and not report.get('uv')
                state = 'awaiting case comparison' if event.get('uv') else 'follow-up' if event.get('orphan') else 'counted'
                detail = f"report {report['c']}/{report.get('o')}, case {event['c']}/{event.get('o')} ({state})"
            else:
                ok, detail = False, f'{len(matches)} case reports found'
            bad = [] if ok else [report_id]
        elif 'counted_reports_separately' in t:
            report_ids = set(t['counted_reports_separately'])
            matches = [report_ids.intersection(r['id'] for r in e['reports']) for e in counted if not e.get('orphan')]
            matches = [ids for ids in matches if ids]
            ok = len(matches) == len(report_ids) and set().union(*matches) == report_ids
            detail = f'{len(matches)} counted cases'
            bad = [] if ok else sorted(report_ids)
        elif 'historical_followup' in t:
            report_id, day = t['historical_followup']
            hs = [e for e in events if any(r['id'] == report_id for r in e['reports'])]
            ok = len(hs) == 1 and hs[0]['stated'] and _day(hs[0]) == day and bool(hs[0].get('orphan'))
            detail = ', '.join('%s (%s)' % (_day(e), 'follow-up only' if e.get('orphan') else 'incident')
                               for e in hs) or 'report missing'
            bad = [] if ok else [report_id]
        elif 'standalone_followup' in t:
            report_id, stage = t['standalone_followup']
            hs = [(e, r) for e in events for r in e['reports'] if r['id'] == report_id]
            ok = len(hs) == 1 and hs[0][1].get('stage') == stage and bool(hs[0][0].get('orphan'))
            detail = 'follow-up only' if ok else 'missing or not held as a follow-up'
            bad = [] if ok else [report_id]
        elif 'followup_link' in t:
            update_id, original_id = t['followup_link']
            update = next((e for e in events if any(r['id'] == update_id for r in e['reports'])), None)
            original = next((e for e in events if any(r['id'] == original_id for r in e['reports'])), None)
            ok = bool(update and original and not original.get('orphan') and not original.get('uv')
                      and (update is original or update.get('orphan')))
            detail = ('linked to the original' if update is original else 'waiting to be linked') if ok else 'missing or counted twice'
            bad = [] if ok else [update_id, original_id]
        elif 'separate_reports' in t or 'merged_reports' in t or 'merge_after_expert' in t:
            key = next(k for k in ('separate_reports', 'merged_reports', 'merge_after_expert') if k in t)
            report_ids = set(t[key])
            separate = key == 'separate_reports' or (key == 'merge_after_expert'
                                                     and verdicts.get(C.pair_key(*t[key])) != 'same')
            seen, matches = set(), []
            for e in events:
                in_case = report_ids.intersection(r['id'] for r in e['reports'])
                if in_case:
                    matches.append(e)
                    seen.update(in_case)
            want = len(report_ids) if separate else 1
            ok = seen == report_ids and len(matches) == want
            detail = '%d of %d reports in %d cases' % (len(seen), len(report_ids), len(matches))
            bad = [] if ok else sorted(report_ids)
        elif 'outcome_conflict' in t:
            category, reports, want = t['outcome_conflict']
            got = C.outcome_from_reports(category, [dict(d=d, t=text, o=outcome) for d, text, outcome in reports])
            ok, detail, bad = got == tuple(want), 'case: %s, outcome: %s' % got, []
        elif 'case_date_context' in t:
            reports, want = t['case_date_context']
            xs = [dict(pub=E.day_of(pub + 'T12:00:00Z'), day=E.day_of(day + 'T12:00:00Z'), stated=sure, dev=dev)
                  for pub, day, sure, dev in reports]
            day, sure = C.case_day(xs, [x for x in xs if not x['dev']])
            got = E.day_str(day), sure
            ok, detail, bad = got == tuple(want), 'day: %s, stated: %s' % got, []
        else:
            continue
        out['tests'].append(dict(name=t['name'], ok=ok, detail=detail, bad=bad))

    # 2. Detectors.
    D, X = out['detectors'], out['examples']
    owner = {}
    for n, e in enumerate(counted):
        for r in e['reports']:
            L = E.best_reading(r) or {}
            for nm in L.get('vn') or []:
                if len(nm) >= 2:
                    owner.setdefault(tuple(nm), set()).add(n)
    split = [sorted(s) for s in owner.values() if len(s) > 1]
    D['split_cases'] = len(split)
    X['split_cases'] = [[caption(counted[i]['reports'][0]) for i in s[:3]] for s in split[:8]]
    # The judge read both articles and said "same incident", yet the two reports sit in different cases: a structural
    # error in joining (e.g. a lossy name check overruling the judge). Should stay at or near zero.
    where = {r['id']: n for n, e in enumerate(events) for r in e['reports']}
    apart = [k for k, v in verdicts.items() if E.same(v) and all(x in where for x in k.split('|'))
             and where[k.split('|')[0]] != where[k.split('|')[1]]]
    D['judged_same_kept_apart'] = len(apart)
    X['judged_same_kept_apart'] = [[caption(events[where[x]]['reports'][0]) for x in k.split('|')] for k in apart[:8]]

    spread = []
    for e in counted:
        days = sorted({r['i'] for r in e['reports'] if r.get('k') != 'f' and r.get('ip') and r.get('i')})
        if len(days) > 1 and (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days > 3:
            spread.append((e, days))
    D['date_spread'] = len(spread)
    X['date_spread'] = [dict(t=caption(e['reports'][0]), days=d) for e, d in spread[:8]]

    D['waiting_for_judge'] = len(ask)
    D['pairs_judged'] = len(verdicts)
    D['pairs_judged_same'] = sum(1 for v in verdicts.values() if E.same(v))
    D['judge_checked_by_expert'] = sum(1 for v in verdicts.values() if v in ('same', 'diff'))
    D['judge_overturned_by_expert'] = sum(1 for v in verdicts.values() if v == 'diff')

    wording = [e for e in counted if not e.get('orphan') and e['c'] != 'fire' and NOT_EVENT.search(e['reports'][-1]['t'])]
    D['non_incident_wording'] = len(wording)
    X['non_incident_wording'] = [caption(e['reports'][-1]) for e in wording[:10]]

    moved = []
    for e in counted:
        for r in e['reports']:
            L = E.best_reading(r) or {}
            a = E.locate(L.get('lo', '')) if L.get('lo') else None
            if a and e['a'] and a != e['a'] and E.AREA[a]['r'] != E.AREA[e['a']]['r']:
                moved.append(dict(t=caption(r), case_area=E.AREA[e['a']]['name'], reading=E.AREA[a]['name']))
    D['area_disagreement'] = len(moved)
    X['area_disagreement'] = moved[:8]

    per_day = Counter(_day(e) for e in counted if not e.get('orphan'))
    start = date.fromisoformat(GOLD.get('calendar_from', '2026-05-25'))
    today = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()
    silent = []
    d = start
    while d < today - timedelta(days=1):
        window = [per_day.get((d + timedelta(days=k)).isoformat(), 0) for k in range(-14, 15) if k]
        usual = sorted(window)[len(window) // 2]
        n = per_day.get(d.isoformat(), 0)
        if usual >= 4 and n <= usual * 0.25:
            silent.append(dict(day=d.isoformat(), incidents=n, usual=usual))
        d += timedelta(days=1)
    D['silent_days'] = len(silent)
    X['silent_days'] = silent[:15]

    by_src = defaultdict(Counter)
    for r in items:
        by_src[r['s']][(E.parse_date(r['d']) + timedelta(hours=5, minutes=30)).date().isoformat()] += 1
    gaps = []
    for s, days in by_src.items():
        first = max(start, date.fromisoformat(min(days)))  # from the paper's first stored report (its history start)
        span = [(first + timedelta(days=k)).isoformat() for k in range((today - first).days - 1)]
        vals = sorted(days.get(x, 0) for x in span)
        if not vals or vals[len(vals) // 2] < 2:
            continue                                    # a paper with few incident reports: an empty day is normal
        empty = [x for x in span if not days.get(x)]
        if empty:
            gaps.append(dict(source=s, days=len(empty), examples=empty[-6:]))
    D['source_gap_days'] = sum(g['days'] for g in gaps)
    X['source_gaps'] = gaps

    # Place precision: how many counted cases sit on a named spot, a neighbourhood, or only their area; and how many
    # still sit at an area centre although a reading names a place (examples: the place list or its aliases lack them).
    tiers = Counter((e['p'][3] if e.get('p') else 'a') for e in counted if e.get('a'))
    D['placed_spot'], D['placed_neighbourhood'], D['placed_area_only'] = tiers.get('x', 0), tiers.get('n', 0), tiers.get('a', 0)
    unplaced = []
    for e in counted:
        if not e.get('a') or (e.get('p') and e['p'][3] == 'x'):
            continue
        for r in e['reports']:
            L = E.best_reading(r) or {}
            if L.get('pl') and E.PL.named(L['pl'], e['a']):
                unplaced.append(dict(place=L['pl'][:90] if r['id'] not in protected else 'Withheld',
                                     area=E.AREA[e['a']]['name'], t=caption(r)[:90], d=e['last'][:10]))
                break
    unplaced.sort(key=lambda x: x['d'], reverse=True)
    D['named_place_not_spotted'] = len(unplaced)
    X['named_place_not_spotted'] = unplaced[:15]

    D['unverified'] = sum(1 for r in items if r.get('uv') and not r.get('nx'))
    D['ruled_out_by_ai'] = sum(1 for r in items if r.get('nx'))
    late = datetime.now(timezone.utc) + timedelta(minutes=15)
    future = [r for r in items if E.parse_date(r['d']) > late]   # a publication time later than now is a misread time zone
    D['future_times'] = len(future)
    X['future_times'] = [dict(t=caption(r), s=r['s'], d=r['d']) for r in future[:8]]
    D['reports'] = len(items)
    D['cases'] = len(counted)
    out['passed'] = sum(1 for t in out['tests'] if t['ok'])
    (DATA / 'quality.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), 'utf-8')
    print('quality: %d/%d tests pass; %s' % (out['passed'], len(out['tests']), json.dumps(D)))
    for t in out['tests']:
        if not t['ok']:
            print('  FAIL %s: %s %s' % (t['name'], t['detail'], json.dumps(t['bad'], ensure_ascii=False)[:300]))
    return out
