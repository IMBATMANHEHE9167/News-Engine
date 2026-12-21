"""Compare certain, unambiguous hand-coded dates with cases on the v4 snapshot."""
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


FIXTURE = Path(__file__).with_name('v4_incident_dates.tsv')
FRAUD_FIXTURE = Path(__file__).with_name('v4_fraud_channels.tsv')
BRIBERY_CASES = ('qbhrg1', '1gbsykr', '1p03bea', 'vpe2fv', '1j9kgqk', 'fponis', '1b27vww', '7jsfn5',
                 'ruzsp2', '1dyupl7', 'rrpzw6', 'ore4md')
IST = timezone(timedelta(hours=5, minutes=30))


def by_report(events):
    index = defaultdict(set)
    for i, event in enumerate(events):
        for report in event['reports']:
            index[report['id']].add(i)
    return index


def counts(expected, baseline, events):
    totals = defaultdict(lambda: dict(correct=0, wrong=0, unknown=0, missing=0, split=0))
    index = by_report(events)
    for row in expected:
        original = baseline[row['case_id']]
        matches = set().union(*(index.get(report['id'], set()) for report in original['reports']))
        result = 'missing'
        if len(matches) > 1:
            result = 'split'
        elif matches:
            event = events[matches.pop()]
            result = 'unknown'
            if event.get('stated') and event.get('d'):
                day = datetime.fromisoformat(event['d'].replace('Z', '+00:00')).astimezone(IST)
                result = 'correct' if day.date().isoformat() == row['incident_date'] else 'wrong'
        totals[row['bucket']][result] += 1
    return totals


def distinct_dates(expected):
    """Keep category answers intact. Count a case once only if all its dates agree."""
    answers = defaultdict(set)
    for row in expected:
        answers[row['case_id']].add(row['incident_date'])
    unique = [dict(case_id=key, bucket='all', incident_date=next(iter(days)))
              for key, days in answers.items() if len(days) == 1]
    return unique, len(answers) - len(unique)


def distinct_score(expected, original, events):
    unique, conflicts = distinct_dates(expected)
    totals = counts(unique, original, events)['all']
    if sum(totals.values()) != len(unique):
        raise ValueError('Distinct date totals do not reconcile')
    return dict(totals, scored=len(unique), conflicting=conflicts,
                repeat_entries=len(expected) - len(unique) - conflicts)


def date_error_profile(expected, original, events):
    """Separate one-day offsets and cases where the expected day is in the reports."""
    unique, _ = distinct_dates(expected)
    index = by_report(events)
    totals = Counter()
    for row in unique:
        matches = set().union(*(index.get(report['id'], set()) for report in original[row['case_id']]['reports']))
        if len(matches) != 1:
            continue
        event = events[matches.pop()]
        if not event.get('stated') or not event.get('d'):
            continue
        day = datetime.fromisoformat(event['d'].replace('Z', '+00:00')).astimezone(IST).date()
        delta = (day - datetime.fromisoformat(row['incident_date']).date()).days
        if not delta:
            continue
        totals[{-1: 'day_early', 1: 'day_late'}.get(delta, 'larger_gap')] += 1
        if any(report.get('ip') and report.get('i') == row['incident_date'] for report in event['reports']):
            totals['expected_in_explicit_reports'] += 1
    return dict(totals)


def date_guard(report, form, target):
    """Explain the current report-level guard on an otherwise certain date."""
    import engine
    day = (datetime.fromisoformat(target).date() - datetime(1970, 1, 1).date()).days
    gap = engine.day_of(report['d']) - day
    if form.get('ro'):
        return 'rules_only'
    if gap < 0:
        return 'after_publication'
    if gap == 0 and not engine.reading_clock(form) and engine.FOOTAGE_UPDATE.search(report['t']):
        return 'footage'
    if gap > 60 and report.get('k') != 'f':
        return 'older_than_60_days'
    return 'other'


