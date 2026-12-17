"""One archived article per reviewed publisher. Persist status only."""
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import engine
from v4_queue import REVIEW_HOSTS, PAUSED_HOSTS, link_issue


class StopRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def classify(html):
    if re.search(r'captcha|just a moment|verify you are human|access denied|robot check',
                 engine.page_head(html).get('title') or '', re.I):
        return 'access_check'
    if re.search(r'cf-chl-|challenge-platform|verify you are human|g-recaptcha-response', html, re.I):
        return 'access_check'
    if not (engine.page_head(html).get('title') or '').strip():
        return 'no_title'
    text = engine.page_text(html).strip()
    return 'text_present' if len(text) >= 120 else 'insufficient_text'


def probe(url, opener):
    host = urlsplit(url).netloc
    if host in PAUSED_HOSTS or host not in REVIEW_HOSTS or link_issue(url, host):
        return 'held'
    try:
        with opener.open(Request(url, headers={'User-Agent': 'VIDRAKSH archive availability check'}), timeout=10) as response:
            if response.headers.get_content_type() != 'text/html':
                return 'non_html'
            html = response.read(2_000_000).decode(response.headers.get_content_charset() or 'utf-8', 'replace')
            return classify(html)
    except HTTPError as exc:
        return 'redirect' if 300 <= exc.code < 400 else f'http_{exc.code}'
    except (OSError, ValueError, LookupError):
        return 'unavailable'


def run():
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test' or os.environ.get('GITHUB_RUN_ATTEMPT') != '1':
        raise RuntimeError('Requires first attempt on engine-test')
    inventory = json.loads(Path('archive-inventory.json').read_text())
    snapshot = inventory['snapshot']
    if snapshot != subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip():
        raise RuntimeError('Stale inventory')
    rows = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json']))
    selected = {}
    for row in sorted(rows, key=lambda r: (r['d'], r['id'])):
        entry = inventory['reports'][row['id']]
        if entry.get('settled_plan') != 'needs_article_check' or entry['live_waiting']:
            continue
        host = urlsplit(row['u']).netloc
        if host in REVIEW_HOSTS and not link_issue(row['u'], host):
            selected.setdefault(host, row)
    opener = build_opener(StopRedirect())
    results = {}
    for row in selected.values():
        results[row['id']] = probe(row['u'], opener)
        Path('article-status.json').write_text(json.dumps({'snapshot': snapshot, 'statuses': results}))
    print('::notice title=Article availability::' + json.dumps(Counter(results.values())))


if __name__ == '__main__':
    run()
