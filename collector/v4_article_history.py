"""Replay historical article evidence with Git only. Never dispatch or update a checkpoint."""
import ast
import csv
import json
import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path

from v4_article_probe import reading_candidates, rehearse_restart
from v4_queue import article_revision, PAUSED_HOSTS


@lru_cache(maxsize=None)
def rules(ref):
    found = {}
    for path, names in [('v4_article_probe.py', ('article_terms','classify','probe','reviewed_host','StopRedirect','MAX_PAGE_BYTES')),
                        ('engine.py', ('page_head','strip','decode','tag','meta_of','parse_published','I','WS')),
                        ('v4_queue.py', ('link_issue',))]:
        tree = ast.parse(subprocess.check_output(['git','show',ref+':collector/'+path]))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names:
                found[node.name] = ast.dump(node)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in names:
                        found[target.id] = ast.dump(node)
    return found


def quota_rehearsal(candidates, blocked, *, announce=True):
    """Exercise the real reservation and resume paths on disposable simulated days."""
    from datetime import datetime, timedelta, timezone
    from tempfile import TemporaryDirectory
    from shutil import copyfile
    import llm
    from v4_article_probe import plan_resume, reading_batch
    from v4_archive import GeminiBudget, process_report
    from v4_provider_pilot import GEMINI_MODEL
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    state = dict(unread=0, second=0, expert=0, waiting=0, rested={},
                 caps={GEMINI_MODEL: 100}, used={GEMINI_MODEL: 67})
    budget = GeminiBudget(lambda: (state, [], 0), lambda: now)
    seen, daily = set(), []
    interrupted = False
    with TemporaryDirectory() as folder:
        db = Path(folder) / 'active.sqlite'
        saved = Path(folder) / 'saved.sqlite'
        def simulate(row):
            assert row['id'] not in seen
            seen.add(row['id'])
            return dict(ok=False, v=llm.VERSION)
        while len(seen) < len(candidates):
            state.update(updated=now.isoformat(), day=now.date().isoformat())
            start = len(seen)
            while True:
                if saved.exists():
                    copyfile(saved, db)
                    batch = plan_resume(db, candidates, blocked, budget)
                else:
                    batch = reading_batch(candidates, blocked, set(), min(5, budget.limits()[2]))
                if not batch:
                    break
                for row in batch:
                    if len(seen) == 2 and not interrupted:
                        # Live news consumed five slots after selection.
                        state['used'][GEMINI_MODEL] += 5
                        result, _ = process_report(db, {'id': row['id']}, llm.VERSION, simulate,
                                                   checkpoint=lambda p: copyfile(p, saved),
                                                   revision=llm.form_revision(), can_claim=budget)
                        assert result == 'deferred' and len(seen) == 2
                        assert not plan_resume(db, candidates, blocked, budget)
                        state['used'][GEMINI_MODEL] -= 5
                        copyfile(saved, db)
                        # A counter rollback cannot re-open today's five spent slots.
                        assert not plan_resume(db, candidates, blocked, budget)
                        interrupted = True
                        break
                    result, _ = process_report(db, {'id': row['id']}, llm.VERSION, simulate,
                                               checkpoint=lambda p: copyfile(p, saved),
                                               revision=llm.form_revision(), can_claim=budget)
                    assert result == 'saved'
            daily.append(len(seen) - start)
            assert daily[-1] == min(2 if start == 0 else 7, len(candidates) - start)
            now += timedelta(days=1)
            assert not plan_resume(db, candidates, blocked, budget)
    assert interrupted == (len(candidates) > 2) and seen == {r['id'] for r in candidates}
    if announce:
        print('::notice title=Simulated daily restart::' + json.dumps(daily))
    return daily


def publisher_limited_replay(candidates, blocked, windows):
    """Model one batch per historical opening using the current finite article pool."""
    from v4_article_probe import reading_batch
    claimed, batches = set(), []
    for limit in windows:
        if type(limit) is not int or not 0 <= limit <= 5:
            raise ValueError('Invalid historical batch capacity')
        selected = reading_batch(candidates, blocked, claimed, limit)
        claimed.update(row['id'] for row in selected)
        batches.append(len(selected))
    assert sum(batches) == len(claimed)
    return dict(available=len(candidates), selected=len(claimed), remaining=len(candidates)-len(claimed),
                batches_used=sum(n > 0 for n in batches))


