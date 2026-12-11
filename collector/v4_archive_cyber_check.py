"""Small, fixed cyber sample. Persist only controlled fields, never article text."""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import llm
from v4_archive import read_archive_report
from v4_archive_remote_check import publish
from v4_form_probe import GROQ_MODEL, groq_form


EXAMPLES = [
    ('A retired lecturer reported an online purchase scam to police.', 'education'),
    ('A retired bank clerk reported an online investment scam to police.', 'banking'),
    ('A resident reported an online investment scam to police.', None),
]


def run(resume):
    signature = json.dumps([llm.VERSION, llm.SYSTEM, llm.ITEM], sort_keys=True).encode()
    revision = hashlib.sha256(signature).hexdigest()[:16]
    database = Path('_test') / f'fictional-cyber-{revision}.sqlite'
    if resume and not database.exists():
        raise RuntimeError('Missing sample checkpoint')
    calls = []

    def fetch(batch):
        if resume:
            raise AssertionError('A saved report required another provider call')
        if calls:
            time.sleep(max(0, 65 - (time.monotonic() - calls[-1])))
        calls.append(time.monotonic())
        (report, text), = batch
        form = groq_form(report, text)
        fields = {'id', 'kind', 'type', 'story_stage', 'incident_date', 'incident_date_certain'}
        fields.update(llm.CATEGORY_FIELDS['cyber'], llm.COMMON_CHOICES, llm.COMMON_LISTS, llm.COMMON_COUNTS)
        return {report['id']: {key: form[key] for key in fields if key in form}}

    categories = sectors = unsupported = invented_force = 0
    for index, (summary, sector) in enumerate(EXAMPLES):
        report = {'id': f'fictional-{index}', 'd': '2025-01-01T00:00:00Z', 't': summary}
        try:
            state, answer = read_archive_report(database, report, 'Pune district. ' + summary,
                                                GROQ_MODEL, fetch, checkpoint=publish)
        except Exception as error:
            print(f'::error title=Sample checkpoint::{index} {type(error).__name__}')
            raise
        if state != 'saved':
            raise RuntimeError('Uncertain request awaiting review')
        facts = answer.get('facts', {})
        categories += answer['c'] == 'cyber'
        sectors += facts.get('retired_from_sector') == sector
        unsupported += any(key in facts for key in ('frozen_rupees', 'refunded_rupees'))
        invented_force += 'registering_force' in facts
        print(f'::notice title=Fictional example {index}::{answer["c"]}, '
              f'unsupported force={"registering_force" in facts}')
    print(f'::notice title=Cyber archive sample::{revision}, {len(calls)} calls, '
          f'{categories}/3 categories, {sectors}/3 retirement sectors, {unsupported} unsupported recovery amounts, '
          f'{invented_force} unsupported forces')
    if (categories, sectors, unsupported, invented_force) != (3, 3, 0, 0):
        raise AssertionError('Archive evidence checks failed')


if __name__ == '__main__':
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test':
        raise SystemExit('Requires engine-test')
    run(sys.argv[1] == 'resume')
