"""Exercise a synthetic pre-dispatch claim on engine-test, without provider credentials."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

from v4_archive import process_report


def publish(path):
    # A normal push can succeed only from a current branch tip. A stale writer must
    # stop before dispatch. A unique commit distinguishes competing identical claims.
    subprocess.run(['git', 'add', '-f', '--', str(path)], check=True)
    subprocess.run(['git', '-c', 'user.name=archive-test', '-c', 'user.email=actions@users.noreply.github.com',
                    'commit', '-m', f'Synthetic archive checkpoint {uuid.uuid4()}',
                    '--', str(path)], check=True)
    subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/engine-test'], check=True)


def interrupted(record):
    print('::notice title=Synthetic dispatch::Provider boundary reached after remote claim', flush=True)
    os._exit(17)


def unexpected(record):
    raise AssertionError('Repeated simulated provider request')


if __name__ == '__main__':
    if os.environ.get('GITHUB_REF') != 'refs/heads/engine-test':
        raise SystemExit('Requires engine-test')
    mode = sys.argv[1]
    db = Path('_test') / ('synthetic-archive-' + str(int(os.environ['GITHUB_RUN_ID'])) + '.sqlite')
    record = {'id': 'synthetic-interruption'}
    if mode == 'interrupt':
        process_report(db, record, 5, interrupted, checkpoint=publish)
        raise AssertionError('Expected simulated interruption')
    if mode != 'resume' or not db.is_file():
        raise AssertionError('Missing remote checkpoint')
    if process_report(db, record, 5, unexpected, checkpoint=publish) != ('needs_review', None):
        raise AssertionError('Uncertain request must be held')
    print('::notice title=Durable archive claim::Fresh checkout held the interrupted request without redispatch')