def processed_reason(reports, target):
    """Explain case_day selection without exposing dates or report identifiers."""
    import engine
    first = min(engine.day_of(r['d']) for r in reports)
    wanted = datetime.fromisoformat(target).date().toordinal() - datetime(1970, 1, 1).date().toordinal()
    fresh = [r for r in reports if r.get('k') != 'f']
    if wanted > first:
        return 'after_first_report'
    if fresh and wanted < first - 60:
        return 'outside_window'
    def votes(rows):
        days = Counter(r['i'] for r in rows if r.get('ip') and r.get('i'))
        return Counter({day: n for day, n in days.items()
                        if (first - 60 if fresh else float('-inf')) <=
                        (datetime.fromisoformat(day) - datetime(1970, 1, 1)).days <= first})
    counts = votes(fresh)
    if counts and target not in counts:
        return 'followup_overridden'
    counts = counts or votes(reports)
    if counts[target] < max(counts.values()):
        return 'outvoted'
    if min(day for day in counts if counts[day] == counts[target]) < target:
        return 'earlier_tie'
    return 'selection_mismatch'


def source_backed_day(reports, days):
    """Require distinct news hosts and headlines on exactly one tied day."""
    from urllib.parse import urlsplit
    import engine
    news = {'ie', 'ht', 'toi', 'ptm', 'pkn', 'ppl', 'pcl', 'fpj', 'tv9', 'abp', 'prb', 'lks', 'pud', 'lkm', 'skl'}
    hosts = {f['id']: urlsplit(f['url']).hostname for f in engine.FEEDS if f['id'] in news}
    votes = [r for r in reports if r.get('ip') and r.get('i') in days]
    fresh = [r for r in votes if r.get('k') != 'f']
    support = defaultdict(set)
    for r in fresh or votes:
        try:
            link = urlsplit(r.get('u') or '')
        except ValueError:
            return None
        title = ' '.join((r.get('t') or '').casefold().split())
        if (not title or link.scheme != 'https' or link.netloc != hosts.get(r.get('s'))
                or not link.path.strip('/') or r.get('uv') or r.get('nx')):
            return None
        support[r['i']].add((link.netloc, title))
    backed = [day for day, pairs in support.items()
              if any(a != b and x != y for a, x in pairs for b, y in pairs)]
    return backed[0] if len(backed) == 1 else None


def later_tie_trial(events, records, *, sources=False):
    """Test the opposite tie break on all stated cases, independently of labels."""
    result = list(events)
    changed = 0
    for idx, event in enumerate(events):
        if not event.get('stated'):
            continue
        reports = [records[r['id']] for r in event['reports']]
        days = {r['i'] for r in reports if r.get('ip') and r.get('i')}
        if len(days) < 2:
            continue
        actual = datetime.fromisoformat(event['d'].replace('Z', '+00:00')).astimezone(IST).date().isoformat()
        if actual not in days or processed_reason(reports, actual) != 'selection_mismatch':
            continue
        tied = [day for day in days if processed_reason(reports, day) == 'earlier_tie']
        if tied:
            chosen = source_backed_day(reports, [actual, *tied]) if sources else max(tied)
            if chosen not in tied:
                continue
            result[idx] = dict(event, d=chosen + 'T06:30:00Z')
            changed += 1
    return result, changed


