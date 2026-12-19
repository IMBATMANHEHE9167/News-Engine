"""Replay historical article evidence with Git only. Never dispatch or update a checkpoint."""
import ast
import csv
import json
import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path

from v4_article_probe import reading_candidates, rehearse_restart
from v4_queue import article_revision, PAUSED_HOSTS


@lru_cache(maxsize=None)
def rules(ref):
    found = {}
    for path, names in [('v4_article_probe.py', ('article_terms','classify','probe','reviewed_host','StopRedirect','MAX_PAGE_BYTES')),
                        ('engine.py', ('page_head','strip','decode','tag','meta_of','parse_published','I','WS')),
                        ('v4_queue.py', ('link_issue',))]:
        tree = ast.parse(subprocess.check_output(['git','show',ref+':collector/'+path]))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names:
                found[node.name] = ast.dump(node)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in names:
                        found[target.id] = ast.dump(node)
    return found


def replay(*, combined=False):
    with Path(__file__).with_name('v4_article_origins.tsv').open(encoding='utf-8') as stream:
        origins = list(csv.DictReader(stream, delimiter='\t'))
    if len(origins) != 22 or len({r['report_id'] for r in origins}) != len(origins):
        raise ValueError('Missing or duplicate origin')
    if combined:
        with Path(__file__).with_name('v4_article_baseline.tsv').open(encoding='utf-8') as stream:
            origins.extend(csv.DictReader(stream, delimiter='\t'))
        if len(origins) != 38 or len({r['report_id'] for r in origins}) != 38:
            raise ValueError('Missing or duplicate baseline')
    blocked = PAUSED_HOSTS.union({'indianexpress.com', 'pudhari.news', 'punecitylive.in', 'punemirror.com',
                                  'www.esakal.com', 'www.freepressjournal.in', 'www.loksatta.com',
                                  'www.punekarnews.in'})
    inventory = json.loads(Path('archive-inventory.json').read_text())
    current = rules('HEAD')
    if len(current) != 15:
        raise ValueError('Incomplete rule comparison')
    revisions, snapshots = {}, {}
    counts = Counter()
    for origin in origins:
        key = origin['report_id']
        source, snapshot = origin['test_commit'], origin['main_snapshot']
        if not all(re.fullmatch('[a-f0-9]{40}', ref) for ref in (source, snapshot)):
            raise ValueError('Invalid reference')
        if origin['compared_functions_changed'] != 'identical' or rules(source) != current:
            counts['different_rules'] += 1
            continue
        snapshots.setdefault(snapshot, {})[key] = origin['report_revision']
    for snapshot, expected in snapshots.items():
        rows = json.loads(subprocess.check_output(['git', 'show', snapshot + ':data/incidents.json']))
        for key, revision in expected.items():
            row, = [r for r in rows if r['id'] == key]
            if article_revision(row) != revision:
                raise ValueError('Historical revision mismatch')
            revisions[key] = revision
    rows = json.loads(subprocess.check_output(['git', 'show', inventory['snapshot'] + ':data/incidents.json']))
    candidates, reasons = reading_candidates(rows, inventory['reports'],
                                            dict.fromkeys(revisions, 'headline_and_body_match'),
                                            revisions, blocked)
    counts.update(reasons)
    counts['missing'] = len(origins) - sum(counts.values())
    batches = rehearse_restart(candidates, blocked)
    if counts['missing'] < 0 or sum(batches) != len(candidates):
        raise ValueError('Unreconciled historical replay')
    print('::notice title=Historical article replay::' + json.dumps(dict(counts, batches=batches)))
    return {row['id']: revisions[row['id']] for row in candidates}


if __name__ == '__main__':
    replay(combined=True)
