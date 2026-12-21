"""Reconcile existing provider observations. No report content or provider credentials."""
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen

from v4_capacity_sample import REFERENCE, distinct_schedule


SNAPSHOT = '6f075365f76f253d33ce247db47736da4b2e87d4'


def get(path):
    url = 'https://api.github.com/repos/' + os.environ['GITHUB_REPOSITORY'] + '/' + path
    with urlopen(Request(url, headers={'Authorization': 'Bearer ' + os.environ['GH_TOKEN']}),
                 timeout=25) as response:
        return json.load(response)


def predictions(notes, number):
    groups = [distinct_schedule()[number - 1, i] for i in range(4)]
    actual = {note['message'].split()[-1] for note in notes if note['title'] == 'Phase A cohort'}
    expected = [','.join(k for k, _ in group) for group in groups]
    # Later observations may stop Groq extras to conserve free allowance.
    assert actual == set(expected[:len(actual)]) and actual, number
    assert number >= 34 or len(actual) == 4
    result = {}
    for note in notes:
        title, message = note['title'], note['message']
        if title.startswith('Groq'):
            match = re.search(r'batch ([234])', title)
            slots = [('Groq', int(match[1]) - 1 if match else 0, message)]
        elif title.startswith('OpenRouter'):
            slots = [('OpenRouter', 0, message)]
        elif title == 'Cloudflare and Gemini':
            slots = [(name, 0, part) for part in message.split(' | ')
                     for name in ('Cloudflare', 'Gemini') if part.startswith(name + ' ')]
        else:
            continue
        for name, offset, part in slots:
            stages = re.search(r'stage/day=([^; ]+)', part)
            if not stages:
                continue
            assert expected[offset] in actual
            labels = REFERENCE[expected[offset]].split(',')
            answers = [x.split('/')[0] for x in stages[1].split(',')]
            assert len(answers) == len(labels) == 6 and (name, offset) not in result
            result[name, offset] = [(k, a, e) for (k, _), a, e in zip(groups[offset], answers, labels)]
    return result


def score(rows, index, held):
    totals = defaultdict(lambda: [0, 0, 0])
    seen = set()
    for key, answer, label in rows:
        if label == 'hold':
            continue
        if len(index[key]) != 1:
            bucket = 'unmatched_or_ambiguous'
        else:
            case = next(iter(index[key]))
            bucket = 'held_case' if case in held else 'repeat' if case in seen else 'first'
            seen.add(case)
        for name in ('all', bucket):
            row = totals[name]
            row[0] += answer == label
            row[1] += label == 'new_incident'
            row[2] += 1
    return dict(totals)


def matched(samples, providers, index, held):
    """Use the same first scorable report per case for each provider in a comparison."""
    answers = {}
    for name in providers:
        rows = samples[name]
        answers[name] = {key: (actual, label) for key, actual, label in rows}
        assert len(rows) == len(answers[name])
    keys = set.intersection(*(set(rows) for rows in answers.values()))
    ordered = [k for k in answers[providers[0]] if k in keys]
    for key in ordered:
        assert len({rows[key][1] for rows in answers.values()}) == 1
    result = {}
    for name, rows in answers.items():
        detail = score([(key, *rows[key]) for key in ordered], index, held)
        result[name] = {k:detail.get(k, [0,0,0]) for k in ('all', 'first')}
    for bucket in ('all', 'first'):
        assert len({tuple(v[bucket][1:]) for v in result.values()}) == 1
    return result


def daily(samples, zone):
    """Count completed replies by observation start. Do not infer resets from sample volume."""
    days = defaultdict(lambda: defaultdict(int))
    first, last = min(samples), max(samples)
    for stamp, replies in sorted(samples.items()):
        day = stamp.astimezone(zone).date()
        if first.astimezone(zone).date() < day < last.astimezone(zone).date():
            counts = days[day.isoformat()]
            counts['starts'] += 1
            for (provider, _), rows in replies.items():
                counts[provider] += len(rows)
    return days


def delivery(notes, observed, counts):
    """Separate unusable replies and live-priority deferrals from incorrect answers."""
    for name in ('Groq', 'OpenRouter', 'Cloudflare', 'Gemini'):
        if (name, 0) in observed:
            counts[name]['valid'] += 1
            continue
        messages = [part for note in notes for part in note['message'].split(' | ')
                    if (note['title'] == 'Cloudflare and Gemini' and part.startswith(name + ' '))
                    or note['title'].startswith(name + ' real-report')]
        if len(messages) != 1:
            counts[name]['unverified'] += 1
            continue
        message = messages[0].lower()
        reason = ('deferred' if 'no request sent' in message else
                  'truncated' if 'finish: length' in message else
                  'timeout' if 'timed out' in message or 'timeout' in message else
                  'rate_limit' if '429' in message else 'other')
        counts[name][reason] += 1