def date_evidence(expected, original, events, records):
    """Locate date disagreements in stored inputs. Never use the answer key as a correction."""
    import engine
    unique, _ = distinct_dates(expected)
    index = by_report(events)
    groups = defaultdict(Counter)
    for row in unique:
        ids = {report['id'] for report in original[row['case_id']]['reports']}
        hits = set().union(*(index.get(key, set()) for key in ids))
        if not hits:
            present = [records[key] for key in ids if key in records]
            reason = ('absent' if not present else 'all_excluded' if all(r.get('nx') for r in present)
                      else 'unverified' if any(r.get('uv') for r in present) else 'other_stored')
            groups['missing'][reason] += 1
            continue
        if len(hits) != 1:
            groups['split']['multiple_groups'] += 1
            continue
        event = events[hits.pop()]
        target = row['incident_date']
        status = 'unknown'
        if event.get('stated') and event.get('d'):
            actual = datetime.fromisoformat(event['d'].replace('Z', '+00:00')).astimezone(IST).date()
            if actual.isoformat() == target:
                groups['correct']['matched'] += 1
                continue
            status = 'wrong'
        reports = [records.get(report['id']) for report in event['reports']]
        if any(report is None for report in reports):
            groups[status]['incomplete_inputs'] += 1
            continue
        readings = [engine.verdict(report) for report in reports]
        forms = [form for form in readings if isinstance(form, dict) and form.get('ok') is True]
        if any(r.get('ip') and r.get('i') == target for r in reports):
            reason = 'processed_' + processed_reason(reports, target)
        elif any(form.get('dt') == target and form.get('dc') is True for form in forms):
            guards = {date_guard(report, form, target) for report, form in zip(reports, readings)
                      if isinstance(form, dict) and form.get('ok') is True
                      and form.get('dt') == target and form.get('dc') is True}
            reason = 'deciding_certain_' + '+'.join(sorted(guards))
        elif any(form.get('dt') == target for form in forms):
            reason = 'deciding_unconfirmed'
        elif any(isinstance(r.get(field), dict) and r[field].get('dt') == target
                 for r in reports for field in ('L', 'L2', 'X')):
            reason = 'other_reading'
        else:
            reason = 'no_matching_date_field'
        groups[status][reason] += 1
    score = distinct_score(expected, original, events)
    if any(sum(groups[key].values()) != score[key] for key in ('wrong', 'unknown', 'correct', 'missing', 'split')):
        raise ValueError('Stored date evidence did not reconcile')
    return dict(groups)


def older_date_trial(events, records, *, corroborated=False):
    """Offline only. Keep membership and known dates fixed. Do not consult the answer key."""
    import cases
    import engine
    trial, changes = [], Counter()
    for event in events:
        trial.append(event)
        if event.get('stated') or event.get('uv') or event.get('orphan'):
            continue
        reports = [records.get(row['id']) for row in event['reports']]
        if not reports or not all(reports):
            continue
        first = min(engine.day_of(row['d']) for row in reports)
        certain, supporting = set(), []
        for row in reports:
            form = engine.verdict(row)
            if not isinstance(form, dict) or form.get('ok') is not True or form.get('dc') is not True:
                continue
            day = engine.valid_day(form.get('dt'))
            if not day:
                continue
            certain.add(day)
            if row.get('k') != 'f' and not form.get('ro'):
                supporting.append(row)
        if not supporting or len(certain) != 1:
            continue
        day = next(iter(certain))
        ordinal = (datetime.fromisoformat(day).date() - datetime(1970, 1, 1).date()).days
        gap = first - ordinal
        if gap <= 60:
            continue
        if ordinal < cases.COVER_FROM:
            changes['before_coverage'] += 1
            continue
        multiple = len({r.get('s') for r in supporting if r.get('s')}) > 1
        if corroborated:
            from urllib.parse import urlsplit
            publishers = set()
            for report in supporting:
                try:
                    link = urlsplit(report.get('u') or '')
                except ValueError:
                    continue
                if (link.scheme == 'https' and link.hostname and not link.username and not link.password
                        and report.get('s') in {feed['id'] for feed in engine.FEEDS}):
                    publishers.add((report['s'], link.hostname.removeprefix('www.')))
            if not any(a != b and x != y for a, x in publishers for b, y in publishers):
                changes['insufficient_sources'] += 1
                continue
        changes['eligible'] += 1
        changes['multiple_feeds' if multiple else 'single_feed'] += 1
        trial[-1] = dict(event, d=day + 'T06:30:00.000Z', stated=True)
    return trial, dict(changes)


