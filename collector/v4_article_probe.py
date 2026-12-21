"""One archived article per reviewed publisher. Persist status only."""
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from http.client import IncompleteRead
from urllib.request import HTTPRedirectHandler, Request, build_opener

import engine
from v4_provider_pilot import collector_idle, current_inventory
from v4_queue import ARTICLE_HOSTS, PAUSED_HOSTS, link_issue, article_revision, paused_overlap


MAX_PAGE_BYTES = 2_000_000


def reviewed_host(url):
    return next((host for host in ARTICLE_HOSTS - PAUSED_HOSTS if not link_issue(url, host)), None)


class StopRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def article_terms(value):
    # Python's \w splits Marathi words at vowel signs and the virama.
    normalized = unicodedata.normalize('NFC', value.casefold())
    normalized = normalized.replace('\u200c', '').replace('\u200d', '')
    words = re.findall(r'\w[\w\u0900-\u0903\u093a-\u094f\u0951-\u0957\u0962-\u0963]{2,}', normalized)
    return set(words) - {'the', 'and', 'for', 'pune', 'news', 'from', 'with',
                         'पुणे', 'आणि', 'आहे', 'येथे', 'बातम्या', 'मध्ये', 'आहेत'}


def classify(html, headline, *, on_match=None):
    if not isinstance(html, str) or not html.strip() or not isinstance(headline, str):
        return 'invalid_body'
    title = engine.page_head(html).get('title') or ''
    if re.search(r'captcha|just a moment|verify you are human|access denied|robot check',
                 title, re.I):
        return 'access_check'
    if re.search(r'cf-chl-|challenge-platform|verify you are human|g-recaptcha-response', html, re.I):
        return 'access_check'
    if not title.strip():
        return 'no_title'
    expected = article_terms(headline)
    if len(expected) < 3 or len(article_terms(title) & expected) < 0.7 * len(expected):
        return 'headline_review'
    # Avoid unrelated navigation, recommendations and repeated meta descriptions.
    matches = set(re.findall(r'"articleBody"\s*:\s*("(?:[^"\\]|\\.)*")', html))
    if not matches:
        return 'no_structured_body'
    if len(matches) > 1:
        return 'multiple_bodies'
    try:
        text = engine.strip(json.loads(matches.pop()))
    except ValueError:
        return 'invalid_body'
    if re.search(r'[\x00\ufffd\ud800-\udfff]', text):
        return 'invalid_body'
    words = article_terms(text)
    if len(text) < 120 or len(words) < 15:
        return 'insufficient_text'
    if len(words & expected) < 3:
        return 'body_review'
    if on_match is not None:
        on_match(text)
    return 'headline_and_body_match'


def article_digest(row, body):
    inputs = json.dumps([row['u'], row.get('t'), row.get('d'), body], ensure_ascii=True)
    return hashlib.sha256(inputs.encode('ascii')).hexdigest()


def read_checked_article(database, row, entry, html, model, fetch_forms, *, checkpoint, can_spend,
                         blocked, snapshot):
    """Replay saved readings without a new request. Check live priority at dispatch."""
    from v4_archive import read_archive_report, GeminiBudget
    from v4_provider_pilot import GEMINI_MODEL

    if can_spend is None or (model == GEMINI_MODEL and not isinstance(can_spend, GeminiBudget)):
        return 'deferred', None

    host = reviewed_host(row.get('u'))
    revision = article_revision(row)

    def eligible():
        # A publisher pause or change to the report during a checkpoint cancels dispatch.
        return (host is not None and isinstance(blocked, (set, frozenset))
                and blocked <= ARTICLE_HOSTS and host not in blocked
                and not row.get('nx') and not row.get('uv')
                and entry.get('settled_plan') == 'needs_article_check'
                and entry.get('live_waiting') is False
                and entry.get('article_revision') == revision == article_revision(row))

    if not eligible():
        return 'held', None
    evidence = []
    status = classify(html, row.get('t') or '', on_match=evidence.append)
    if not evidence:
        return status, None
    # Ignore page furniture. Keep only a digest of the source and reading inputs.
    digest = article_digest(row, evidence[0])
    return read_archive_report(database, row, evidence[0], model, fetch_forms, checkpoint=checkpoint,
                               can_claim=can_spend, evidence_digest=digest,
                               dispatch_allowed=lambda: collector_idle() and current_inventory(snapshot) and eligible())


def probe(url, opener, headline=''):
    if not reviewed_host(url):
        return 'held'
    try:
        with opener.open(Request(url, headers={'User-Agent': 'VIDRAKSH archive availability check'}), timeout=10) as response:
            if response.headers.get_content_type() != 'text/html':
                return 'non_html'
            raw = response.read(MAX_PAGE_BYTES + 1)
            status = classify(raw.decode(response.headers.get_content_charset() or 'utf-8', 'replace'), headline)
            if status == 'access_check':
                return status
            if len(raw) > MAX_PAGE_BYTES:
                return 'page_too_large'
            if response.status != 200 or response.headers.get('Content-Range'):
                return 'partial_response'
            size = response.headers.get('Content-Length')
            if size is not None and int(size) != len(raw):
                return 'partial_response'
            return status
    except IncompleteRead:
        return 'partial_response'
    except HTTPError as exc:
        return 'redirect' if 300 <= exc.code < 400 else f'http_{exc.code}'
    except (OSError, ValueError, LookupError):
        return 'unavailable'


def restore_checkpoint(prior):
    results = prior.get('statuses')
    blocked = prior.get('blocked')
    if not isinstance(results, dict) or not results or any(
            not isinstance(key, str) or not key or not isinstance(status, str) or not status
            for key, status in results.items()):
        raise ValueError('Invalid article checkpoint entries')
    if not isinstance(blocked, list) or any(
            not isinstance(host, str) or host not in ARTICLE_HOSTS for host in blocked):
        raise ValueError('Invalid publisher pause list')
    return results.copy(), set(PAUSED_HOSTS).union(blocked)


