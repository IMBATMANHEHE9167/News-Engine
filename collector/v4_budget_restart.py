"""Offline two-run test of persisted quota reservations. Synthetic data only."""
import os
from datetime import datetime, timezone
from pathlib import Path

from v4_archive import GeminiBudget, process_report
from v4_provider_pilot import GEMINI_MODEL


def run():
    previous = os.environ.get('PREVIOUS_RUN')
    folder = Path('checkpoint')
    database = folder / 'budget.sqlite'
    marker = folder / 'source.txt'
    if previous:
        assert database.is_file() and marker.read_text() == previous != os.environ['GITHUB_RUN_ID']
    else:
        folder.mkdir()
        marker.write_text(os.environ['GITHUB_RUN_ID'])
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    state = dict(updated=now.isoformat(), day='2026-12-18', unread=0, second=0, expert=0,
                 waiting=0, caps={GEMINI_MODEL: 100}, used={GEMINI_MODEL: 72}, rested={})
    budget = GeminiBudget(lambda: (state, [], 0), lambda: now)
    calls = []

    def read(row):
        assert not previous
        calls.append(row['id'])
        if row['id'] == 'uncertain':
            raise TimeoutError()
        return {'v': 1, 'ok': True}

    def attempt(key):
        return process_report(database, {'id': key}, 1, read, can_claim=budget)

    assert attempt('complete') == ('saved', {'v': 1, 'ok': True})
    if not previous:
        try:
            attempt('uncertain')
        except TimeoutError:
            pass
    assert attempt('uncertain') == ('needs_review', None)
    assert attempt('over-budget') == ('deferred', None)
    assert calls == ([] if previous else ['complete', 'uncertain'])
    print(f'::notice title=Budget restart::Prior run {previous or "none"}, {len(calls)} simulated calls')


if __name__ == '__main__':
    run()