def fallback_scores(scheduled, index, held):
    """Replay fixed orders using availability only. Never consult labels to select an answer."""
    from itertools import permutations
    result = {}
    for order in permutations(scheduled, 2):
        primary, backup = order
        rows, recovered = [], 0
        for one, two in zip(scheduled[primary], scheduled[backup], strict=True):
            assert one[0] == two[0] and one[2] == two[2]
            rows.append(two if one[1] is None else one)
            recovered += one[1] is None and two[1] is not None and one[2] != 'hold'
        outcome = score(rows, index, held)
        result[primary + '/' + backup] = [outcome['all'][0], outcome['first'][0], recovered,
            sum(a is None and label != 'hold' for _, a, label in rows)]
    return result


def prospective(rows, prior, index, held):
    """Fixed OpenRouter then Groq order selected after round 33. Keep misses in denominators."""
    seen = set(prior)
    groups = defaultdict(Counter)
    for key, primary, backup, label in rows:
        if label == 'hold':
            continue
        cases = index.get(key, set())
        if len(cases) != 1 or cases & held:
            bucket = 'unresolved'
        else:
            bucket = 'prior' if cases & prior else 'repeat' if cases & seen else 'first'
            seen.update(cases)
        answer = backup if primary is None else primary
        for name in ('all', bucket):
            stats = groups[name]
            stats['scorable'] += 1
            stats['route'] += answer == label
            stats['groq'] += backup == label
            stats['always_new'] += label == 'new_incident'
            stats['unanswered'] += answer is None
            stats['fallback'] += primary is None and backup is not None
    return groups


def free_route(notes, replies, models):
    messages = [note['message'] for note in notes if note['title'].startswith('OpenRouter real-report')]
    message = messages[0] if len(messages) == 1 else ''
    model = message.partition(',')[0]
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+:free', model):
        model = 'unattributed'
    stats = models[model]
    stats['batches'] += 1
    rows = replies.get(('OpenRouter', 0))
    if rows:
        stats['valid'] += 1
        for _, answer, label in rows:
            if label != 'hold':
                stats['scorable'] += 1
                stats['correct'] += answer == label
                stats['always_new'] += label == 'new_incident'
    elif 'finish: length' in message:
        stats['truncated'] += 1
        if '3072 output tokens; 3072 reasoning tokens' in message:
            stats['all_reasoning'] += 1
    else:
        stats['other'] += 1


def completed_days(history):
    """Use whole UTC calendar days between observations, with no rolling-window overlap."""
    start, end = min(history).date(), max(history).date()
    day = start + timedelta(days=1)
    summary = {}
    while day < end:
        starts = sorted(stamp for stamp in history if stamp.date() == day)
        assert len(starts) <= 6
        outcomes = defaultdict(Counter)
        stats = defaultdict(Counter)
        seen = defaultdict(set)
        for stamp in starts:
            notes, replies = history[stamp]
            delivery(notes, replies, outcomes)
            for (provider, _), rows in replies.items():
                for key, answer, label in rows:
                    assert key not in seen[provider]
                    seen[provider].add(key)
                    stats[provider]['valid'] += 1
                    if label != 'hold':
                        stats[provider]['scored'] += 1
                        stats[provider]['correct'] += answer == label
                        stats[provider]['always_new'] += label == 'new_incident'
        for name in ('Groq','OpenRouter','Cloudflare','Gemini'):
            assert sum(outcomes[name].values()) == len(starts)
            stats[name]['valid'] += 0
            for reason, n in outcomes[name].items():
                if reason != 'valid':
                    stats[name][reason] = n
        summary[day.isoformat()] = dict(starts=len(starts), unused_starts=6-len(starts), providers=stats)
        day += timedelta(days=1)
    print('::notice title=Whole UTC samples::' + json.dumps(summary))


def prospective_audit(runs, index, held, models, history):
    schedule = distinct_schedule()
    prior = {case for (n, _), batch in schedule.items() if n < 33
             for key, _ in batch for case in index.get(key, ())}
    rows = []
    completed = []
    delivery_counts = defaultdict(Counter)
    previous = datetime.fromisoformat(runs[33]['created_at'].replace('Z', '+00:00'))
    for n in range(34, 47):
        keys = [key for key, _ in schedule[n-1, 0]]
        labels = REFERENCE[','.join(keys)].split(',')
        assert len(labels) == len(keys) == 6
        run = runs.get(n)
        if not run or run['status'] != 'completed':
            continue
        assert run['run_attempt'] == 1 and run['conclusion'] == 'success'
        job, = get(f"actions/runs/{run['id']}/jobs")['jobs']
        check = int(job['check_run_url'].split('/')[-1])
        stamp = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
        assert stamp - previous >= timedelta(hours=4)
        previous = stamp
        notes = get(f'check-runs/{check}/annotations?per_page=100')
        replies = predictions(notes, n)
        history[stamp] = (notes, replies)
        delivery(notes, replies, delivery_counts)
        free_route(notes, replies, models)
        for provider in ('OpenRouter', 'Groq'):
            if (provider, 0) in replies:
                assert [(k, l) for k, _, l in replies[provider, 0]] == list(zip(keys, labels))
        def answers(provider):
            return [a for _, a, _ in replies[provider, 0]] if (provider, 0) in replies else [None]*6
        rows.extend(zip(keys, answers('OpenRouter'), answers('Groq'), labels, strict=True))
        completed.append(n)
    assert len({r[0] for r in rows}) == len(rows)
    print('::notice title=Prospective fallback::' + json.dumps(dict(
        rounds=completed, scores=prospective(rows, prior, index, held), delivery=delivery_counts)))
    return len(completed)