def save_checkpoint(path, snapshot, results, blocked, revisions=None):
    payload = dict(snapshot=snapshot, statuses=results, blocked=sorted(blocked), revisions=revisions or {})
    restore_checkpoint(payload)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload), encoding='utf-8')
    temporary.replace(path)


def reading_candidates(rows, reports, results, revisions, blocked):
    """Offline shortlist only. Recheck the article body and live priority at dispatch."""
    eligible = []
    counts = Counter()
    for row in rows:
        key = row['id']
        if results.get(key) != 'headline_and_body_match':
            continue
        entry = reports.get(key, {})
        host = reviewed_host(row.get('u'))
        if entry.get('live_waiting') is not False:
            counts['live_or_unknown'] += 1
        elif not host or host in blocked:
            counts['held_host'] += 1
        elif row.get('nx') or row.get('uv') or entry.get('settled_plan') != 'needs_article_check':
            counts['other_plan'] += 1
        elif not revisions.get(key) or revisions[key] != entry.get('article_revision') or revisions[key] != article_revision(row):
            counts['unverified_version'] += 1
        else:
            counts['eligible'] += 1
            eligible.append(row)
    return eligible, counts


def reading_batch(shortlist, blocked, claimed, limit):
    """One report per publisher. Both saved and unresolved claims stay out."""
    if type(limit) is not int or limit < 0:
        raise ValueError('Invalid reading limit')
    selected = []
    hosts = set(blocked)
    seen = set(claimed)
    ordered = sorted(shortlist, key=lambda item: (item['d'], item['id']))
    # Conflicting copies cannot safely claim a slot, even if the older copy looks eligible.
    seen.update(row['id'] for row in ordered if row.get('nx') or row.get('uv'))
    for row in ordered:
        if len(selected) >= limit:
            break
        host = reviewed_host(row.get('u'))
        if host and host not in hosts and row['id'] not in seen:
            selected.append(row)
            hosts.add(host)
            seen.add(row['id'])
    return selected


def publisher_holds(database):
    """Keep publisher restrictions across report versions and quota days."""
    path = Path(database).with_name('publisher-holds.json')
    if not path.exists():
        return path, {}, set()
    payload = json.loads(path.read_text(encoding='utf-8'))
    statuses, hosts = restore_checkpoint(payload)
    if set(statuses.values()) != {'access_check'} or not payload['blocked']:
        raise ValueError('Invalid publisher hold checkpoint')
    return path, statuses, hosts


def plan_resume(database, shortlist, blocked, budget):
    """Read one consistent checkpoint before selecting pages. Dispatch still rechecks live demand."""
    import llm
    import sqlite3
    from contextlib import closing
    from v4_archive import GeminiBudget, form_revision
    if not isinstance(budget, GeminiBudget):
        raise ValueError('Missing verified Gemini budget')
    uri = Path(database).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute('BEGIN')
        limits = budget.limits(db, read_only=True)
        if not limits:
            return []
        day, model, free = limits
        reserved = budget.reserved(db, day, model)
        bound = db.execute('SELECT revision FROM archive_forms WHERE version=?', (llm.VERSION,)).fetchone()
        if bound != (form_revision(),):
            raise ValueError('Cannot resume an unverified archive form')
        claimed = {key for key, in db.execute('SELECT report FROM readings WHERE version=?', (llm.VERSION,))}
    _, _, holds = publisher_holds(database)
    return reading_batch(shortlist, set(blocked) | holds, claimed, min(5, max(0, free - reserved)))


def read_prepared_batch(database, batch, reports, pages, model, fetch_forms, *,
                        checkpoint, can_spend, blocked, snapshot):
    """Use already supplied pages only. Stop the batch when live work takes priority."""
    hosts = [reviewed_host(row.get('u')) for row in batch]
    if (checkpoint is None or not isinstance(blocked, set) or len(batch) > 5
            or None in hosts or len(set(hosts)) != len(batch)
            or len({row['id'] for row in batch}) != len(batch)):
        raise ValueError('Invalid prepared article batch')
    hold_path, held_reports, holds = publisher_holds(database)
    blocked.update(holds)
    outcomes = {}
    for row in batch:
        key = row['id']
        state, _ = read_checked_article(database, row, reports.get(key, {}), pages.get(key),
                                        model, fetch_forms, checkpoint=checkpoint, can_spend=can_spend,
                                        blocked=blocked, snapshot=snapshot)
        outcomes[key] = state
        if state == 'access_check':
            blocked.add(reviewed_host(row['u']))
            held_reports[key] = state
            save_checkpoint(hold_path, snapshot, held_reports, blocked)
            break
        if state == 'deferred':
            break
    return outcomes


def reading_states(database, version, *, revision=None):
    """Distinguish saved answers from held claims without creating a checkpoint."""
    import sqlite3
    from contextlib import closing
    from v4_archive import restored_answer, compatible_form
    uri = Path(database).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute('BEGIN')
        states = {key: restored_answer(raw, version)
                  for key, raw in db.execute('SELECT report, answer FROM readings WHERE version=?', (version,))}
        if revision is None:
            return states
        bound = (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_forms'").fetchone()
                 and db.execute('SELECT revision FROM archive_forms WHERE version=?', (version,)).fetchone())
        return {key: answer if bound == (revision,) and compatible_form(answer, revision) else None
                for key, answer in states.items()}


def reading_claims(database, version):
    return set(reading_states(database, version))


