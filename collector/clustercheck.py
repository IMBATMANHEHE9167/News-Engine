"""Engine-test check of the cluster judge (llm.judge_clusters): the stored reports' cases are built, the sets of reports
whose verdicts contradict each other are sorted by the AI once (at most CFG per_run clusters requests: a few of the free
allowance), and the answers and their effect on the cases are printed. Nothing is saved."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import engine as E
import cases as C
import llm
from ml import embed

DATA = Path(__file__).resolve().parent.parent / 'data'
items = json.loads((DATA / 'incidents.json').read_text('utf-8'))
for r in items:
    E.apply_llm(r)
cats = {c['id'] for c in E.CATS}
judged = [r for r in items if r.get('c') in cats and not r.get('nx')]
by_id = {r['id']: r for r in judged}


def meaning(r):
    L = E.best_reading(r) or {}
    return '. '.join(x for x in (L.get('cl', ''), L.get('s', '')) if x) or r['t']


vec = embed([dict(id=r['id'], t=meaning(r)) for r in judged])
verdicts = json.loads((DATA / 'pairs4.json').read_text('utf-8'))
ev, ask = C.build(judged, vec, verdicts)
kept = lambda evs: sum(1 for k, v in verdicts.items() if E.same(v) and len({where(evs).get(x) for x in k.split('|')} - {None}) == 2)
where = lambda evs: {r['id']: n for n, e in enumerate(evs) for r in e['reports']}
print('cases %d; contradiction sets %d; same-verdicts kept apart %d' % (len(ev), len(C.CLUSTERS), kept(ev)))
sets = [list(c) for c in C.CLUSTERS]
before = dict(verdicts)
asked = llm.judge_clusters(sets, verdicts, by_id, expert=True)
print('requests made: %d; errors: %s' % (asked, json.dumps(llm.Session().state.get('errors', [])[-3:])))
for c in sets:
    changed = [k for k in verdicts if verdicts[k] != before.get(k) and all(x in c for x in k.split('|'))]
    print('\nSET (%d reports)%s' % (len(c), ' sorted' if changed else ' not sorted'))
    if changed:
        groups = []
        for rid in c:
            g = next((g for g in groups if verdicts.get('|'.join(sorted((rid, g[0])))) == 'same'), None)
            (g.append(rid) if g else groups.append([rid]))
        for n, g in enumerate(groups, 1):
            for rid in g:
                print('  incident %d: %s' % (n, by_id[rid]['t'][:110]))
    else:
        for rid in c:
            print('  %s' % by_id[rid]['t'][:110])
ev2, _ = C.build(judged, vec, verdicts)
print('\nafter: cases %d; contradiction sets %d; same-verdicts kept apart %d' % (len(ev2), len(C.CLUSTERS), kept(ev2)))
