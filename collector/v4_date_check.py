"""Compare certain, unambiguous hand-coded dates with cases on the v4 snapshot."""
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


FIXTURE = Path(__file__).with_name('v4_incident_dates.tsv')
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


if __name__ == '__main__':
    baseline, candidate = [json.loads(Path(path).read_text(encoding='utf-8')) for path in sys.argv[1:]]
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
