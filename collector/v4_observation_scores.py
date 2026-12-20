"""Reconcile existing provider observations. No report content or provider credentials."""
import json
import os
import re
import subprocess
from collections import defaultdict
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
    assert actual == set(expected), number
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


def main():
    events = json.loads(subprocess.check_output(['git','show',SNAPSHOT + ':data/events.json']))
    index, held = defaultdict(set), set()
    for i, event in enumerate(events):
        if event.get('uv') or event.get('orphan'):
            held.add(i)
        for row in event['reports']:
            index[row['id']].add(i)
    runs = get('actions/workflows/provider-test.yml/runs?branch=codex%2Fprovider-test&per_page=100')['workflow_runs']
    by_number = {r['run_number']: r for r in runs}
    samples = defaultdict(list)
    for n in range(21, 32):
        run = by_number[n]
        assert run['conclusion'] == 'success' and run['run_attempt'] == 1
        job, = get(f"actions/runs/{run['id']}/jobs")['jobs']
        check = int(job['check_run_url'].split('/')[-1])
        observed = predictions(get(f'check-runs/{check}/annotations?per_page=100'), n)
        for (provider, batch), rows in sorted(observed.items()):
            samples[provider].extend(rows)
            if not batch and provider == 'Groq':
                samples['Groq shared'].extend(rows)
    expected = {'Groq':[182,189,235], 'Groq shared':[44,47,57], 'OpenRouter':[40,34,44],
                'Cloudflare':[35,32,38], 'Gemini':[18,18,24]}
    for name, reference in expected.items():
        result = score(samples[name], index, held)
        print(f'::notice title=Case audit {name}::' + json.dumps(result))
        assert result.get('all') == reference, name


if __name__ == '__main__':
    main()