def rehearse_restart(shortlist, blocked):
    """Offline only. Use disposable claims and synthetic answers, with no article text."""
    from tempfile import TemporaryDirectory
    from shutil import copyfile
    from v4_archive import process_report
    calls = set()
    rounds = []
    with TemporaryDirectory() as folder:
        active = Path(folder) / 'simulation.sqlite'
        saved = Path(folder) / 'simulation-checkpoint.sqlite'
        def checkpoint(path):
            copyfile(path, saved)
        def simulate(row):
            if row['id'] in calls:
                raise ValueError('Repeated simulated reading')
            calls.add(row['id'])
            return dict(ok=True, v=1)
        while len(calls) < len(shortlist):
            if rounds:
                copyfile(saved, active)
                states = reading_states(active, 1)
                claimed = set(states)
                if claimed != calls or any(answer != dict(ok=True, v=1) for answer in states.values()):
                    raise ValueError('Saved reading claims do not reconcile')
            else:
                claimed = set()
            batch = reading_batch(shortlist, blocked, claimed, 5)
            if not batch:
                raise ValueError('Simulated reading queue did not advance')
            for row in batch:
                outcome, _ = process_report(active, {'id': row['id']}, 1, simulate, checkpoint=checkpoint)
                if outcome != 'saved':
                    raise ValueError('Simulated reading failed')
            rounds.append(len(batch))
        if calls and reading_states(saved, 1) != {key: dict(ok=True, v=1) for key in calls}:
            raise ValueError('Final simulated checkpoint did not reconcile')
    return rounds


def current_matches(reports, results, revisions):
    """Exclude legacy samples and changed reports from cumulative coverage."""
    return {key for key, entry in reports.items()
            if entry.get('shares_counted_case_with_paused') is True
            and entry.get('settled_plan') == 'needs_article_check'
            and entry.get('live_waiting') is False
            and results.get(key) == 'headline_and_body_match'
            and entry.get('article_revision')
            and revisions.get(key) == entry['article_revision']}


def alternate_counts(events, reports, ids):
    plan = {key: item.get('settled_plan') for key, item in reports.items()
            if key in ids or item.get('settled_plan') == 'publisher_paused'}
    counts, linked = paused_overlap(events, plan)
    if linked != ids:
        raise ValueError('Unexpected alternate article selection')
    return dict(articles=len(ids), cases=counts['counted_cases'].get('with_candidate', 0),
                paused_reports=counts['paused_reports']['with_candidate'])


def selected_profiles(events, reports, rows, selected):
    index = {row['id']: row for row in rows}
    paused = {key for key, entry in reports.items() if entry.get('settled_plan') == 'publisher_paused'}
    profiles = []
    for event in events:
        if event.get('uv') or event.get('orphan'):
            continue
        keys = {r['id'] for r in event['reports']}
        if keys & selected and keys & paused:
            found = [index[k] for k in keys if k in index]
            profiles.append(dict(paused=len(keys & paused), total=len(keys), indexed=len(found),
                                 publication_days=len({r['d'][:10] for r in found if r.get('d')}),
                                 feeds=len({r['s'] for r in found if r.get('s')})))
    return sorted(profiles, key=lambda item: -item['paused'])


def archive_availability(reports, results, revisions):
    """Report availability only, never infer a completed reading from a body match."""
    groups = {}
    totals = Counter()
    for key, entry in reports.items():
        source = entry['sources'].get('incidents')
        if not source:
            continue
        plan = entry.get('settled_plan')
        if entry.get('live_waiting'):
            status = 'live'
        elif plan == 'publisher_paused':
            status = 'paused'
        elif plan != 'needs_article_check':
            status = 'other'
        elif key not in results:
            status = 'unchecked'
        elif not revisions.get(key) or revisions[key] != entry.get('article_revision'):
            status = 'unverified_version'
        elif results[key] == 'headline_and_body_match':
            status = 'matched'
        else:
            status = 'other_result'
        groups.setdefault((source['year'], source['bucket']), Counter())[status] += 1
        totals[status] += 1
    return groups, totals


def other_reasons(reports, rows):
    reasons = Counter()
    for key, row in rows.items():
        entry = reports[key]
        plan = entry.get('settled_plan')
        if entry.get('live_waiting') or plan in ('publisher_paused', 'needs_article_check'):
            continue
        if not plan:
            plan = ('excluded' if row.get('nx') else 'unverified' if row.get('uv')
                    else 'no_accepted_decision')
        reasons[plan] += 1
    return reasons


def revision_holds(reports, results, revisions):
    """Explain stale checks without promoting them to current article matches."""
    counts = Counter()
    for key, status in results.items():
        entry = reports.get(key, {})
        if (not entry.get('sources', {}).get('incidents') or entry.get('live_waiting')
                or entry.get('settled_plan') != 'needs_article_check'):
            continue
        if not revisions.get(key):
            reason = 'missing_saved_revision'
        elif not entry.get('article_revision'):
            reason = 'missing_current_revision'
        elif revisions[key] != entry['article_revision']:
            reason = 'changed_record'
        else:
            continue
        outcome = 'match' if status == 'headline_and_body_match' else 'redirect' if status == 'redirect' else 'other'
        counts[reason + '_' + outcome] += 1
    return counts


def coverage_rollups(groups, totals):
    """Count each report once per dimension, with the article-check queue explicit."""
    dimensions = {'year': {}, 'category': {}}
    for (year, category), counts in groups.items():
        for axis, label in [('year', year), ('category', category)]:
            dimensions[axis].setdefault(label, Counter()).update(counts)
    for values in dimensions.values():
        if sum(values.values(), Counter()) != totals:
            raise ValueError('Coverage breakdown does not reconcile')
    return dimensions


def availability_view(reports, rows, blocked):
    """Apply newer checkpoint pauses to the inventory without changing its saved decisions."""
    view = reports.copy()
    for row in rows:
        key = row['id']
        entry = reports[key]
        if (entry.get('settled_plan') == 'needs_article_check'
                and reviewed_host(row.get('u')) in blocked):
            view[key] = dict(entry, settled_plan='publisher_paused')
    return view


def export_availability(groups, columns, totals):
    """Export only aggregate counts and validate the file as another reader sees it."""
    import csv
    path = Path('archive-availability.csv')
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['publication_year','category',*columns,'reports'])
        for (year, category), counts in sorted(groups.items()):
            if not all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_-]*', str(key)) for key in (year, category)):
                raise ValueError('Unexpected availability label')
            writer.writerow([year, category, *(counts[k] for k in columns), sum(counts.values())])
    with path.open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len(groups)
    assert len({(row['publication_year'], row['category']) for row in rows}) == len(groups)
    assert all(sum(int(row[k]) for k in columns) == int(row['reports']) for row in rows)
    assert all(sum(int(row[k]) for row in rows) == totals[k] for k in columns)


