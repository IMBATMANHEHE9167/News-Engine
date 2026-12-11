"""Exercise a synthetic pre-dispatch claim on engine-test, without provider credentials."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

from v4_archive import read_archive_report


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
        from v4_form_probe import GROQ_MODEL, body, groq_form, record

        def read_probe(batch):
            (report, text), = batch
            form = groq_form(report, text)
            # Keep only the fields under test, never free text from the model.
            fields = ('id', 'kind', 'type', 'registering_force')
            return {report['id']: {key: form.get(key) for key in fields}}

        db = Path('_test/archive-form-probe.sqlite')
        reader = read_probe if mode == 'real-save' else unexpected
        state, answer = read_archive_report(db, record, body, GROQ_MODEL, reader, checkpoint=publish)
        if (state != 'saved' or answer.get('c') != 'accident'
                or answer.get('facts', {}).get('registering_force') != 'pune_rural'):
            raise AssertionError('Archive probe needs review')
        print(f'::notice title=Archive form {mode}::Accident and Pune Rural verified')
        sys.exit(0)
    db = Path('_test') / ('synthetic-archive-' + str(int(os.environ['GITHUB_RUN_ID'])) + '.sqlite')
    record = {'id': 'synthetic-interruption'}
    finished = {'id': 'synthetic-completed'}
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