def delayed_date_checks(events, trial, records, expected, original):
    """Evidence counts only. A separate publisher can still repeat the same source."""
    import engine
    from v4_queue import publisher_hosts, link_issue
    hosts = publisher_hosts(engine.FEEDS)
    unique, _ = distinct_dates(expected)
    answers = defaultdict(set)
    for row in unique:
        for report in original[row['case_id']]['reports']:
            answers[report['id']].add(row['incident_date'])
    results = []
    for before, after in zip(events, trial):
        if before == after:
            continue
        ids = {r['id'] for r in before['reports']}
        rows = [records[key] for key in ids]
        day = after['d'][:10]
        known = set().union(*(answers[key] for key in ids))
        all_dates, supporting, seen_hosts, stages = set(), [], set(), Counter()
        for row in rows:
            for key in ('L', 'L2', 'X'):
                form = row.get(key)
                if isinstance(form, dict) and form.get('ok') is True and engine.valid_day(form.get('dt')):
                    all_dates.add(form['dt'])
            chosen = engine.verdict(row)
            if (not isinstance(chosen, dict) or chosen.get('ok') is not True or chosen.get('dt') != day
                    or chosen.get('dc') is not True or row.get('k') == 'f' or chosen.get('ro')):
                continue
            supporting.append(row)
            stages[engine.story_stage(row['t'], chosen) or 'unstated'] += 1
            host = hosts.get(row.get('s'))
            if host and not link_issue(row.get('u'), host):
                seen_hosts.add(host)
        titles = {' '.join(row['t'].casefold().split()) for row in supporting}
        results.append(dict(reference='absent' if not known else 'agree' if known == {day} else 'conflict',
                            reports=len(rows), supporting=len(supporting), titles=len(titles),
                            reviewed_hosts=len(seen_hosts), other_dates=len(all_dates - {day}),
                            stages=dict(stages)))
    return results


def headline_counts(baseline, candidate):
    before, after = (
        Counter(event['c'] for event in events if not event.get('orphan') and not event.get('uv'))
        for events in (baseline, candidate)
    )
    print('## Counted incidents on identical input')
    print()
    print('| Category | Before | After | Change |')
    print('| --- | ---: | ---: | ---: |')
    for category in sorted(before.keys() | after.keys()):
        print(f'| {category} | {before[category]} | {after[category]} | {after[category] - before[category]:+d} |')
    previous, rebuilt = before.total(), after.total()
    print(f'| **Total** | **{previous}** | **{rebuilt}** | **{rebuilt - previous:+d}** |')
    print(f'::notice title=Counted incidents on identical input::{previous} before, {rebuilt} after ({rebuilt - previous:+d})',
          file=sys.stderr)
    print(f'::notice title=Fraud counts on identical input::Cybercrime {before["cyber"]} to {after["cyber"]}; '
          f'offline fraud {before["fraud"]} to {after["fraud"]}', file=sys.stderr)
    print(f'::notice title=Missing-person split on identical input::Kidnapping {before["kidnap"]} to {after["kidnap"]}; '
          f'missing persons {before["missing_person"]} to {after["missing_person"]}', file=sys.stderr)
    print(f'::notice title=Bribery split on identical input::Extortion {before["extortion"]} to {after["extortion"]}; '
          f'cybercrime {before["cyber"]} to {after["cyber"]}; bribery {before["bribery"]} to {after["bribery"]}',
          file=sys.stderr)
    print()


def fraud_channels(baseline, candidate):
    """Measure the two channels against unambiguous, hand-coded case IDs with no personal information."""
    before = {event['id']: event for event in baseline}
    index = by_report(candidate)
    scores = defaultdict(Counter)
    with FRAUD_FIXTURE.open(encoding='utf-8', newline='') as file:
        for row in csv.DictReader(file, delimiter='\t'):
            original = before[row['case_id']]
            want = row['expected']
            matches = set().union(*(index.get(report['id'], set()) for report in original['reports']))
            scores[want]['total'] += 1
            scores[want]['before'] += original['c'] == want
            if len(matches) == 1:
                scores[want]['after'] += candidate[matches.pop()]['c'] == want
            else:
                scores[want]['unresolved'] += 1
    print('## Fraud classification against the hand-coded cases')
    print()
    for category, score in sorted(scores.items()):
        result = f'{score["before"]}/{score["total"]} before, {score["after"]}/{score["total"]} after; '
        result += f'{score["unresolved"]} without a single matching case'
        print(f'- {category}: {result}')
        print(f'::notice title=Hand-coded {category} checks::{result}', file=sys.stderr)
    print()


