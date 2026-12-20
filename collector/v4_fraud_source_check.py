"""Measure whether a bounded article reread improves fraud classification on engine-test."""
import csv
import json
import sys
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import engine as E


DATA = Path(__file__).resolve().parent.parent / 'data'
SAMPLE = Path(__file__).with_name('v4_fraud_source_sample.tsv')
NEWS_HOSTS = frozenset(('www.esakal.com', 'timesofindia.indiatimes.com'))


class SamePublicationRedirect(HTTPRedirectHandler):
    max_redirections = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urlsplit(newurl)
        if destination.scheme == 'https' and destination.netloc == urlsplit(req.full_url).netloc:
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def source_channel(report, opener):
    url = urlsplit(report['u'])
    from v4_queue import PAUSED_HOSTS
    if url.scheme != 'https' or url.netloc not in NEWS_HOSTS or url.netloc in PAUSED_HOSTS:
        return None, 'outside sample publications'
    request = Request(report['u'], headers={'User-Agent': 'VIDRAKSH source evidence check'})
    try:
        with opener.open(request, timeout=12) as response:
            html = response.read(2_000_000).decode(response.headers.get_content_charset() or 'utf-8', errors='replace')
    except HTTPError as error:
        return None, f'HTTP {error.code}'
    except (OSError, URLError, ValueError, LookupError):
        return None, 'request failed'
    title = (E.page_head(html)['title'] or '').casefold()
    if not title or any(wording in title for wording in ('captcha', 'just a moment', 'access denied', 'verify you are human')):
        return None, 'article unavailable'
    body = E.page_text(html)
    feed = E.feed_of(report['s']) or {}
    lead = E.marathi_lead(body) if feed.get('kind') == 'urlmap' else body
    if len(lead.strip()) < 120:
        return None, 'insufficient article text'
    channel = E.article_fraud_channel(lead)
    return channel, channel or 'no channel evidence'


def probe(sample, output):
    records = {r['id']: r for r in read_json(DATA / 'incidents.json')}
    opener = build_opener(SamePublicationRedirect())
    labels, outcomes, diagnostics = {}, Counter(), []
    print('## Original article pilot\n')
    print('| Report ID | Expected | Article result |')
    print('| --- | --- | --- |')
    for row in sample:
        report_id, expected = row['report_id'], row['expected']
        channel, status = source_channel(records[report_id], opener)
        print(f'| {report_id} | {expected} | {status} |')
        diagnostics.append(f'{report_id} ({expected}): {status}')
        outcomes['matching' if channel == expected else 'different' if channel else 'unassigned'] += 1
        if channel:
            labels[report_id] = channel
    Path(output).write_text(json.dumps(labels), encoding='utf-8')
    print(f'::notice title=Original fraud article check::{outcomes["matching"]} matching, '
          f'{outcomes["different"]} different, {outcomes["unassigned"]} unassigned', file=sys.stderr)
    print(f'::notice title=Original fraud article results::{"; ".join(diagnostics)}', file=sys.stderr)


def compare(sample, baseline_path, candidate_path):
    baseline, candidate = read_json(baseline_path), read_json(candidate_path)
    before = {r['id']: e['c'] for e in baseline for r in e['reports']}
    after = {r['id']: e['c'] for e in candidate for r in e['reports']}
    for expected in ('fraud', 'cyber'):
        ids = [r['report_id'] for r in sample if r['expected'] == expected]
        previous = sum(before.get(r) == expected for r in ids)
        current = sum(after.get(r) == expected for r in ids)
        message = f'{previous}/{len(ids)} before, {current}/{len(ids)} after'
        print(f'::notice title=Pilot {expected} cases::{message}', file=sys.stderr)
        print(f'\n{expected}: {message}')
    counted_before, counted_after = ({e['id'] for e in events if not e.get('uv') and not e.get('orphan')}
                                     for events in (baseline, candidate))
    print(f'\nCounted incidents: {len(counted_before)} before, {len(counted_after)} after.')
    if counted_before != counted_after:
        raise SystemExit('The article pilot changed which incidents are counted')


if __name__ == '__main__':
    with SAMPLE.open(encoding='utf-8', newline='') as source:
        sample = list(csv.DictReader(source, delimiter='\t'))
    command, *paths = sys.argv[1:]
    if command == 'probe':
        probe(sample, *paths)
    elif command == 'compare':
        compare(sample, *paths)
    else:
        raise SystemExit('Expected probe or compare')