def headline_cues(title):
    """Return only fixed review labels. Never use model answers or publish headline text."""
    patterns = {
        'road': r'\b(?:crash|accident|collision|hit.and.run)\b|अपघात|धडक',
        'fire': r'\b(?:fire|blaze|explosion)\b|आग|स्फोट',
        'property': r'\b(?:stolen|theft|burglary|robbery|robbed)\b|चोरी|घरफोडी|दरोडा',
        'fraud': r'\b(?:fraud|scam|duped|cheated|cybercrime)\b|फसवणूक|सायबर',
        'violence': r'\b(?:murder|assault|attack|stabbed|shooting)\b|हत्या|खून|हल्ला|मारहाण',
        'seizure': r'\b(?:drugs|seized|narcotics|liquor)\b|जप्त|अमली|अंमली',
        'arrest': r'\b(?:arrests?|arrested)\b|अटक',
        'legal': r'\b(?:bail|court|convicted|acquitted)\b|जामीन|न्यायालय',
    }
    return [key for key, pattern in patterns.items() if re.search(pattern, title, re.I)]


def review_signals(url, headline, *, opener):
    """Keep only fixed cues from the same response that passes the archive checks."""
    from v4_article_probe import probe, classify

    class Capture:
        def open(self, *args, **kwargs):
            response = opener.open(*args, **kwargs)
            read = response.read
            def capture(limit):
                self.raw = read(limit)
                self.encoding = response.headers.get_content_charset() or 'utf-8'
                return self.raw
            response.read = capture
            return response

    capture = Capture()
    status = probe(url, capture, headline)
    if status != 'headline_and_body_match':
        return dict(status=status)
    signals = {}
    def summarize(text):
        if re.search(r'\b(?:minors?|children|child|juveniles?|students?|school\w*|girls?|boys?|teen\w*|'
                     r'rape\w*|sexual\w*|molest\w*|pocso)\b|'
                     r'(?<!\d)(?:[0-9]|1[0-7])[- ]year[- ]old\b|'
                     r'अल्पवयीन|बालक|बालिका|मुलग|मुली|विद्यार्थ|बलात्कार|विनयभंग|लैंगिक|पोक्सो|अश्लील|'
                     r'(?<!\d)(?:[0-9०-९]|[1१][0-7०-७])\s*वर्षीय', text, re.I):
            signals['withhold'] = True
            return
        signals['topics'] = headline_cues(text)
        signals['timing'] = [label for label, pattern in (
            ('weekday', r'\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|सोमवार|मंगळवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार'),
            ('relative', r'\b(?:yesterday|today|last week)\b|कालच|आजच|गेल्या आठवड्यात'),
            ('year', r'\b20[0-9]{2}\b'),
            ('detention', r'\b(?:held|detained|custody)\b|ताब्यात|कोठडी'),
        ) if re.search(pattern, text, re.I)]
    assert classify(capture.raw.decode(capture.encoding, 'replace'), headline, on_match=summarize) == status
    return dict(status='review_hold') if signals.get('withhold') else dict(status=status, **signals)


def check_review_pages(candidates, review, blocked, snapshot, *, current, check):
    from v4_article_probe import reviewed_host
    allowed = {'orucnx': 'www.lokmat.com', 'b7a5gh': 'marathi.abplive.com',
               '18bdpq9': 'www.hindustantimes.com', '195q43q': 'timesofindia.indiatimes.com'}
    statuses = {}
    for row in candidates:
        key = row['id']
        if key not in review or key not in allowed or key in statuses:
            continue
        host = reviewed_host(row.get('u'))
        if host != allowed[key] or host in blocked:
            continue
        if not current(snapshot):
            break
        statuses[key] = check(row['u'], headline=row.get('t') or '')
    return statuses