def main():
    test = prospective([('a','none','arrest','arrest'), ('b',None,'none','none'),
                        ('c',None,None,'none'), ('d','none',None,'hold')],
                       {1}, {'a':{1},'b':{2},'c':{2}}, set())
    assert test['all'] == dict(scorable=3, route=1, groq=2, always_new=0, unanswered=1, fallback=1)
    assert test['prior']['route'] == 0 and test['first']['route'] == test['repeat']['unanswered'] == 1
    from itertools import combinations
    example = {'a': [('x','hold','hold'), ('y','none','none'), ('z','none','new_incident')],
               'b': [('z','new_incident','new_incident'), ('y','new_incident','none'), ('x','none','hold')]}
    trial = matched(example, ('a','b'), {k:{1} for k in 'xyz'}, set())
    assert trial['a']['first'] == [1,0,1] and trial['b']['first'] == [0,0,1]
    assert trial['b']['all'] == [1,1,2]
    events = json.loads(subprocess.check_output(['git','show',SNAPSHOT + ':data/events.json']))
    index, held = defaultdict(set), set()
    for i, event in enumerate(events):
        if event.get('uv') or event.get('orphan'):
            held.add(i)
        for row in event['reports']:
            index[row['id']].add(i)
    runs = get('actions/workflows/provider-test.yml/runs?branch=codex%2Fprovider-test&per_page=100')['workflow_runs']
    by_number = {r['run_number']: r for r in runs}
    models = defaultdict(Counter)
    history = {}
    fresh = prospective_audit(by_number, index, held, models, history)
    samples = defaultdict(list)
    observations = {}
    outcomes = defaultdict(Counter)
    scheduled = defaultdict(list)
    for n in range(21, 34):
        run = by_number[n]
        assert run['conclusion'] == 'success' and run['run_attempt'] == 1
        job, = get(f"actions/runs/{run['id']}/jobs")['jobs']
        check = int(job['check_run_url'].split('/')[-1])
        notes = get(f'check-runs/{check}/annotations?per_page=100')
        observed = predictions(notes, n)
        delivery(notes, observed, outcomes)
        free_route(notes, observed, models)
        shared = observed['Groq', 0]
        for provider in outcomes:
            reply = observed.get((provider, 0))
            scheduled[provider].extend(reply or [(key, None, label) for key, _, label in shared])
        stamp = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
        assert not observations or stamp - max(observations) >= timedelta(hours=4)
        observations[stamp] = observed
        history[stamp] = (notes, observed)
        for (provider, batch), rows in sorted(observed.items()):
            samples[provider].extend(rows)
            if not batch and provider == 'Groq':
                samples['Groq shared'].extend(rows)
    assert sum(v['batches'] for v in models.values()) == len(observations) + fresh
    assert all(v['batches'] == v['valid'] + v['truncated'] + v['other'] for v in models.values())
    print('::notice title=Free route delivery::' + json.dumps(models))
    completed_days(history)
    expected = {'Groq':[218,224,279], 'Groq shared':[54,56,68], 'OpenRouter':[45,38,49],
                'Cloudflare':[41,37,44], 'Gemini':[29,27,35]}
    for name, reference in expected.items():
        result = score(samples[name], index, held)
        assert result.get('all') == reference, name
    print('::notice title=Case audit::' + json.dumps({name:score(rows,index,held) for name,rows in samples.items()}))
    coverage = {}
    for name, rows in scheduled.items():
        assert len(rows) == 6 * len(observations) == 6 * sum(outcomes[name].values())
        assert len({key for key, _, _ in rows}) == len(rows)
        result = score(rows, index, held)
        coverage[name] = dict(batches=outcomes[name], correct=result['all'][0],
                              scorable=result['all'][2], first=result['first'],
                              unanswered=sum(a is None and label != 'hold' for _, a, label in rows))
    assert len({(v['scorable'], *v['first'][1:]) for v in coverage.values()}) == 1
    print('::notice title=Shared scheduled coverage::' + json.dumps(coverage))
    print('::notice title=Fixed fallback replay::' + json.dumps(fallback_scores(scheduled, index, held)))
    for zone in (timezone.utc, ZoneInfo('America/Los_Angeles')):
        print(f'::notice title=Interior days {zone}::' + json.dumps(daily(observations, zone)))
    providers = ('Groq shared', 'OpenRouter', 'Cloudflare', 'Gemini')
    for group in [providers, *combinations(providers, 2)]:
        result = matched(samples, group, index, held)
        print('::notice title=Matched ' + ' vs '.join(group) + '::' + json.dumps(result))


if __name__ == '__main__':
    main()
