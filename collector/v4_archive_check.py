"""Replay a restart against the same checkpoint file on separate processes."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from v4_archive import process_report


def run_worker(folder, mode):
    def reader(record):
        with (folder / 'calls').open('a', encoding='utf-8') as log:
            log.write(record['id'] + '\n')
        if mode == 'interrupt':
            raise SystemExit(17)
        return {'v': 5, 'ok': True, 'facts': {'cases_solved': 0}}

    report_id = 'unfinished' if mode in ('interrupt', 'retry') else 'complete'
    print(json.dumps(process_report(folder / 'archive.sqlite', {'id': report_id}, 5, reader)))


if __name__ == '__main__':
    if sys.argv[2:] == ['verify-restored']:
        folder = Path(sys.argv[1])
        for mode, expected in [('resume', ['saved', {'v': 5, 'ok': True, 'facts': {'cases_solved': 0}}]),
                               ('retry', ['needs_review', None])]:
            output = subprocess.check_output([sys.executable, __file__, str(folder), mode], text=True)
            if json.loads(output) != expected:
                raise AssertionError('Restored checkpoint returned the wrong reading state')
        if (folder / 'calls').read_text().splitlines() != ['complete', 'unfinished']:
            raise AssertionError('Restored runner repeated a provider call')
        print('::notice title=Fresh runner verified::Both reports restored without another simulated request.')
    elif len(sys.argv) > 1:
        run_worker(Path(sys.argv[1]), sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as directory:
            def worker(mode, expected=0):
                result = subprocess.run([sys.executable, __file__, directory, mode], capture_output=True, text=True)
                if result.returncode != expected:
                    raise RuntimeError(f'{mode} exited {result.returncode}: {result.stderr}')
                return json.loads(result.stdout) if expected == 0 else None

            first = worker('save')
            if first != ['saved', {'v': 5, 'ok': True, 'facts': {'cases_solved': 0}}] or worker('resume') != first:
                raise AssertionError('Saved report failed to resume')
            worker('interrupt', 17)
            if worker('retry') != ['needs_review', None]:
                raise AssertionError('Uncertain request was retried')
            if (Path(directory) / 'calls').read_text().splitlines() != ['complete', 'unfinished']:
                raise AssertionError('Duplicate provider call after restart')
            print('::notice title=Archive checkpoint::Saved reading reused; interrupted request held. Two simulated calls.')