def write_availability(reports, results, revisions, rows, blocked):
    reports = availability_view(reports, rows, blocked)
    index = {row['id']: row for row in rows}
    expected = len(index)
    reasons = other_reasons(reports, index)
    groups, totals = archive_availability(reports, results, revisions)
    holds = revision_holds(reports, results, revisions)
    if sum(holds.values()) != totals['unverified_version']:
        raise ValueError('Unverified article checks do not reconcile')
    print('::notice title=Archive revision holds::' + json.dumps(holds))
    print('::notice title=Archive current availability::' + json.dumps(totals))
    columns = ('live', 'paused', 'unchecked', 'unverified_version', 'matched', 'other_result', 'other')
    if (sum(totals.values()) != expected or sum(groups.values(), Counter()) != totals
            or sum(reasons.values()) != totals['other']):
        raise ValueError('Article availability does not reconcile')
    export_availability(groups, columns, totals)
    for axis, values in coverage_rollups(groups, totals).items():
        for label, counts in sorted(values.items()):
            print('Archive coverage ' + axis + ' ' + json.dumps([label, sum(counts.values()),
                  *[counts[k] for k in columns]]))
    with open(os.getenv('GITHUB_STEP_SUMMARY', os.devnull), 'a', encoding='utf-8') as summary:
        print('\n### Archive article availability by publication year and category\n', file=summary)
        print('A match records article availability only. Other plans include reports outside this check.\n', file=summary)
        print('| Year | Category | Live queue | Paused | Unchecked | Unverified version | Matched | Other result | Other plan | Total |', file=summary)
        print('|---|---|' + '---:|' * 8, file=summary)
        for (year, bucket), counts in sorted(groups.items()):
            category = re.sub(r'[^a-zA-Z0-9_-]', '', bucket)
            print(f'| {year} | {category} | ' + ' | '.join(str(counts[k]) for k in columns)
                  + f' | {sum(counts.values())} |', file=summary)
        print('| All | All | ' + ' | '.join(str(totals[k]) for k in columns) + f' | {expected} |', file=summary)
        print('\n### Reports outside the article check\n', file=summary)
        for reason, count in sorted(reasons.items()):
            print(f"- {reason.replace('_', ' ').capitalize()} — {count}", file=summary)
    print('::notice title=Article inventory totals::' + json.dumps(dict(totals, other_plans=reasons)))


def sample_summary(rows, results, revisions, candidates):
    """Count saved outcomes by feed without treating older samples as verified."""
    counts = {}
    for row in rows:
        key = row['id']
        if key not in results:
            continue
        feed = counts.setdefault(row['s'], Counter())
        feed['saved'] += 1
        if results[key] == 'redirect':
            feed['redirects'] += 1
        if revisions.get(key) == article_revision(row):
            feed['unchanged'] += 1
            if results[key] == 'redirect':
                feed['unchanged_redirects'] += 1
    for _, row in candidates:
        counts.setdefault(row['s'], Counter())['remaining'] += 1
    return counts


def paired_redirect_holds(summary):
    """Defer repeated redirects for this diagnostic only. Never follow redirects."""
    return {feed for feed, counts in summary.items()
            if counts.get('unchanged_redirects', 0) >= 2
            and counts.get('redirects') == counts.get('saved')}


def paired_candidates(events, reports, rows, candidates):
    """Narrow diagnostic sample only. Publication day does not establish incident day."""
    index = {row['id']: row for row in rows}
    paused = {key for key, entry in reports.items() if entry.get('settled_plan') == 'publisher_paused'}
    eligible, excluded = set(), set()
    for event in events:
        keys = {r['id'] for r in event['reports']}
        if event.get('uv') or event.get('orphan') or len(keys) != 2 or len(keys & paused) != 1:
            excluded.update(keys)
            continue
        pair = [index.get(key, {}) for key in keys]
        if (all(r.get('s') and r.get('d') for r in pair)
                and pair[0]['s'] != pair[1]['s'] and pair[0]['d'][:10] == pair[1]['d'][:10]):
            excluded.update(eligible & keys)
            eligible.update(keys)
        else:
            excluded.update(keys)
    eligible.difference_update(excluded)
    return [(host, row) for host, row in candidates if row['id'] in eligible]


def case_date_evidence(pair):
    """Compare explicit processed dates separately from the saved reader forms."""
    dates = [engine.valid_day(row.get('i')) if row.get('ip') else '' for row in pair]
    if not all(dates):
        return 'unstated'
    if dates[0] == dates[1]:
        return 'same'
    if any(row.get('k') == 'f' or row.get('stage') == 'arrest' for row in pair):
        return 'different_followup_or_arrest'
    return 'different_other'


def pair_consistency(events, reports, rows, candidates, verdicts=None):
    """Audit saved assertions only. Different station strings can be aliases."""
    index = {row['id']: row for row in rows}
    keys = {row['id'] for _, row in candidates}
    def fields(key):
        field = {'primary': 'L', 'second': 'L2', 'expert': 'X'}.get(reports[key].get('decision_basis'))
        decision = index[key].get(field) or {}
        if decision.get('ok') is not True:
            return '', ''
        station = decision.get('ps')
        name = ' '.join(station.casefold().split()) if isinstance(station, str) else ''
        day = engine.valid_day(decision.get('dt')) if decision.get('dc') is True else ''
        return day, name
    counts = Counter()
    review, incomplete = set(), set()
    for event in events:
        ids = {row['id'] for row in event['reports']}
        selected = ids & keys
        if not selected:
            continue
        if len(ids) != 2 or len(selected) != 1:
            raise ValueError('Expected a single paired candidate')
        left, right = map(fields, ids)
        counts['pairs'] += 1
        if not all(left + right):
            incomplete.update(selected)
        if left[0] and right[0] and left[0] != right[0]:
            from datetime import date
            counts['processed_' + case_date_evidence([index[key] for key in ids])] += 1
            gap = abs((date.fromisoformat(left[0]) - date.fromisoformat(right[0])).days)
            counts['one_day' if gap == 1 else 'two_to_seven_days' if gap <= 7 else 'over_week'] += 1
        for label, a, b in zip(('date', 'station'), left, right):
            outcome = 'missing' if not a or not b else 'same' if a == b else 'different'
            counts[label + '_' + outcome] += 1
            if outcome == 'different':
                review.update(selected)
        if verdicts is not None:
            verdict = verdicts.get('|'.join(sorted(ids)))
            label = ('expert_same' if verdict == 'same' else 'expert_diff' if verdict == 'diff'
                     else 'fast_same' if verdict is True else 'fast_diff' if verdict is False else 'unknown')
            status = ('review' if selected & review else 'incomplete' if selected & incomplete else 'agree')
            counts[status + '_' + label] += 1
    if counts['pairs'] != len(keys):
        raise ValueError('Unreconciled paired candidates')
    counts['review'] = len(review)
    counts['incomplete_only'] = len(incomplete - review)
    counts['both_agree'] = len(keys - review - incomplete)
    return counts, review | incomplete