def replay(*, combined=False, restrictions=()):
    with Path(__file__).with_name('v4_article_origins.tsv').open(encoding='utf-8') as stream:
        origins = list(csv.DictReader(stream, delimiter='\t'))
    if len(origins) != 22 or len({r['report_id'] for r in origins}) != len(origins):
        raise ValueError('Missing or duplicate origin')
    if combined:
        with Path(__file__).with_name('v4_article_baseline.tsv').open(encoding='utf-8') as stream:
            origins.extend(csv.DictReader(stream, delimiter='\t'))
        if len(origins) != 38 or len({r['report_id'] for r in origins}) != 38:
            raise ValueError('Missing or duplicate baseline')
    blocked = PAUSED_HOSTS.union({'indianexpress.com', 'pudhari.news', 'punecitylive.in', 'punemirror.com',
                                  'www.esakal.com', 'www.freepressjournal.in', 'www.loksatta.com',
                                  'www.punekarnews.in'})
    inventory = json.loads(Path('archive-inventory.json').read_text())
    blocked = blocked.union(restrictions)
    current = rules('HEAD')
    if len(current) != 15:
        raise ValueError('Incomplete rule comparison')
    revisions, snapshots = {}, {}
    counts = Counter()
    for origin in origins:
        key = origin['report_id']
        source, snapshot = origin['test_commit'], origin['main_snapshot']
        if not all(re.fullmatch('[a-f0-9]{40}', ref) for ref in (source, snapshot)):
            raise ValueError('Invalid reference')
        if origin['compared_functions_changed'] != 'identical' or rules(source) != current:
            counts['different_rules'] += 1
            continue
        snapshots.setdefault(snapshot, {})[key] = origin['report_revision']
    for snapshot, expected in snapshots.items():
        rows = json.loads(subprocess.check_output(['git', 'show', snapshot + ':data/incidents.json']))
        for key, revision in expected.items():
            row, = [r for r in rows if r['id'] == key]
            if article_revision(row) != revision:
                raise ValueError('Historical revision mismatch')
            revisions[key] = revision
    rows = json.loads(subprocess.check_output(['git', 'show', inventory['snapshot'] + ':data/incidents.json']))
    candidates, reasons = reading_candidates(rows, inventory['reports'],
                                            dict.fromkeys(revisions, 'headline_and_body_match'),
                                            revisions, blocked)
    counts.update(reasons)
    counts['missing'] = len(origins) - sum(counts.values())
    batches = rehearse_restart(candidates, blocked)
    if combined:
        from v4_article_probe import review_exclusions, review_holds, reviewed_host
        from v4_form_probe import REVIEW_HOLDS, blind_pool
        events = json.loads(subprocess.check_output(['git', 'show', inventory['snapshot'] + ':data/events.json']))
        holds = dict(REVIEW_HOLDS)
        holds['sensitive'] = set(holds.get('sensitive', ())) | review_holds(rows, events)
        pool = blind_pool(events, candidates, review_exclusions(), holds=holds)
        assert sum(map(len, pool.values())) == len(candidates)
        review = set(pool.get('review', []))
        from v4_form_probe import TEMPLE_ID, ALANDI_ID
        exposed = {TEMPLE_ID, ALANDI_ID}
        assert exposed <= review_exclusions()
        for event in events:
            siblings = {row['id'] for row in event['reports']}
            if exposed & siblings:
                assert review.isdisjoint(siblings)
        publishers = Counter(reviewed_host(r['u']) for r in candidates if r['id'] in review)
        assert sum(publishers.values()) == len(review) and not blocked.intersection(publishers)
        by_id = {row['id']: row for row in candidates}
        provenance = {r['report_id']: r['original_run'] for r in origins}
        for event in events:
            members = {r['id'] for r in event['reports']}
            chosen = members & review
            if not chosen:
                continue
            key, = chosen
            if (len(members) > 30 or not all(re.fullmatch('[a-z0-9]{1,16}', k) for k in members)
                    or not provenance[key].isdigit()):
                continue
            row = by_id[key]
            print('Review provenance ' + json.dumps(dict(
                key=key, run=provenance[key], members=sorted(members), publisher=reviewed_host(row['u']),
                devanagari=bool(re.search(r'[\u0900-\u097f]', row['t'])), cues=headline_cues(row['t']))))
        print('::notice title=Historical case review::' + json.dumps(dict(
            reasons={k: len(v) for k, v in pool.items()}, publishers=publishers)))
        quota_rehearsal(candidates, blocked)
        for n in range(min(3, len(candidates)) + 1):
            assert quota_rehearsal(candidates[:n], blocked, announce=False) == ([2, 1] if n == 3 else [n] if n else [])
        # Fixed scenario from the 18 December retrospective, not live dispatch authority.
        projected = publisher_limited_replay(candidates, blocked, [5] * 17)
        assert projected['selected'] == sum(batches[:17])
        print('::notice title=Historical openings with current pool::' + json.dumps(projected))
    if counts['missing'] < 0 or sum(batches) != len(candidates):
        raise ValueError('Unreconciled historical replay')
    print('::notice title=Historical article replay::' + json.dumps(dict(counts, batches=batches)))
    return {row['id']: revisions[row['id']] for row in candidates}


