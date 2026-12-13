"""Exercise a synthetic pre-dispatch claim on engine-test, without provider credentials."""
import json
import os
import time
import subprocess
import sys
import uuid
from pathlib import Path

from v4_archive import form_revision, read_archive_report


def publish(path):
    # A normal push can succeed only from a current branch tip. A stale writer must
    # stop before dispatch. A unique commit distinguishes competing identical claims.
    subprocess.run(['git', 'add', '-f', '--', str(path)], check=True)
    subprocess.run(['git', '-c', 'user.name=archive-test', '-c', 'user.email=actions@users.noreply.github.com',
                    'commit', '-m', f'Archive test checkpoint {uuid.uuid4()}',
                    '--', str(path)], check=True)
    subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/engine-test'], check=True)


def interrupted(record):
    print('::notice title=Synthetic dispatch::Provider boundary reached after remote claim', flush=True)
    os._exit(17)


def unexpected(record):
    raise AssertionError('Repeated simulated provider request')


def complete(batch):
    (report, _), = batch
    return {report['id']: {'id': report['id'], 'kind': 'new_incident', 'type': 'accident',
                           'registering_force': 'pune_rural', 'ambulance_minutes': 0}}


if __name__ == '__main__':
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test':
        raise SystemExit('Requires engine-test')
    mode = sys.argv[1]
    if mode in ('real-save', 'real-resume'):
        import engine
        from v4_form_probe import GROQ_MODEL, body, groq_form, record
        from v4_provider_pilot import REPORTS

        samples = [(record, body, 'accident')]
        dates = {row['id']: row['d'] for row in json.loads(Path('data/incidents.json').read_text(encoding='utf-8'))}
        for rid, summary, expected in REPORTS:
            if rid in {'10ok8ly', 'qbhrg1', '1639gkz', 'mlvir4', '19v9a9x'}:
                samples.append(({'id': rid, 'd': dates[rid], 't': summary}, 'Pune district. ' + summary, expected))
        calls = []

        def read_probe(batch):
            (report, text), = batch
            if calls:
                time.sleep(max(0, 65 - (time.monotonic() - calls[-1])))
            calls.append(time.monotonic())
            form = groq_form(report, text)
            # Keep only the fields under test, never free text from the model.
            fields = ('id', 'kind', 'type', 'registering_force')
            return {report['id']: {key: form.get(key) for key in fields}}

        db = Path('_test') / f'archive-form-probe-{form_revision()}.sqlite'
        if mode == 'real-resume' and not db.is_file():
            raise RuntimeError('Missing checkpoint for this reading form')
        reader = read_probe if mode == 'real-save' else unexpected
        matched = 0
        after_rules = 0
        for report, text, expected in samples:
            state, answer = read_archive_report(db, report, text, GROQ_MODEL, reader, checkpoint=publish)
            if state != 'saved':
                raise AssertionError('Archive probe needs review')
            if report == record and answer.get('facts', {}).get('registering_force') != 'pune_rural':
                raise AssertionError('Saved force changed')
            after_rules += engine.fraud_category(answer['c'], report['t']) == expected
            if answer.get('c') == expected:
                matched += 1
            else:
                print(f"::notice title=Category mismatch::{report['id']} expected {expected}, received {answer.get('c')}")
        print(f'::notice title=Archive form {mode}::{len(samples)} saved, {matched} category matches, {len(calls)} calls')
        print(f'::notice title=Archive fraud rule::{after_rules}/{len(samples)} matched after the fraud rule')
        sys.exit(0)
    db = Path('_test') / ('synthetic-archive-' + str(int(os.environ['GITHUB_RUN_ID'])) + '.sqlite')
    record = {'id': 'synthetic-interruption'}
    finished = {'id': 'synthetic-completed', 't': 'Report registered by Pune Rural Police'}
    if mode == 'interrupt':
        read_archive_report(db, finished, '', 'test', complete, checkpoint=publish)
        read_archive_report(db, record, '', 'test', interrupted, checkpoint=publish)
        raise AssertionError('Expected simulated interruption')
    if mode != 'resume' or not db.is_file():
        raise AssertionError('Missing remote checkpoint')
    state, saved = read_archive_report(db, finished, '', 'test', unexpected, checkpoint=publish)
    if (state != 'saved' or saved.get('c') != 'accident'
            or saved.get('facts') != {'registering_force': 'pune_rural', 'ambulance_minutes': 0}):
        raise AssertionError('Completed form did not survive remote restart')
    print('::notice title=Archive answer restored::Saved category, force and zero duration reused without dispatch')
    if read_archive_report(db, record, '', 'test', unexpected, checkpoint=publish) != ('needs_review', None):
        raise AssertionError('Uncertain request must be held')
    print('::notice title=Durable archive claim::Fresh checkout held the interrupted request without redispatch')
