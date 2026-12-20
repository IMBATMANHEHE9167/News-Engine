"""Exercise date handling on synthetic inputs without calling a provider."""
import json
import sys
from unittest.mock import patch

import engine
import llm


def check(kind, day, certainty, expected):
    form = dict(kind=kind, type='violence', incident_date=day)
    if certainty is not None:
        form['incident_date_certain'] = certainty
    saved = json.loads(json.dumps(llm.compact(form, 'synthetic')))
    record = dict(c='violence', t='Synthetic report', d='2026-12-20T06:00:00Z')
    with patch.object(engine, 'verdict', return_value=saved):
        engine.apply_llm(record)
    assert bool(record.get('ip')) == expected, (kind, day, certainty, saved, record)
    assert record['i'] == (day if expected else '2026-12-20')


if __name__ == '__main__':
    mode = sys.argv[1]
    assert mode in ('before', 'after')
    for kind, day in [('development', '2023-05-12'), ('new_incident', '2026-12-19')]:
        for value in ['false', 'true', 'unknown', 1, ['false'], {'value': False}]:
            check(kind, day, value, mode == 'before')
        for value in [False, None, 0, '']:
            check(kind, day, value, False)
        check(kind, day, True, True)
        for invalid in ['2026-12-21', '2026-02-30', 'unknown']:
            check(kind, invalid, True, False)
    check('new_incident', '2023-05-12', True, False)
    print(f'::notice title=Reader date certainty {mode}::29 cases passed, '
          f'{12 if mode == "before" else 0} malformed flags accepted as certain')