def review_reach(events, rows, candidates, current, results=None):
    """Measure added case coverage, excluding exposed cases from blind review."""
    from v4_article_probe import review_exclusions, review_holds
    from v4_form_probe import REVIEW_HOLDS, blind_pool
    excluded = review_exclusions()
    holds = dict(REVIEW_HOLDS)
    holds['sensitive'] = set(holds.get('sensitive', ())) | review_holds(rows, events, results)
    def scope(sample):
        keys = {r['id'] for r in sample}
        pool = blind_pool(events, sample, excluded, holds=holds)
        picked = set(pool.get('review', []))
        counted, review = set(), set()
        for i, event in enumerate(events):
            ids = {r['id'] for r in event['reports']}
            if not keys.intersection(ids):
                continue
            if not event.get('uv') and not event.get('orphan'):
                counted.add(i)
            if picked.intersection(ids):
                assert i in counted and len(picked.intersection(ids)) == 1
                assert ids.isdisjoint(excluded | holds['sensitive'])
                review.add(i)
        assert len(review) == len(picked) and sum(map(len, pool.values())) == len(keys)
        return counted, review, {k:len(v) for k,v in pool.items()}
    base, first, _ = scope([r for r in candidates if r['id'] in current])
    all_cases, review, groups = scope(candidates)
    assert base <= all_cases and first <= review
    return dict(original_cases=len(base), additional_cases=len(all_cases - base),
                original_review=len(first), additional_review=len(review - first), groups=groups)


def compare_checkpoint(inventory, rows, results, revisions, blocked):
    """Test a reversible overlay in an isolated directory, preserving the source checkpoint."""
    from tempfile import TemporaryDirectory
    from v4_article_probe import availability_checkpoint, save_checkpoint, reviewed_host
    original = Path('previous-articles/article-status.json')
    before = original.read_bytes()
    recovered = replay(restrictions=blocked)
    additions = {key: digest for key, digest in recovered.items()
                 if key not in revisions and results.get(key) == 'headline_and_body_match'}
    def eligible(versions):
        selected, _ = reading_candidates(rows, inventory['reports'], results, versions, blocked)
        return {r['id'] for r in selected}
    current = eligible(revisions)
    proposed = eligible({**revisions, **additions})
    if proposed - current != set(additions) or not current <= proposed:
        raise ValueError('Historical versions changed unrelated eligibility')
    with TemporaryDirectory() as folder:
        root = Path(folder)
        path = root / 'article-status.json'
        save_checkpoint(path, inventory['snapshot'], results, blocked, {**revisions, **additions})
        saved, held, versions = availability_checkpoint(root)
        if saved != results or held != blocked or versions != {**revisions, **additions}:
            raise ValueError('Historical rehearsal lost checkpoint evidence')
        candidates, _ = reading_candidates(rows, inventory['reports'], saved, versions, held)
        if {row['id'] for row in candidates} != proposed or len(candidates) != len(proposed):
            raise ValueError('Restart changed the candidate list')
        events = json.loads(subprocess.check_output(['git','show',inventory['snapshot']+':data/events.json']))
        reach = review_reach(events, rows, candidates, current, saved)
        print('::notice title=Recovered case coverage::' + json.dumps(reach))
        if candidates:
            host = reviewed_host(candidates[0]['u'])
            remaining, _ = reading_candidates(rows, inventory['reports'], saved, versions, held | {host})
            assert remaining == [r for r in candidates if reviewed_host(r['u']) != host]
            quota_rehearsal(candidates, held)
        for key in additions:
            del versions[key]
        save_checkpoint(path, inventory['snapshot'], saved, held, versions)
        restored = availability_checkpoint(root)
        if restored != (results, blocked, revisions) or eligible(restored[2]) != current:
            raise ValueError('Rollback failed to restore original eligibility')
    if original.read_bytes() != before:
        raise ValueError('Historical rehearsal changed source checkpoint')
    print('::notice title=Historical revision comparison::' + json.dumps(dict(
        current=len(current), additional=len(additions), possible=len(proposed))))
    return additions


if __name__ == '__main__':
    replay(combined=True)