def observe_links(build, pair):
    """Record positive predicate names only, never arguments or report text."""
    names = {'victim_link', 'accused_link', 'figure_link', 'event_link', 'recovery_link'}
    seen = set()
    def record(frame, event, result):
        if (event == 'return' and frame.f_code.co_name in names
                and frame.f_code.co_filename == build.__code__.co_filename and result):
            seen.add(frame.f_code.co_name)
    previous = sys.getprofile()
    try:
        sys.setprofile(record)
        events, _ = build(pair, vec=None, verdicts={})
    finally:
        sys.setprofile(previous)
    return events, seen


def shared_number_kind(pair):
    import cases
    def figures(row):
        tokens = row.get('f')
        if tokens is None:
            tokens = engine.fingerprint(row['t'])
        return {token for token in tokens if cases.distinctive(token)}
    common = figures(pair[0]) & figures(pair[1])
    if not common:
        return 'none'
    if all(t.isdigit() and 1900 <= int(t) <= 2099 for t in common):
        return 'year_like_only'
    return 'sum' if any(engine.is_sum(t) for t in common) else 'other_number'


def name_strength(left, right, rare):
    if engine.names_meet(left, right, set()):
        return 'multiple_words'
    if engine.names_meet(left, right, rare):
        return 'one_rare_word'
    return 'not_reproduced'


def isolated_replay(included, index, verdicts):
    """Counterfactual on two rows only. No vectors, model calls or publication."""
    from copy import deepcopy
    import cases
    counts = Counter()
    categories = {category['id'] for category in engine.CATS}
    readings = {key: engine.best_reading(row) or {} for key, row in index.items()
                if row.get('c') in categories and not row.get('nx')}
    frequency = Counter(token for reading in readings.values() for role in ('vn', 'an')
                        for name in reading.get(role) or [] for token in set(name))
    rare = {token for token, number in frequency.items() if number <= cases.RARE_TOKEN}
    for event in included:
        ids = sorted({row['id'] for row in event['reports']})
        pair = [index[key] for key in ids]
        key = cases.pair_key(*ids)
        inspect_pair = key not in verdicts and case_date_evidence(pair).startswith('different')
        signals = set()
        def together(saved):
            if inspect_pair:
                built, positive = observe_links(cases.build, deepcopy(pair))
                signals.update(positive)
            else:
                built, _ = cases.build(deepcopy(pair), vec=None, verdicts=saved)
            return any({row['id'] for row in item['reports']} == set(ids) for item in built)
        rules = together({})
        direct = together({key: verdicts[key]}) if key in verdicts else rules
        outcome = ('both' if rules and direct else 'rules_only' if rules else
                   'direct_only' if direct else 'neither')
        counts[outcome] += 1
        if case_date_evidence(pair).startswith('different'):
            counts['date_' + outcome] += 1
            if key not in verdicts:
                counts['date_no_verdict_' + outcome] += 1
                if rules:
                    counts['observed_' + ('+'.join(sorted(signals)) or 'none')] += 1
                    gap = abs(engine.day_of(pair[0]['i']) - engine.day_of(pair[1]['i']))
                    counts['gap_' + ('one' if gap == 1 else 'two' if gap == 2 else 'longer')] += 1
                    if 'figure_link' in signals:
                        counts['number_' + shared_number_kind(pair)] += 1
                    if 'victim_link' in signals:
                        left, right = [readings.get(k, {}).get('vn') or [] for k in ids]
                        strength = name_strength(left, right, rare)
                        counts['name_' + strength] += 1
                        if gap > 2:
                            counts['long_name_' + strength] += 1
                    if gap > 2:
                        counts['long_' + case_date_evidence(pair)] += 1
                        counts['long_' + ('over_week' if gap > 7 else 'within_week')] += 1
                        counts['long_' + ('same_category' if pair[0].get('c') == pair[1].get('c')
                                          else 'different_category')] += 1
                        counts['long_signal_' + ('+'.join(sorted(signals)) or 'none')] += 1
    assert sum(counts[k] for k in ('both', 'rules_only', 'direct_only', 'neither')) == len(included)
    return counts


def all_two_report_cases(events, rows, verdicts):
    """Independent of article availability. Count only unique two-report cases."""
    from v4_queue import reading_basis
    index = {row['id']: row for row in rows}
    frequency = Counter(key for event in events for key in {r['id'] for r in event['reports']})
    included, candidates, basis = [], [], {}
    excluded = 0
    for event in events:
        ids = {row['id'] for row in event['reports']}
        if len(ids) != 2 or event.get('uv') or event.get('orphan'):
            continue
        if any(key not in index or frequency[key] != 1 for key in ids):
            excluded += 1
            continue
        for key in ids:
            basis[key] = dict(decision_basis=reading_basis(index[key]))
        included.append(event)
        candidates.append((None, index[min(ids)]))
    counts, _ = pair_consistency(included, basis, rows, candidates, verdicts)
    if included:
        print('::notice title=Article isolated replay::' +
              json.dumps(isolated_replay(included, index, verdicts)))
    counts['missing_or_reused'] = excluded
    return counts