def bribery_cases(baseline, candidate):
    """Score the 12 hand-coded bribery cases by shared report IDs on the v4 snapshot."""
    old = {event['id']: event for event in baseline}
    index = by_report(candidate)
    before = Counter(old[case_id]['c'] for case_id in BRIBERY_CASES)
    after = Counter()
    for case_id in BRIBERY_CASES:
        matches = set().union(*(index.get(report['id'], set()) for report in old[case_id]['reports']))
        category = candidate[matches.pop()]['c'] if len(matches) == 1 else 'unresolved'
        after[category] += 1
    total = len(BRIBERY_CASES)
    result = f'{before["bribery"]}/{total} before; {after["bribery"]}/{total} after; {after["unresolved"]} unresolved'
    print(f'## Hand-coded bribery cases\n\n{result}\n')
    print(f'::notice title=Hand-coded bribery cases::{result}', file=sys.stderr)


def count_changes(baseline, candidate):
    """Attribute every change in counted cases to a group linked by shared report IDs."""
    old, new = by_report(baseline), by_report(candidate)
    links = {(side, i): set() for side, events in enumerate((baseline, candidate)) for i in range(len(events))}
    for report in old.keys() & new.keys():
        for i in old[report]:
            for j in new[report]:
                links[0, i].add((1, j))
                links[1, j].add((0, i))

    changes = Counter()
    details = []
    all_events = baseline, candidate
    unseen = set(links)
    while unseen:
        pending = [unseen.pop()]
        members, counted = [[], []], [0, 0]
        while pending:
            side, i = node = pending.pop()
            event = all_events[side][i]
            members[side].append(event)
            counted[side] += not event.get('uv') and not event.get('orphan')
            neighbours = links[node] & unseen
            unseen.difference_update(neighbours)
            pending.extend(neighbours)
        delta = counted[1] - counted[0]
        if not delta:
            continue
        x, y = map(len, members)
        if not x or not y:
            reason = 'Cases present in only one version'
        elif x == 1 and y == 1:
            reason = 'Changed counting status'
        elif x == 1:
            reason = 'Cases split'
        elif y == 1:
            reason = 'Cases merged'
        else:
            reason = 'Cases regrouped'
        changes[reason, 'added' if delta > 0 else 'removed'] += abs(delta)
        details.append((reason, delta, *(' '.join(case_audit_id(e) for e in sorted(es, key=lambda e: e['id']))
                                         or 'none' for es in members)))

    print('## Reasons the count changed')
    print()
    print('| Change | Added | Removed | Net |')
    print('| --- | ---: | ---: | ---: |')
    for reason in sorted({reason for reason, _ in changes}):
        added, removed = changes[reason, 'added'], changes[reason, 'removed']
        print(f'| {reason} | {added} | {removed} | {added - removed:+d} |')
        print(f'::notice title={reason}::{added} added, {removed} removed ({added - removed:+d})', file=sys.stderr)
    print()
    print('## Cases behind the count change')
    print()
    print('| Change | Net | Before | After |')
    print('| --- | ---: | --- | --- |')
    rows = sorted(details)
    for reason, delta, before, after in rows:
        print(f'| {reason} | {delta:+d} | {before} | {after} |')
    for start in range(0, len(rows), 6):
        chunk = ' / '.join(f'{reason} {delta:+d} {before} => {after}'
                           for reason, delta, before, after in rows[start:start + 6])
        print(f'::notice title=Release case audit {start // 6 + 1}::{chunk}', file=sys.stderr)
    print()


