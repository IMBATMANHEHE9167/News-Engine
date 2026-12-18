"""Allocate disjoint six-report cohorts from a pinned copy of production news readings."""
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from functools import lru_cache


@lru_cache(maxsize=1)
def ordered_reports():
    snapshot = '0c9847a217587007889acd0e115e39c94c4db844'
    raw = subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json'])
    reports = {}
    for report in json.loads(raw):
        if report.get('c') not in {'accident', 'fire'}:
            continue
        summary = (report.get('L') or {}).get('s') or ''
        if not summary.isascii() or not 50 <= len(summary) <= 800:
            continue
        if re.search(r'child|minor|student|juvenile|rape|sexual|molest|girl|boy|school', summary, re.I):
            continue
        # Remove capitalised tokens, including personal and place names. Keep only the account of the event.
        summary = re.sub(r"\b[A-Z][\w'.-]*", '[redacted]', summary)
        reports[report['id']] = summary
    return sorted(reports.items())


@lru_cache(maxsize=1)
def distinct_schedule():
    ordered = ordered_reports()
    midpoint = len(ordered) // 12 * 6
    # Preserve the first 20 allocations. Reserve the end of the first half
    # for replacements, beyond all shared batches the second half supports.
    windows = min(midpoint // 6, (len(ordered) - midpoint) // 18)
    reserve = iter(reversed(ordered[windows * 6:midpoint]))
    seen = set()
    schedule = {}
    for index in range(windows):
        for offset in range(4):
            start = index * 6 if not offset else midpoint + index * 18 + (offset - 1) * 6
            batch = []
            for item in ordered[start:start+6]:
                while True:
                    text = ' '.join(item[1].casefold().split())
                    if index < 20 or text not in seen:
                        break
                    item = next(reserve, None)
                    if item is None:
                        raise ValueError('No distinct replacement reports')
                seen.add(text)
                batch.append(item)
            schedule[index, offset] = batch
    return schedule


def select_batch(extra=0):
    # GitHub run numbers are stable across retries and advance once per workflow run.
    start = (int(os.environ['GITHUB_RUN_NUMBER']) - int(os.environ['PHASE_A_FIRST_RUN'])) * 6
    ordered = ordered_reports()
    midpoint = len(ordered) // 12 * 6
    if start >= 120:
        selected = distinct_schedule().get((start // 6, extra), [])
    elif extra:
        start = midpoint + start * 3 + (extra - 1) * 6
        selected = ordered[start:start + 6]
    else:
        selected = ordered[start:start + 6]
    if start < 0 or len(selected) != 6 or (not extra and start + 6 > midpoint):
        raise ValueError('No unused six-report cohort at this offset')
    print('::notice title=Phase A cohort::' + datetime.now(timezone.utc).isoformat()
          + ' ' + ','.join(key for key, _ in selected))
    return selected