def review_holds(rows, events, results=None):
    """Hold an entire case when any headline is unavailable or potentially sensitive."""
    index = {row['id']: row for row in rows}
    sensitive = re.compile(r'minor|child|juvenile|student|school|girl|boy|teen|rape|sexual|molest|'
                           r'अल्पवयीन|मुलग|मुली|विद्यार्थ|बलात्कार|विनयभंग|लैंगिक', re.I)
    held = {k for k,status in (results or {}).items() if status == 'review_hold'}
    for event in events:
        ids = {r['id'] for r in event['reports']}
        if (held.intersection(ids) or event.get('c') == 'missing_person' or any(
                not index.get(k, {}).get('t') or index[k].get('uv') or index[k].get('nx')
                or index[k].get('c') == 'missing_person' or sensitive.search(index[k]['t']) for k in ids)):
            held.update(ids)
    return held


def review_exclusions():
    from v4_capacity_sample import distinct_schedule
    from v4_form_probe import BLIND_ID, ROLE_ID, PROPERTY_ID, TEMPLE_ID, ALANDI_ID
    reserved = {key for batch in distinct_schedule().values() for key, _ in batch}
    return reserved | {'8o7ukk', '1spf386', '106po6z', 'yys466', '1fxfc4h',
                       BLIND_ID, ROLE_ID, PROPERTY_ID, TEMPLE_ID, ALANDI_ID}


def review_sample(rows, events, keys):
    """Prioritize property reports for manual review. Never return text or provider answers."""
    index = {row['id']: row for row in rows}
    held = review_holds(rows, events)
    topic = re.compile(r'burglary|theft|stolen|stole|housebreak|चोरी|घरफोडी', re.I)
    sample = {}
    for key in sorted(set(keys) - held):
        row = index[key]
        host = reviewed_host(row.get('u'))
        if host and topic.search(row['t']) and re.fullmatch('[a-z0-9]{1,16}', key):
            sample.setdefault(host, key)
    return sample, len(held.intersection(keys))


def property_source(inventory, rows, events, excluded, blocked, current):
    """Authorize only the reviewed paraphrase, never an unchecked article body."""
    from v4_form_probe import PROPERTY_ID, PROPERTY_URL, REVIEW_HOLDS, blind_pool
    candidates = [row for row in rows if row['id'] == PROPERTY_ID]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    entry = inventory['reports'].get(PROPERTY_ID, {})
    host = reviewed_host(row.get('u'))
    if (not host or host in blocked or row.get('u') != PROPERTY_URL
            or entry.get('live_waiting') is not False
            or entry.get('settled_plan') != 'needs_article_check'
            or entry.get('article_revision') != article_revision(row)):
        return None
    groups = blind_pool(events, candidates, excluded, holds=REVIEW_HOLDS)
    if groups.get('review') != [PROPERTY_ID]:
        return None
    sample, flagged = review_sample(rows, events, [PROPERTY_ID])
    if flagged or sample.get(host) != PROPERTY_ID or current(inventory['snapshot']) is not True:
        return None
    return dict(id=PROPERTY_ID, u=row['u'], independent=True, current=True, live_waiting=False)


def independent_selection(events, rows, candidates, checked, reserved):
    """Choose one unexposed case per publisher without reading provider answers."""
    from v4_form_probe import REVIEW_HOLDS, blind_pool
    holds = dict(REVIEW_HOLDS, sensitive=review_holds(rows, events) | REVIEW_HOLDS['sensitive'])
    excluded = set(checked) | set(reserved)
    pool = blind_pool(events, [row for _,row in candidates], excluded, holds=holds)
    eligible = set(pool.get('review', []))
    selected = {}
    for host, row in candidates:
        if row['id'] in eligible:
            selected.setdefault(host, row)
    ids = {r['id'] for r in selected.values()}
    assert len(ids) == len(selected)
    assert ids.isdisjoint(holds['sensitive'] | excluded)
    for event in events:
        members = {r['id'] for r in event['reports']}
        if ids & members:
            assert len(ids & members) == 1 and members.isdisjoint(excluded | holds['sensitive'])
    return selected


def unavailable_publishers(rows, results):
    """Keep a 503 out of subsequent sampling until reviewed, without losing saved matches."""
    return {host for row in rows if results.get(row['id']) == 'http_503'
            and (host := reviewed_host(row.get('u')))}


def uncovered_selection(events, reports, matched, candidates):
    """Prefer cases with more paused reports, using oldest first to break ties."""
    paused = {key for key, entry in reports.items() if entry.get('settled_plan') == 'publisher_paused'}
    memberships, weights = {}, {}
    for index, event in enumerate(events):
        if event.get('uv') or event.get('orphan'):
            continue
        ids = {item['id'] for item in event['reports']}
        if not ids & paused:
            continue
        weights[index] = len(ids & paused)
        for key in ids:
            memberships.setdefault(key, set()).add(index)
    covered = {i for key in matched for i in memberships.get(key, ())}
    def priority(pair):
        return -sum(weights[i] for i in memberships[pair[1]['id']])
    selected = {}
    for host, row in sorted(candidates, key=priority):
        cases = memberships[row['id']]
        if host not in selected and cases.isdisjoint(covered):
            selected[host] = row
            covered.update(cases)
    return selected


def availability_checkpoint(folder):
    """Keep article matches intact while enforcing holds from later reading attempts."""
    path = folder / 'article-status.json'
    prior = json.loads(path.read_text(encoding='utf-8'))
    results, blocked = restore_checkpoint(prior)
    _, challenged, holds = publisher_holds(path)
    blocked.update(holds)
    # Never give a previously unrecorded challenged ID a fresh check under another URL.
    for key in challenged:
        results.setdefault(key, 'access_check')
    return results, blocked, prior.get('revisions', {})