def check_intoxicants_migration(baseline, candidate):
    before = {e['id'] for e in baseline if e['c'] in ('drugs', 'intoxicants') and not e.get('orphan') and not e.get('uv')}
    after = {e['id'] for e in candidate if e['c'] == 'intoxicants' and not e.get('orphan') and not e.get('uv')}
    print(f'::notice title=Counted Intoxicants on identical input::{len(before)} previously counted, '
          f'{len(after)} after the rename', file=sys.stderr)
    if before != after:
        raise SystemExit(f'Intoxicants migration changed the tally: {len(before - after)} missing, {len(after - before)} new')


def case_audit_id(event):
    state = 'held' if event.get('uv') else 'follow-up' if event.get('orphan') else 'counted'
    day = event['d'][:10] if event.get('stated') else 'unstated'
    return f"{event['id']} [{event['c']}, {day}, {state}, {len(event['reports'])} reports]"



if __name__ == '__main__':
    paths = sys.argv[2:] if sys.argv[1] == '--counts-only' else sys.argv[1:]
    historical = None
    if sys.argv[1] == '--counts-only' and len(paths) == 3:
        historical = json.loads(Path(paths.pop()).read_text(encoding='utf-8'))
    baseline, candidate = [json.loads(Path(path).read_text(encoding='utf-8')) for path in paths]
    headline_counts(baseline, candidate)
    if sys.argv[1] == '--counts-only':
        count_changes(baseline, candidate)
        check_intoxicants_migration(baseline, candidate)
        reviewed = {'1lhk3ph', '1sxjg76', '36ibd5', 'hz4ud3', 'troglw', 'vpe2fv'}
        def counted_members(events):
            return {e['id']: {r['id'] for r in e['reports']} for e in events
                    if not e.get('orphan') and not e.get('uv')}
        before, after = counted_members(baseline), counted_members(candidate)
        if historical is not None:
            check_intoxicants_migration(historical, candidate)
            original = counted_members(historical)
            if not original.keys() <= after.keys():
                raise SystemExit('A historically counted E5 case disappeared')
            if not reviewed <= original.keys() or any(original[k] != after.get(k) for k in reviewed):
                raise SystemExit('Historical E5 membership changed')
            print(f'::notice title=E5 historical coverage::{len(original)} original IDs preserved, '
                  f'{len(after.keys() - original.keys())} additional IDs', file=sys.stderr)
        if not reviewed <= before.keys() or any(before[k] != after.get(k) for k in reviewed):
            raise SystemExit('Reviewed E5 cases must remain counted with the same member reports')
        if before.keys() != after.keys():
            raise SystemExit('Pinned E5 replay changed the set of counted case IDs')
        print(f'::notice title=E5 release replay::All six cases restored; {len(after)} counted IDs preserved.',
              file=sys.stderr)
        sys.exit(0)
    fraud_channels(baseline, candidate)
    bribery_cases(baseline, candidate)
    with FIXTURE.open(encoding='utf-8', newline='') as file:
        expected = list(csv.DictReader(file, delimiter='\t'))
    original = {event['id']: event for event in baseline}
    before = counts(expected, original, baseline)
    after = counts(expected, original, candidate)
    print('## B1 incident-date comparison')
    print()
    print('Scope: certain dates with one answer per case within each bucket.')
    print()
    print('| Bucket | Cases | Correct before / after | Wrong before / after | Unknown or split or missing before / after |')
    print('| --- | ---: | ---: | ---: | ---: |')
    for bucket, start in sorted(before.items()):
        end = after[bucket]
        unresolved_before = start['unknown'] + start['missing'] + start['split']
        unresolved_after = end['unknown'] + end['missing'] + end['split']
        print(f"| {bucket} | {sum(start.values())} | {start['correct']} / {end['correct']} | "
              f"{start['wrong']} / {end['wrong']} | {unresolved_before} / {unresolved_after} |")
