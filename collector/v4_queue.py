"""Build a text-free inventory from a single saved snapshot, with no provider calls."""
import hashlib
import json
import os
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit
import unicodedata
from urllib.request import Request, build_opener
from collections import Counter
from pathlib import Path

import engine
from v4_fraud_source_check import SamePublicationRedirect


HISTORY_SNAPSHOTS = ('9cf44bcca4c2bb22830fca2703656bb36d219377',
                     '2bca87b07350823afcf07c3dc02cc5013ad44e80')

STATIONS = (
    r'Nanded City|नांदेड सिटी|Baner|बाणेर|Kalepadal|काळेपडळ|Phursungi|Fursungi|फुरसुंगी|'
    r'Kharadi|खराडी|Ambegaon|आंबेगाव|Wagholi|वाघोली|Sant Tukaram Nagar|संत तुकाराम नगर|'
    r'Dapodi|दापोडी|Kalewadi|काळेवाडी|Bavdhan|बावधन|Loni\s?Kand|लोणीकंद|'
    r'Loni\s?Kalbhor|लोणी काळभोर|Uruli Kanchan|उरुळी कांचन'
)
STATION_MENTION = re.compile(r'(?<!\w)(' + STATIONS + r')\s+(?:police station|पोलीस ठाण|पोलिस ठाण)', re.I)
DISTRICT_MENTION = re.compile(r'\bPune district\b|पुणे जिल्ह', re.I)


def location_evidence(title, html):
    # Restrict this diagnostic to editorial fields. Paragraphs elsewhere can include unrelated stories.
    values = [title, engine.meta_of(html, 'og:description') or engine.meta_of(html, 'description') or '']
    for encoded in re.findall(r'"articleBody"\s*:\s*("(?:[^"\\]|\\.)*")', html):
        try:
            values.append(engine.strip(json.loads(encoded)))
        except ValueError:
            continue
    text = ' '.join(values)
    if STATION_MENTION.search(text):
        return 'station named'
    if DISTRICT_MENTION.search(text):
        return 'district named'
    if engine.locate(title, ' '.join(values[1:])):
        return 'recognised locality'
    return 'no match in checked fields'


REVIEW_HOSTS = frozenset({'timesofindia.indiatimes.com', 'www.esakal.com', 'www.hindustantimes.com'})
ARTICLE_HOSTS = REVIEW_HOSTS | {'indianexpress.com', 'www.punekarnews.in',
                                'punemirror.com', 'www.lokmat.com', 'pudhari.news',
                                'www.freepressjournal.in', 'marathi.abplive.com', 'www.dainikprabhat.com',
                                'punecitylive.in', 'www.loksatta.com', 'www.tv9marathi.com', 'www.mypunepulse.com'}
# Sakal access check in 50184808479. Indian Express 403 and Punekar News
# access check in 50250717536. Preserve pauses even without the prior artifact.
# Pune Times Mirror and Pudhari returned access checks in 50291584344.
# Free Press Journal returned an access check in 50293825554.
# Loksatta returned HTTP 403 in 50294228656 and Pune City Live in 50297013963.
# Times of India returned HTTP 403 in 50585290500. Do not retry archive requests.
PAUSED_HOSTS = frozenset({'timesofindia.indiatimes.com', 'www.esakal.com', 'indianexpress.com', 'www.punekarnews.in',
                          'punemirror.com', 'pudhari.news', 'www.freepressjournal.in', 'www.loksatta.com',
                          'punecitylive.in'})


