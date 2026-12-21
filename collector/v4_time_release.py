"""Compare live and isolated reader output without article or provider access."""
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import patch


def insert_guard():
    source = Path('collector/llm.py')
    live = source.read_bytes()
    tested = Path(__file__).with_name('tested.py').read_bytes()
    guard = tested[tested.index(b'    # Retain unrelated answers'):tested.index(b"    out['form_revision'] = form_revision()")]
    marker = b"    if ok and f.get('story_stage') in E.STORY_STAGES:"
    assert guard.count(b'out.pop(') == 3 and live.count(marker) == 1 and guard not in live
    source.write_bytes(live.replace(marker, guard + marker))


def compare(candidate):
    import engine
    import llm
    failures = dict(clock=0, period=0, count=0, footage=0, judge=0)
    for clock in ('12:60', '24:00', '9:30', 'unknown', '23:99'):
        form = dict(kind='new_incident', type='theft', time=clock, part_of_day='dawn',
                    offenders=-1, incident_date='2026-12-20', incident_date_certain=True)
        reading = llm.compact(form, 'synthetic')
        for name, key in [('clock','tm'), ('period','pd'), ('count','n')]:
            failures[name] += key in reading
        legacy = dict(reading, tm=clock)
        report = dict(c='theft', t='CCTV footage goes viral', d='2026-12-20T06:00:00Z')
        with patch.object(engine, 'verdict', return_value=legacy):
            engine.apply_llm(report)
            failures['footage'] += bool(report.get('ip'))
            failures['judge'] += ' about ' in llm._side(report)
    # Live compaction already strips the literal 'unknown'. The legacy replay
    # deliberately supplies that value directly to the engine as well.
    expected = dict(clock=4, period=5, count=5, footage=5, judge=5)
    assert failures == (dict.fromkeys(expected, 0) if candidate else expected), failures
    for time in ('00:00', '10:30', '23:59'):
        for count in (0, 2):
            saved = llm.compact(dict(kind='new_incident', type='theft', time=time,
                                     part_of_day='morning', offenders=count), 'synthetic')
            assert (saved['tm'], saved['n'], saved['pd']) == (time, count, 'morning')
    rows = json.loads(Path('data/incidents.json').read_bytes())
    digest = hashlib.sha256()
    for row in rows:
        engine.apply_llm(row)
        digest.update(json.dumps([row, llm._side(row)], sort_keys=True).encode())
    reference = Path(__file__).with_name('before.digest')
    if candidate:
        assert reference.read_text() == digest.hexdigest(), 'Saved replay changed'
    else:
        reference.write_text(digest.hexdigest())
    print('::notice title=Time replay::' + json.dumps(dict(candidate=candidate, reports=len(rows),
                                                        invalid_retained=failures)))


if __name__ == '__main__':
    if sys.argv[1] == 'insert':
        insert_guard()
    else:
        compare(sys.argv[1] == 'after')