def run(dry_run=False, *, restore_versions=False):
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test' or os.environ.get('GITHUB_RUN_ATTEMPT') != '1':
        raise RuntimeError('Requires first attempt on engine-test')
    inventory = json.loads(Path('archive-inventory.json').read_text())
    snapshot = inventory['snapshot']
    if snapshot != subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip():
        raise RuntimeError('Stale inventory')
    rows = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json']))
    results, blocked, revisions = availability_checkpoint(Path('previous-articles'))
    if not isinstance(revisions, dict) or any(
            key not in results or not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value)
            for key, value in revisions.items()):
        raise ValueError('Invalid article revisions')
    if restore_versions:
        from v4_article_history import compare_checkpoint
        if dry_run:
            raise ValueError('Separate version recovery from dry runs')
        additions = compare_checkpoint(inventory, rows, results, revisions, blocked)
        assert not additions.keys() & revisions.keys()
        assert all(results[k] == 'headline_and_body_match' and
                   inventory['reports'][k]['article_revision'] == digest for k,digest in additions.items())
        merged = revisions | additions
        write_availability(inventory['reports'], results, merged, rows, blocked)
        if additions:
            save_checkpoint(Path('article-status.json'), snapshot, results, blocked, merged)
        print('::notice title=Archive version recovery::' + json.dumps(dict(
            restored=len(additions), saved_checks=len(results), held_publishers=len(blocked),
            article_requests=0, provider_requests=0)))
        return
    selected, candidates = {}, []
    unavailable = unavailable_publishers(rows, results)
    print('::notice title=Unavailable publishers::' + str(len(unavailable)))
    alternate = os.environ.get('ALTERNATE_ARTICLES') == 'true'
    independent = os.environ.get('INDEPENDENT_ARTICLES') == 'true'
    if independent and alternate:
        raise ValueError('Select a single sampling strategy')
    for row in sorted(rows, key=lambda r: (r['d'], r['id'])):
        entry = inventory['reports'][row['id']]
        if alternate and entry.get('shares_counted_case_with_paused') is not True:
            continue
        if (row.get('nx') or row.get('uv') or row['id'] in results
                or entry.get('settled_plan') != 'needs_article_check' or entry.get('live_waiting') is not False):
            continue
        if entry.get('article_revision') != article_revision(row):
            raise ValueError('Rebuild inventory before checking a changed report')
        host = reviewed_host(row.get('u'))
        if host and host not in blocked and host not in unavailable:
            if alternate or independent:
                candidates.append((host, row))
            else:
                selected.setdefault(host, row)
    if independent:
        events = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/events.json']))
        feeds = paired_redirect_holds(sample_summary(rows, results, revisions, candidates))
        candidates = [(host,r) for host,r in candidates if r['s'] not in feeds]
        selected = independent_selection(events, rows, candidates, results, review_exclusions())
        print('::notice title=Independent selection::' + json.dumps(dict(
            candidates=len(candidates), selected=len(selected), redirect_holds=len(feeds))))
    if alternate:
        events = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/events.json']))
        reports = inventory['reports']
        if os.environ.get('ARTICLE_PAIRS') == 'true':
            candidates = paired_candidates(events, reports, rows, candidates)
            print(f'Article pair candidates: {len(candidates)}')
            verdicts = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/pairs4.json']))
            print('::notice title=Article all two-report cases::' +
                  json.dumps(all_two_report_cases(events, rows, verdicts)))
            matched = current_matches(reports, results, revisions)
            prior_pairs = paired_candidates(events, reports, rows,
                                            [(None, row) for row in rows if row['id'] in matched])
            prior_counts, _ = pair_consistency(events, reports, rows, prior_pairs, verdicts)
            prior_counts['outside_pair_sample'] = len(matched) - len(prior_pairs)
            print('::notice title=Article prior pairs::' + json.dumps(prior_counts))
            consistency, review = pair_consistency(events, reports, rows, candidates, verdicts)
            print('::notice title=Article pair consistency::' + json.dumps(consistency))
            candidates = [(host, row) for host, row in candidates if row['id'] not in review]
            summary = sample_summary(rows, results, revisions, candidates)
            print('Article feed sample: ' + json.dumps(summary, sort_keys=True))
            holds = paired_redirect_holds(summary)
            print('Article paired redirect holds: ' +
                  json.dumps({feed: summary[feed].get('remaining', 0) for feed in sorted(holds)}))
            candidates = [(host, row) for host, row in candidates if row['s'] not in holds]
        selected = uncovered_selection(events, reports, current_matches(reports, results, revisions), candidates)
        counts = alternate_counts(events, inventory['reports'], {row['id'] for row in selected.values()})
        print('::notice title=Article alternate selections::' + json.dumps(counts))
        profiles = selected_profiles(events, reports, rows, {row['id'] for row in selected.values()})
        print('Article case sizes: ' + json.dumps(profiles))
        def coverage():
            ids = current_matches(inventory['reports'], results, revisions)
            print('::notice title=Article verified revisions::' +
                  json.dumps(alternate_counts(events, inventory['reports'], ids)))
        if dry_run:
            coverage()
    if dry_run:
        write_availability(inventory['reports'], results, revisions, rows, blocked)
        from v4_article_history import compare_checkpoint
        compare_checkpoint(inventory, rows, results, revisions, blocked)
        shortlist, reasons = reading_candidates(rows, inventory['reports'], results, revisions, blocked)
        if len({row['id'] for row in shortlist}) != len(shortlist):
            raise ValueError('Duplicate article reading candidate')
        reasons['publishers'] = len({reviewed_host(row['u']) for row in shortlist})
        reasons['simulated_batches'] = rehearse_restart(shortlist, blocked)
        print('::notice title=Article reading shortlist::' + json.dumps(reasons))
        # Keep model answers, article text and links out of the blind review index.
        keys = sorted(row['id'] for row in shortlist if re.fullmatch('[a-z0-9]{1,16}', row['id']))
        print('::notice title=Blind article candidates::' + str(len(keys)))
        if alternate:
            from v4_form_probe import blind_eligible, blind_pool, BLIND_ID, BLIND_URL, ROLE_ID
            from v4_form_probe import REVIEW_HOLDS, PROPERTY_ID
            excluded = review_exclusions()
            holds = dict(REVIEW_HOLDS, sensitive=review_holds(rows, events, results) | REVIEW_HOLDS['sensitive'])
            pool = blind_pool(events, shortlist, excluded, holds=holds)
            # Review-only inventory. Never dispatch unchecked articles.
            pending = [r for r in rows if r['id'] not in results
                       and reports[r['id']].get('settled_plan') == 'needs_article_check'
                       and reports[r['id']].get('live_waiting') is False
                       and reports[r['id']].get('article_revision') == article_revision(r)
                       and reviewed_host(r.get('u')) and reviewed_host(r['u']) not in blocked]
            pending_pool = blind_pool(events, pending, excluded | set(keys), holds=holds)
            assert holds['sensitive'].isdisjoint(pool.get('review', []))
            assert holds['sensitive'].isdisjoint(pending_pool.get('review', []))
            assert PROPERTY_ID not in pending_pool.get('review', [])
            assert sum(map(len, pending_pool.values())) == len(pending)
            for label, group in [('matched', pool), ('unchecked', pending_pool)]:
                sample, flagged = review_sample(rows, events, group.get('review', []))
                print('Blind property sample ' + label + ' ' + json.dumps(dict(publishers=len(sample), flagged=flagged)))
            print('::notice title=Blind article unchecked::' + json.dumps({k: len(v) for k, v in pending_pool.items()}))
            assert sorted(k for group in pool.values() for k in group) == keys
            print('::notice title=Blind article pool::' + json.dumps({k:len(v) for k,v in pool.items()}))
            approved = set(pool.get('review', []))
            review_index = {r['id']: reviewed_host(r['u']) for r in shortlist if r['id'] in approved}
            assert set(review_index) == approved and not set(review_index.values()).intersection(blocked | {None})
            print('Manual review candidates ' + json.dumps(review_index, sort_keys=True))
            from v4_form_probe import DECEMBER_KEYS, FOLLOWUP_SOURCES
            assert not set(DECEMBER_KEYS).intersection(FOLLOWUP_SOURCES)
            second = {row['id'] for row in shortlist if row['id'] in approved and row['id'] in FOLLOWUP_SOURCES
                      and row.get('u') == FOLLOWUP_SOURCES[row['id']]
                      and article_revision(row) == revisions[row['id']]}
            Path('followup-verification.json').write_text(json.dumps(dict(
                eligible=len(second), expected=len(FOLLOWUP_SOURCES), snapshot=snapshot,
                all_verified=second == set(FOLLOWUP_SOURCES))), encoding='utf-8')
            checked = {row['id'] for row in shortlist if row['id'] in approved and row['id'] in DECEMBER_KEYS
                       and row.get('u') == DECEMBER_KEYS[row['id']][0]
                       and article_revision(row) == revisions[row['id']]}
            Path('december-verification.json').write_text(json.dumps(dict(
                eligible=len(checked), expected=len(DECEMBER_KEYS), snapshot=snapshot,
                all_verified=checked == set(DECEMBER_KEYS))), encoding='utf-8')
            matches = [e for e in events if any(r['id'] == BLIND_ID for r in e['reports'])]
            print('::notice title=Blind article checks::' + json.dumps(dict(
                link=any(r['id'] == BLIND_ID and r.get('u') == BLIND_URL for r in shortlist),
                groups=[dict(reports=len(e['reports']), orphan=bool(e.get('orphan')),
                             pending=bool(e.get('uv'))) for e in matches])))
            print('::notice title=Blind article membership::' + snapshot[:8] + ' eligible=' +
                  str(blind_eligible(events, shortlist)))
        assert not any(row['id'] in results for row in selected.values())
        assert not blocked.intersection(selected)
        assert not unavailable.intersection(selected)
        print('Article live collector: ' +
              ('idle' if collector_idle() else 'defer AI until live collector is clear'))
        print('::notice title=Article remote revision::' +
              ('current' if current_inventory(snapshot) else 'deferred until fresh inventory'))
        print(f'::notice title=Article resume::{len(results)} saved, {len(blocked)} blocked publishers, '
              f'{len(selected)} new selections, zero requests')
        return
    opener = build_opener(StopRedirect())
    original = dict(results)
    held = set(blocked)
    def save():
        save_checkpoint(Path('article-status.json'), snapshot, results, blocked, revisions)
    latest = {}
    matched = set()
    save()
    for host, row in selected.items():
        assert host not in unavailable and row['id'] not in original
        if not current_inventory(snapshot):
            print('::notice title=Article remote revision::deferred until fresh inventory')
            break
        results[row['id']] = 'interrupted_review'
        revisions[row['id']] = article_revision(row)
        blocked.add(host)
        save()
        if independent:
            from v4_article_history import review_signals
            status = review_signals(row['u'], row.get('t') or '', opener=opener)['status']
        else:
            status = probe(row['u'], opener, row.get('t') or '')
        results[row['id']] = latest[row['s']] = status
        if status == 'headline_and_body_match':
            matched.add(row['id'])
        if status not in ('access_check', 'http_401', 'http_403', 'http_429'):
            blocked.remove(host)
        save()
    print('::notice title=Article availability::' + json.dumps(latest))
    if not held.issubset(blocked) or any(results.get(k) != v for k,v in original.items()):
        raise RuntimeError('Existing publisher holds or saved article checks changed')
    fresh = set(results) - original.keys()
    assert fresh <= {row['id'] for row in selected.values()} and len(fresh) <= len(selected)
    assert matched <= fresh and all(k in revisions for k in fresh)
    print('::notice title=Archive batch progress::' + json.dumps(dict(
        snapshot=snapshot, previous=len(original), checked=len(fresh), matched=len(matched),
        deferred=len(selected)-len(fresh), held_publishers=len(blocked), total=len(results))))
    write_availability(inventory['reports'], results, revisions, rows, blocked)
    if alternate:
        coverage()
        print('::notice title=Article alternate matches::' +
              json.dumps(alternate_counts(events, inventory['reports'], matched)))


if __name__ == '__main__':
    run(dry_run='--dry-run' in sys.argv, restore_versions='--restore-versions' in sys.argv)