def review_pages(candidates, seen, reports, by_title):
    hosts = REVIEW_HOSTS - PAUSED_HOSTS
    paused = set()
    opener = build_opener(SamePublicationRedirect())
    previous = json.loads(Path('previous/archive-inventory.json').read_text())['reports']
    location_only = os.getenv('LOCATION_REVIEW') == 'true'
    context_only = os.getenv('LOCATION_CONTEXT') == 'true'
    counts = {'retry': Counter(), 'recheck': Counter()}
    def group(rid):
        return 'recheck' if previous[rid].get('page_review') == 'excluded by current rules' else 'retry'

    for rid, entry in sorted(reports.items(), key=lambda pair: group(pair[0]) == 'recheck'):
        if entry.get('review_reason') != 'requires_page_evidence':
            continue
        prior = previous[rid].get('page_review')
        if context_only and prior not in ('station named', 'district named'):
            continue
        if location_only and not context_only and prior != 'no area found, and neither headline nor dateline says Pune':
            continue
        row = candidates[rid]
        url = urlsplit(row['u'])
        host = url.netloc
        if url.scheme != 'https' or host not in hosts:
            outcome = 'outside approved publications'
        elif host in paused:
            outcome = 'publisher paused'
        else:
            time.sleep(1)
            try:
                request = Request(row['u'], headers={'User-Agent': 'VIDRAKSH source evidence check'})
                with opener.open(request, timeout=10) as response:
                    html = response.read(2_000_000).decode(response.headers.get_content_charset() or 'utf-8', 'replace')
                title = engine.page_head(html)['title'] or ''
                if any(word in title.casefold() for word in ('captcha', 'just a moment', 'access denied', 'verify you are human')):
                    paused.add(host)
                    outcome = 'access check'
                elif not title or len(engine.page_text(html).strip()) < 120:
                    outcome = 'insufficient page evidence'
                elif context_only:
                    # Export only fixed grammatical cues and verified place names, never personal names.
                    pattern = re.compile(r'\b(?:in|at|from|of|near|outside|police|station|district|registered|'
                                         r'occurred|happened|reported|arrested|resides|resident|case|incident|accident|'
                                         r'killed|injured|found|lodged|investigation|village|taluka|Pune)\b|'
                                         r'जिल्ह्यातील|जिल्ह्यात|घटना|घडली|गुन्हा|दाखल|पोलीस|पोलिस|ठाण्यात', re.I)
                    contexts = []
                    for field, value in [('headline', title), ('description', engine.meta_of(html, 'og:description') or ''),
                                         ('article', ' '.join(json.loads(x) for x in re.findall(r'"articleBody"\s*:\s*("(?:[^"\\]|\\.)*")', html)))]:
                        for match in list(re.finditer(STATION_MENTION if prior == 'station named' else DISTRICT_MENTION, value))[:2]:
                            before = ' '.join(pattern.findall(value[max(0, match.start()-90):match.start()]))
                            after = ' '.join(pattern.findall(value[match.end():match.end()+90]))
                            contexts.append(f'{field} {before} [{match.group()}] {after}')
                    print(f'::notice title=Location lead {rid}::{host} ' + ' / '.join(contexts))
                    outcome = 'context checked'
                elif location_only:
                    outcome = location_evidence(title, html)
                elif (row['s'], title) in by_title:
                    outcome = 'same source and title'
                else:
                    date = engine.page_head(html)['date'] or engine.parse_date(row['d'])
                    trace = {}
                    result = engine.assess(title, row['u'], engine.page_text(html), date,
                                           row.get('home', True), True, trace=trace, ai=seen[rid].split('|')[0])
                    outcome = 'passes intake' if result else trace.get('why', 'unresolved').split(':')[0]
            except HTTPError as error:
                outcome = f'HTTP {error.code}'
                if error.code in (401, 403, 429):
                    paused.add(host)
            except (OSError, LookupError, ValueError):
                outcome = 'page unavailable'
                paused.add(host)
        entry['page_review'] = outcome
        counts[group(rid)][outcome] += 1
    if location_only:
        if sum(sum(group_counts.values()) for group_counts in counts.values()) != (6 if context_only else 154):
            raise ValueError('Location review cohort changed')
    elif sum(counts['retry'].values()) != 14 or sum(counts['recheck'].values()) != 182:
        raise ValueError('Candidate groups changed')
    print('::notice title=Newspaper review::' + json.dumps(counts))


def trace_flags(snapshot, candidates, incidents, seen, reports):
    """Use saved evidence only. Current rule outcomes cannot prove a historical decision."""
    by_title = {(row['s'], row['t']): row for row in incidents if row.get('t')}
    flagged = {rid for rid, entry in reports.items() if entry['state'] == 'incident_flag_needs_review'}
    prior = set()
    read = set()
    # Incident snapshots are line-oriented. Inspect changed records, never print their text.
    command = ['git', 'log', '--format=', '--no-renames', '-U0', HISTORY_SNAPSHOTS[0] + '^..' + snapshot,
               '--', 'data/incidents.json']
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        for line in process.stdout:
            if line[:1] not in (b'+', b'-') or not line[1:].lstrip().startswith(b'{'):
                continue
            row = json.loads(line[1:].strip().rstrip(b','))
            if row.get('id') in flagged:
                prior.add(row['id'])
                if row.get('L'):
                    read.add(row['id'])
        if process.wait():
            raise RuntimeError('Could not verify earlier incident snapshots')
    counts = Counter()
    for rid in flagged:
        row = candidates[rid]
        title_match = by_title.get((row['s'], row.get('t')))
        if rid in read:
            reason = 'previous_reading'
        elif rid in prior:
            reason = 'previous_record'
        elif title_match:
            reason = 'same_source_and_title'
            reports[rid]['matching_id'] = title_match['id']
        elif not engine.feed_of(row['s']):
            reason = 'unknown_feed'
        elif row.get('cand'):
            reason = 'requires_page_evidence'
        else:
            trace = {}
            result = engine.assess(row['t'], row['u'], row.get('x', ''), engine.parse_date(row['d']),
                                   row.get('home', False), trace=trace, ai=seen[rid].split('|')[0])
            if result:
                reason = 'passes_current_rules'
            else:
                reason = trace.get('why', 'unresolved').split(':')[0]
        reports[rid]['review_reason'] = reason
        counts[reason] += 1
    print('::notice title=Flag review::' + json.dumps(counts))


def archive_keys(row):
    url = urlsplit(row['u'])
    query = tuple((k, v) for k, v in parse_qsl(url.query, keep_blank_values=True)
                  if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid'))
    yield ('link', url.netloc.lower().removeprefix('www.'), url.path.rstrip('/'), query)
    title = ' '.join(unicodedata.normalize('NFC', row.get('t') or '').casefold().split())
    if title and row.get('s') and row.get('d'):
        yield ('headline', row['s'], row['d'][:10], title)


def reconcile_situations(snapshot, reports, candidates):
    by_url = {}
    by_key = {}
    matches = {}
    for rid, entry in reports.items():
        if entry.get('situation_archive_review') == 'check_archive':
            by_url.setdefault(candidates[rid]['u'], []).append(rid)
            for key in archive_keys(candidates[rid]):
                by_key.setdefault(key, []).append(rid)
    command = ['git', 'log', '--format=', '--no-renames', '-U0', snapshot, '--', 'data/sitreports.json']
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        for line in process.stdout:
            if line[:1] != b'+' or not line[1:].lstrip().startswith(b'{'):
                continue
            row = json.loads(line[1:].strip().rstrip(b','))
            for key in archive_keys(row):
                for rid in by_key.get(key, ()):
                    matches.setdefault(rid, set()).add(row['id'])
            for rid in by_url.pop(row.get('u'), []):
                reports[rid]['situation_archive_review'] = 'previously_stored_url'
                reports[rid]['situation_archive_id'] = row['id']
        if process.wait():
            raise RuntimeError('Could not verify historical Situations URLs')
    for rid, ids in matches.items():
        if reports[rid]['situation_archive_review'] == 'check_archive':
            reports[rid]['situation_archive_review'] = 'possible_archive_match'
            reports[rid]['situation_archive_candidates'] = sorted(ids)


NEWS_IDS = frozenset('ie ht toi ptm pkn ppl pcl fpj tv9 abp prb lks pud lkm skl'.split())


def outside_sources(rows, plan, feeds):
    """Group by recorded source ID only. Never request a social post or log its text."""
    configured = {feed['id'] for feed in feeds}
    groups = {
        'news_social': 'xptm xppl xpkn xie xvb xlkm xskl xlks xabp xtv9'.split(),
        'police_social': 'xpcp xcp xpcc xprp xtrf'.split(),
        'civic_transport_social': 'xmet xmt3 xpmp xpmc'.split(),
    }
    labels = {key: group for group, keys in groups.items() for key in keys if key in configured}
    sources = {row['id']: row.get('s') for row in rows}
    return {rid: labels.get(sources[rid], 'other_configured' if sources[rid] in configured else 'unknown_source')
            for rid, state in plan.items() if state == 'outside_news_feeds'}


def reading_basis(row):
    if row is None:
        return 'missing_id'
    chosen = engine.verdict(row)
    if not isinstance(chosen, dict):
        return 'awaiting_decision'
    if not chosen.get('ok'):
        category = (row.get('R0') or row).get('c')
        recovered = engine.recover_excluded_death(row.get('t', ''), chosen, category)
        return 'recovered_death' if recovered.get('ok') else 'negative_decision'
    for field, label in [('L', 'primary'), ('L2', 'second'), ('X', 'expert')]:
        if chosen is row.get(field):
            return label
    return 'rules' if chosen.get('ro') else 'other'


def settled_breakdown(rows, states, feeds):
    """Separate prior collector failures from archive attempts. No network calls."""
    hosts = publisher_hosts(feeds)
    sources = outside_sources(rows, states, feeds)
    records = {row['id']: row for row in rows}
    groups = {}
    retries = Counter()
    held = Counter()
    for rid, state in states.items():
        row = records[rid]
        source = row.get('s')
        key = source if source in hosts else sources.get(rid, 'other')
        groups.setdefault(key, Counter())[state] += 1
        attempts = row.get('Lx', 0)
        retries['3+' if attempts >= 3 else str(attempts)] += 1
        if state == 'source_review':
            held[link_issue(row.get('u'), hosts[source])] += 1
        if state in ('needs_article_check', 'configured_news_match'):
            if attempts >= 3 or source not in hosts or link_issue(row.get('u'), hosts[source]):
                raise ValueError('Ineligible report in article checks')
    if sum(sum(group.values()) for group in groups.values()) != len(states):
        raise ValueError('Settled source counts do not reconcile')
    return {'sources': groups, 'prior_reader_failures': retries, 'link_issues': held}


def article_revision(row):
    """Bind eligibility to the exact saved report without storing its text in the inventory."""
    encoded = json.dumps(row, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode('ascii')).hexdigest()


def settled_plan(rows, pending, feeds):
    """Use the deciding reading only in a temporary view. Keep original answers intact."""
    accepted = []
    basis = {}
    for row in rows:
        if row.get('nx') or row.get('uv'):
            continue
        decision = engine.verdict(row)
        if not isinstance(decision, dict):
            continue
        if not decision.get('ok'):
            decision = engine.recover_excluded_death(row.get('t', ''), decision,
                                                       (row.get('R0') or row).get('c'))
        if decision.get('ok') is True:
            accepted.append(dict(row, L=decision))
            basis[row['id']] = reading_basis(row)
    states = archive_plan(accepted, pending, feeds)
    if states.keys() != basis.keys():
        raise ValueError('Settled report queue does not reconcile')
    return states, basis


def event_coverage(events, social, articles, *, records=None, gaps=None):
    """Partition stored events by accepted sources without reassigning any reports."""
    seen = set()
    groups = {'counted': Counter(), 'unverified': Counter(), 'development_only': Counter()}
    for event in events:
        key = event.get('id')
        if not key or key in seen:
            raise ValueError('Missing or repeated event ID')
        seen.add(key)
        group = 'unverified' if event.get('uv') else 'development_only' if event.get('orphan') else 'counted'
        ids = {r.get('id') for r in event['reports']}
        has_article = not ids.isdisjoint(articles)
        has_social = not ids.isdisjoint(social)
        label = ('both' if has_social else 'article') if has_article else ('social' if has_social else 'neither')
        groups[group][label] += 1
        if label == 'neither' and gaps is not None:
            reasons = {reading_basis(records.get(rid)) for rid in ids}
            gaps.setdefault(group, Counter())['+'.join(sorted(reasons)) or 'empty_event'] += 1
    if sum(sum(counts.values()) for counts in groups.values()) != len(events):
        raise ValueError('Event groups do not reconcile')
    return groups


def paused_overlap(events, plan):
    """Count other eligible articles in the same case. Never transfer a reading between reports."""
    paused = {key for key, state in plan.items() if state == 'publisher_paused'}
    eligible = {key for key, state in plan.items() if state == 'needs_article_check'}
    counted, linked, candidates, other = set(), set(), set(), set()
    cases = Counter()
    for event in events:
        ids = {row['id'] for row in event['reports']}
        held = paused & ids
        if not held:
            continue
        if event.get('uv') or event.get('orphan'):
            other.update(held)
            continue
        counted.update(held)
        alternatives = eligible & ids
        cases['with_candidate' if alternatives else 'without_candidate'] += 1
        if alternatives:
            linked.update(held)
            candidates.update(alternatives)
    groups = dict(with_candidate=len(linked), without_candidate=len(counted - linked),
                  outside_counted=len(other - counted), unlinked=len(paused - counted - other))
    if sum(groups.values()) != len(paused):
        raise ValueError('Paused reports do not reconcile')
    return dict(counted_cases=dict(cases), paused_reports=groups, candidate_articles=len(candidates)), candidates


def social_overlap(events, outside, plan):
    """Count each social report once. Shared case membership is not interchangeable evidence."""
    states = {rid: 'unlinked' for rid in outside}
    article_states = {'needs_article_check', 'configured_news_match', 'shared_link_review',
                      'source_review', 'prior_failures', 'already_read', 'live_pending'}
    for event in events:
        ids = {row.get('id') for row in event.get('reports', [])}
        social = ids.intersection(outside)
        if not social:
            continue
        matched = any(plan.get(rid) in article_states for rid in ids - social)
        for rid in social:
            if matched:
                states[rid] = 'with_article'
            elif states[rid] == 'unlinked':
                states[rid] = 'no_accepted_article'
    return states


def publisher_hosts(feeds):
    # Only the reviewed news feeds. Never infer permission from other configured feeds.
    return {f['id']: urlsplit(f['url']).netloc for f in feeds if f['id'] in NEWS_IDS}


def link_issue(raw, expected):
    """Return only fixed labels. Never expose article URLs in the review log."""
    if not isinstance(raw, str) or not raw:
        return 'missing'
    if '\\' in raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return 'malformed'
    try:
        url = urlsplit(raw)
    except ValueError:
        return 'malformed'
    if not url.hostname:
        return 'missing_host'
    if url.username is not None or ':' in url.netloc:
        return 'unexpected_authority'
    if url.scheme != 'https':
        return 'http' if url.scheme == 'http' else 'other_scheme'
    if not url.path.strip('/') or url.path.startswith('//'):
        return 'invalid_article_path'
    if url.netloc != expected:
        if url.hostname == expected:
            return 'host_case'
        if url.hostname.removeprefix('www.') == expected.removeprefix('www.'):
            return 'added_www' if url.hostname.startswith('www.') else 'missing_www'
        if url.hostname.endswith('.' + expected.removeprefix('www.')):
            return 'subdomain'
        return 'different_host'
    return None


def archive_plan(rows, live, feeds=None, *, issues=None):
    """Dry run only. A known publisher URL is not evidence of readable article text."""
    import llm
    hosts = publisher_hosts(engine.R['feeds'] if feeds is None else feeds)
    revision = llm.form_revision()
    unique = {row['id']: row for row in rows}
    links = {}
    states = {}
    for rid, row in sorted(unique.items()):
        reading = row.get('L') or {}
        if reading.get('ok') is not True:
            continue
        host = hosts.get(row.get('s'))
        issue = link_issue(row.get('u'), host) if host else 'unlisted'
        # Compare variants offline only. A shared key never authorises a fetch.
        link = next(archive_keys(row)) if issue in (None, 'host_case', 'added_www', 'missing_www') else None
        if link:
            links.setdefault(link, []).append(rid)
        if rid in live:
            state = 'live_pending'
        elif reading.get('v') == llm.VERSION and reading.get('form_revision') == revision:
            state = 'already_read'
        elif row.get('Lx', 0) >= 3:
            state = 'prior_failures'
        elif row.get('s') not in hosts:
            state = 'outside_news_feeds'
        elif issue:
            state = 'source_review'
            if issues is not None:
                issues[rid] = issue
        elif host in PAUSED_HOSTS:
            state = 'publisher_paused'
        elif host not in ARTICLE_HOSTS:
            state = 'configured_news_match'
        else:
            state = 'needs_article_check'
        states[rid] = state
    for ids in links.values():
        if len(ids) > 1:
            for rid in ids:
                if states[rid] in ('needs_article_check', 'configured_news_match'):
                    states[rid] = 'shared_link_review'
    return states


def stored_fields(rows):
    """Measure recorded evidence only. A missing answer cannot establish whether it was asked."""
    import llm
    unique = {row['id']: row for row in rows}
    revision = llm.form_revision()
    totals = Counter()
    groups = {}
    for row in unique.values():
        reading = row.get('L') or {}
        if reading.get('ok') is not True:
            totals['excluded_or_unconfirmed'] += 1
            continue
        category = reading.get('c') or 'unclassified'
        group = groups.setdefault(category, Counter())
        facts = reading.get('facts') or {}
        common = set(llm.COMMON_CHOICES) | set(llm.COMMON_LISTS) | set(llm.COMMON_COUNTS) | {'prior_incident_date'}
        specific = set(llm.CATEGORY_FIELDS.get(category, {}))
        for metric, present in (
            ('confirmed', True),
            ('matching_form', reading.get('v') == llm.VERSION and reading.get('form_revision') == revision),
            ('stage', reading.get('stage') in engine.STORY_STAGES),
            ('incident_date', bool(engine.valid_day(reading.get('dt') or ''))),
            ('common_fact', bool(common.intersection(facts))),
            ('category_fact', bool(specific.intersection(facts))),
            ('any_form_fact', bool((common | specific).intersection(facts))),
        ):
            group[metric] += int(present)
            totals[metric] += int(present)
    if totals['confirmed'] + totals['excluded_or_unconfirmed'] != len(unique):
        raise ValueError('Stored field counts do not reconcile')
    return {'totals': dict(totals), 'categories': {key: dict(value) for key, value in groups.items()}}


def paused_readings(rows, states, basis):
    """Measure saved decisions only. Never promote a summary to article evidence."""
    fields = {'primary': 'L', 'second': 'L2', 'expert': 'X'}
    selected = []
    totals = Counter()
    for row in rows:
        rid = row['id']
        if states.get(rid) != 'publisher_paused':
            continue
        totals['paused'] += 1
        field = fields.get(basis[rid])
        if not field:
            totals['other_decision'] += 1
            continue
        decision = row[field]
        if decision.get('ok') is not True:
            raise ValueError('Invalid saved decision')
        selected.append({'id': rid, 'L': decision})
        for key in ('ps', 's', 'pl', 'lo'):
            if isinstance(decision.get(key), str) and decision[key].strip():
                totals[key] += 1
        if decision.get('dc') is True and engine.valid_day(decision.get('dt') or ''):
            totals['certain_date'] += 1
    saved = stored_fields(selected)['totals']
    if (totals['paused'] != sum(state == 'publisher_paused' for state in states.values())
            or saved.get('confirmed', 0) + totals['other_decision'] != totals['paused']):
        raise ValueError('Paused publisher decisions do not reconcile')
    return {**totals, **saved}


def incident_coverage(reports):
    """Count unique stored incident IDs, including those also in live screening."""
    groups = {}
    totals = Counter()
    for entry in reports.values():
        source = entry['sources'].get('incidents')
        if source is None:
            continue
        key = (source['year'], source['bucket'])
        version = entry.get('reading_version')
        status = 'missing' if version is None else f'v{version}'
        groups.setdefault(key, Counter())[status] += 1
        totals[status] += 1
    rows = [dict(year=y, category=c, versions=dict(counts), total=sum(counts.values()))
            for (y, c), counts in sorted(groups.items())]
    return {'groups': rows, 'versions': dict(totals), 'total': sum(totals.values())}


def inventory(snapshot):
    def load(name, revision=snapshot):
        return json.loads(subprocess.check_output(['git', 'show', f'{revision}:data/{name}.json']))

    triage = load('triage')
    rejected = set(load('rejected'))
    sources = {'incidents': load('incidents'), 'organised': load('ocreports'),
               'situations': load('sitreports'), 'history': triage['hist']}
    live = {row['id'] for row in triage['wait']}
    reports = {}
    versions = Counter()
    for name, rows in sources.items():
        for row in rows:
            rid = row['id']
            if not isinstance(rid, str) or not rid:
                raise ValueError('Empty report identifier')
            year = (row.get('d') or '')[:4]
            entry = reports.setdefault(rid, {'sources': {}, 'live_waiting': rid in live})
            entry['sources'][name] = {'year': year if year.isdigit() else 'unknown',
                                      'bucket': row.get('c') or row.get('k') or 'unclassified'}
            if name == 'incidents':
                version = (row.get('L') or {}).get('v')
                entry['reading_version'] = version
                versions[str(version)] += 1
    print('::notice title=Stored reading versions::' + json.dumps(versions))
    for name, rows in sources.items():
        years = Counter(entry['sources'][name]['year'] for entry in reports.values() if name in entry['sources'])
        print(f'Queue {name}: {len(rows)} rows, {sum(years.values())} unique IDs, {dict(sorted(years.items()))}')
    shared = sum(len(entry['sources']) > 1 for entry in reports.values())
    print(f'::notice title=Queue total::{len(reports)} distinct IDs, {shared} shared across sources, '
          f'{sum(entry["live_waiting"] for entry in reports.values())} also awaiting live screening')
    active_count = len(reports)
    historical = set()
    candidates = {}
    for revision in HISTORY_SNAPSHOTS:
        for row in load('triage', revision)['hist']:
            rid = row['id']
            if not isinstance(rid, str) or not rid:
                raise ValueError('Missing historical report identifier')
            historical.add(rid)
            candidates[rid] = row
            entry = reports.setdefault(rid, {'sources': {}, 'live_waiting': rid in live})
            entry.setdefault('history_refs', []).append(revision)
            entry['history_year'] = (row.get('d') or '')[:4] or 'unknown'

    counts = Counter()
    historic_counts = Counter()
    for rid, entry in reports.items():
        decision = triage['seen'].get(rid)
        entry['screened'] = bool(decision)
        if entry['live_waiting'] or 'history' in entry['sources']:
            state = 'pending_screening'
        elif entry.get('reading_version') is not None:
            state = 'saved_incident_reading'
        elif entry['sources']:
            state = 'stored_without_incident_reading'
        elif decision == '-|-':
            state = 'screened_out_history_only'
        elif decision and decision.startswith('-|'):
            state = 'situations_history_only'
        elif decision and rid in rejected:
            state = 'incident_flag_later_rejected'
        elif decision:
            state = 'incident_flag_needs_review'
        else:
            state = 'unresolved_history_only'
        entry['state'] = state
        if decision:
            entry['incident_flag'] = not decision.startswith('-|')
            entry['situations_flag'] = not decision.endswith('|-')
            if rid in historical and entry['situations_flag']:
                # A report can independently need both a crime reading and a Situations reading.
                saved = 'situations' in entry['sources']
                entry['situation_archive_review'] = 'stored_report' if saved else 'check_archive'
        counts[state] += 1
        if rid in historical:
            historic_counts[state] += 1
    if sum(counts.values()) != len(reports) or sum(historic_counts.values()) != len(historical):
        raise ValueError('Queue counts do not reconcile')
    print(f'::notice title=Historical overlap::{len(historical)} unique historical IDs, '
          f'{active_count + len(historical) - len(reports)} also stored, {len(reports)} combined')
    print('::notice title=Historical reading status::' + json.dumps(historic_counts))
    reconcile_situations(snapshot, reports, candidates)
    situation_review = Counter(r['situation_archive_review'] for r in reports.values() if 'situation_archive_review' in r)
    print('::notice title=Historical Situations flags::' + json.dumps(situation_review))
    print('::notice title=Combined reading status::' + json.dumps(counts))
    trace_flags(snapshot, candidates, sources['incidents'], triage['seen'], reports)
    if os.getenv('REVIEW_PAGES') == 'true':
        review_pages(candidates, triage['seen'], reports, {(r['s'], r['t']) for r in sources['incidents']})
    coverage = incident_coverage(reports)
    coverage['stored_fields'] = stored_fields(sources['incidents'])
    feeds = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:collector/rules.json']))['feeds']
    issues = {}
    pending = live | {r['id'] for r in sources['history']}
    plan = archive_plan(sources['incidents'], pending, feeds, issues=issues)
    settled, basis = settled_plan(sources['incidents'], pending, feeds)
    for row in sources['incidents']:
        if settled.get(row['id']) == 'needs_article_check':
            reports[row['id']]['article_revision'] = article_revision(row)
    for rid, status in settled.items():
        reports[rid]['settled_plan'] = status
        reports[rid]['decision_basis'] = basis[rid]
    coverage['settled_plan'] = dict(Counter(settled.values()))
    breakdown = settled_breakdown(sources['incidents'], settled, feeds)
    coverage['settled_breakdown'] = breakdown
    publisher_counts = {}
    for state in ('configured_news_match', 'needs_article_check', 'publisher_paused', 'source_review'):
        by_feed = {key: totals[state] for key, totals in breakdown['sources'].items() if totals[state]}
        if sum(by_feed.values()) != coverage['settled_plan'].get(state, 0):
            raise ValueError('Publisher totals do not match settled plan')
        publisher_counts[state] = by_feed
    print('::notice title=Archive publisher coverage::' + json.dumps(publisher_counts))
    coverage['paused_readings'] = paused_readings(sources['incidents'], settled, basis)
    print('::notice title=Archive paused readings::' + json.dumps(coverage['paused_readings']))
    print('::notice title=Case overlap settled queue::' + json.dumps({
        'states': coverage['settled_plan'], 'prior_reader_failures': breakdown['prior_reader_failures'],
        'link_issues': breakdown['link_issues'], 'outside': dict(Counter(outside_sources(sources['incidents'], settled, feeds).values()))}))
    coverage['decision_basis'] = dict(Counter(basis.values()))
    print('::notice title=Case overlap settled reports::' + json.dumps({
        'total': len(settled), 'added': len(settled.keys() - plan.keys()),
        'removed': len(plan.keys() - settled.keys()), 'basis': coverage['decision_basis']}))
    if len(issues) != sum(state == 'source_review' for state in plan.values()):
        raise ValueError('Source review reasons do not reconcile')
    for rid, reason in issues.items():
        reports[rid]['source_issue'] = reason
    print('::notice title=Source review reasons::' + json.dumps(Counter(issues.values())))
    if len(plan) != coverage['stored_fields']['totals'].get('confirmed', 0):
        raise ValueError('Archive plan does not match accepted readings')
    for rid, status in plan.items():
        reports[rid]['archive_plan'] = status
    coverage['archive_plan'] = dict(Counter(plan.values()))
    outside = outside_sources(sources['incidents'], plan, feeds)
    coverage['outside_sources'] = dict(Counter(outside.values()))
    if sum(coverage['outside_sources'].values()) != coverage['archive_plan'].get('outside_news_feeds', 0):
        raise ValueError('Outside source totals do not reconcile')
    for rid, label in outside.items():
        reports[rid]['outside_source'] = label
    print('Outside news feeds: ' + json.dumps(coverage['outside_sources']))
    social = {rid: label for rid, label in outside.items() if label.endswith('_social')}
    news_ids = {row['id'] for row in sources['incidents'] if row.get('s') in NEWS_IDS}
    events = load('events')
    coverage['paused_overlap'], alternatives = paused_overlap(events, settled)
    for rid in alternatives:
        reports[rid]['shares_counted_case_with_paused'] = True
    print('::notice title=Archive paused case overlap::' + json.dumps(coverage['paused_overlap']))
    settled_social = {rid for rid, label in outside_sources(sources['incidents'], settled, feeds).items()
                      if label.endswith('_social')}
    coverage['settled_events'] = event_coverage(events, settled_social, news_ids.intersection(settled))
    print('::notice title=Case overlap settled events::' + json.dumps(coverage['settled_events']))
    articles = {rid: plan[rid] for rid in news_ids if rid in plan}
    overlap = social_overlap(events, social, articles)
    gaps = {}
    records = {row['id']: row for row in sources['incidents']}
    coverage['events'] = event_coverage(events, set(social), set(articles), records=records, gaps=gaps)
    coverage['primary_gaps'] = gaps
    for group, counts in coverage['events'].items():
        if sum(gaps.get(group, {}).values()) != counts['neither']:
            raise ValueError('Primary reading gaps do not reconcile')
    print('::notice title=Case overlap primary gaps::' + json.dumps(gaps))
    print('::notice title=Case overlap event totals::' + json.dumps(coverage['events']))
    by_source = {}
    for rid, state in overlap.items():
        by_source.setdefault(social[rid], Counter())[state] += 1
    for label, counts in by_source.items():
        if sum(counts.values()) != coverage['outside_sources'][label]:
            raise ValueError('Social overlap counts do not reconcile')
    print('::notice title=Case overlap by source::' + json.dumps(by_source))
    coverage['social_overlap'] = by_source
    print('::notice title=Archive planning only::' + json.dumps(coverage['archive_plan']))
    print('::notice title=Recorded fields on accepted readings::' + json.dumps(coverage['stored_fields']['totals']))
    if coverage['total'] != len({row['id'] for row in sources['incidents']}):
        raise ValueError('Incident coverage does not reconcile')
    if sum(row['total'] for row in coverage['groups']) != coverage['total']:
        raise ValueError('Incident year and category totals do not reconcile')
    print('::notice title=Unique stored incident reports::' + json.dumps(coverage['versions']))
    with open(os.getenv('GITHUB_STEP_SUMMARY', os.devnull), 'a', encoding='utf-8') as summary:
        print('### Settled reports by source\n', file=summary)
        print('A publisher match does not establish that the article is available.\n', file=summary)
        print('| Source | Reports | Queue status |\n|---|---:|---|', file=summary)
        for key, values in sorted(breakdown['sources'].items()):
            detail = ', '.join(f'{k} = {v}' for k, v in sorted(values.items()))
            print(f'| {key} | {sum(values.values())} | {detail} |', file=summary)
        print('\n### Stored incident reports by year and category\n', file=summary)
        print('A saved version does not establish that all current questions were answered.\n', file=summary)
        print('| Year | Category | Reports | Reading versions |\n|---|---|---:|---|', file=summary)
        for row in coverage['groups']:
            category = re.sub(r'[^a-zA-Z0-9_-]', '', row['category'])
            versions = ', '.join(f'{k} = {v}' for k, v in sorted(row['versions'].items()))
            print(f"| {row['year']} | {category} | {row['total']} | {versions} |", file=summary)
    return {'snapshot': snapshot, 'incident_coverage': coverage, 'history_snapshots': list(HISTORY_SNAPSHOTS),
            'counts': dict(counts), 'reports': reports}


if __name__ == '__main__':
    revision = subprocess.check_output(['git', 'rev-parse', os.getenv('INVENTORY_REF', 'origin/main')], text=True).strip()
    result = inventory(revision)
    path = Path('archive-inventory.json')
    path.write_text(json.dumps(result, sort_keys=True), encoding='utf-8')
    if json.loads(path.read_text(encoding='utf-8')) != result:
        raise ValueError('Archive inventory failed round-trip validation')
    print(f'::notice title=Inventory verified::{revision}')
