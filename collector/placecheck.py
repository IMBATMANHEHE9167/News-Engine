"""Place check (engine-test): what the place list holds, how every stored report and situation is placed now against
before, the permanent place tests, and examples to look at. Reads only stored data; asks no AI, fetches nothing.
usage: python placecheck.py [probe regex ...]"""
import copy
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import engine as E
import places as PL

DATA = Path(__file__).resolve().parent.parent / 'data'
GOLD = json.loads(Path(__file__).with_name('golden.json').read_text('utf-8'))
PROBES = sys.argv[1:] or [
    r'vaikunth|vaikunt|वैकुंठ', r'mohamm?[ae]dwadi|mohammed ?wadi|महंमदवाडी|मोहम्मदवाडी', r'^navi peth|नवी पेठ', r'kalyani ?nagar',
    r'savitribai|pune university|sppu', r'phule wada|फुले वाडा', r'^ramwadi|रामवाडी', r'ksb chowk', r'triveni', r'budhwar chowk',
    r'collector', r'sessions court|district court|shivajinagar court', r'pune junction|pune railway', r'durga ?(devi )?(tekdi|hill)',
    r'kach[a]?ra depot|garbage depot', r'bhusari', r'maharaj ?(vasti|wasti)', r'mental corner', r'maul[iy] ?nagar',
    r'municipal corporation|pmc (bhavan|bhawan|building|head)|महापालिका', r'kadethan|कडेठाण', r'dorle?wadi|dorlevadi', r'^jambhul',
    r'jakmatha', r'santosh ?nagar', r'indrayani ?nagar', r'city vista', r'chinchwad ?gaon', r'walhekarwadi', r'tilak (bridge|pul)|टिळक पूल',
    r'congress bha', r'ghorpade', r'[vw]adgaon b', r'bhaji mandai', r'trinity', r'deulgaon', r'sardawadi', r'pal[a]?sdev',
    r'irrigation', r'grade separator', r'mundhwa.*(bridge|flyover|rob)', r'kailas|कैलास']
TRACE = [('Ramwadi Chowk', 'yerawada', 'Ramwadi'), ('Bhusari Colony, Kothrud', 'kothrud', 'Kothrud'),
         ('Shivajinagar Court premises', 'shivajinagar', 'Shivajinagar'), ('PMC headquarters', 'shivajinagar', ''),
         ('Tilak Bridge near Congress Bhawan, Shivajinagar', 'shivajinagar', ''), ('Junnar Tehsil Office', 'junnar', ''),
         ('Borhade Mala', 'shirur', 'Shirur'), ('lodge in Mohammadwadi', 'nibm', 'Mohammadwadi'),
         ('Durgadevi Hill, Nigdi', 'nigdi', ''), ('Swargate grade separator', 'swargate', ''),
         ('near Budhwar Chowk, Budhwar Peth', 'peth', 'Budhwar Peth'), ('Bhaji Mandai Chowk, Wadgaon Budruk', 'peth', 'Wadgaon Budruk'),
         ('Mahatma Phule Wada in Ganj Peth', 'peth', ''), ('Harneshwar Multispeciality Hospital, Talegaon Dabhade', 'talegaon', ''),
         ('near Mundhwa railway flyover, Kharadi', 'kharadi', ''), ('HP petrol pump, Sardawadi', 'shirur', 'Sardawadi'),
         ('Torna Fort', 'velhe', ''), ('Khushbu Hotel near Sai Chowk, Pimpri', 'pimpri', '')]
BOX = (17.85, 19.40, 73.30, 75.25)


def tier(p):
    return p[3] if p else 'a'


def main():
    R = PL.rows()
    kinds = Counter((r[7], r[3]) for r in R)
    print('PLACE LIST: %d rows; %s' % (len(R), ', '.join('%s:%s %d' % (s, k, n) for (s, k), n in sorted(kinds.items()))))
    print('file %s: %s' % (PL.GAZ.name, '%.1f MB' % (PL.GAZ.stat().st_size / 1e6) if PL.GAZ.exists() else 'MISSING (old list in use)'))

    print('\nPROBES (name, marathi, kind, lat, lon, size km, id)')
    for pat in PROBES:
        rx = re.compile(pat, re.I)
        hits = [r for r in R if any(rx.search(x or '') for x in [r[1], r[2]] + list(r[8] or []))]
        print('  /%s/ %d' % (pat, len(hits)))
        for r in hits[:8]:
            print('    %s | %s | %s | %.5f,%.5f | %.2f | %s' % (r[1], r[2], r[3], r[4], r[5], r[6] or 0, r[0]))

    print('\nTRACES (part -> nearest candidates: name [kind id tier conf] km from area centre)')
    for ph, ar, lo in TRACE:
        got = PL.resolve(ph, ar, lo)
        print('  %s | %s | lo=%s => %s' % (ph, ar, lo, '%s (%s, %s, %s)' % (got['name'], got['tier'], got['conf'], got['id']) if got else 'area only'))
        for line in PL.trace(ph, ar, lo):
            print('      ' + line[:300])

    # Reports: placed before (stored) and now.
    items = json.loads((DATA / 'incidents.json').read_text('utf-8'))
    before, after, moved, still = Counter(), Counter(), [], []
    for r in items:
        if r.get('nx') or not r.get('a'):
            continue
        b = r.get('p')
        x = copy.deepcopy(r)
        E.apply_llm(x)
        if x.get('nx') or not x.get('a'):
            continue
        before[tier(b)] += 1
        after[tier(x.get('p'))] += 1
        L = E.best_reading(x) or {}
        if tier(x.get('p')) != tier(b) or (b and x.get('p') and b[0] != x['p'][0]):
            moved.append((x['d'], L.get('pl', ''), E.AREA[x['a']]['name'], b, x.get('p')))
        if tier(x.get('p')) != 'x' and L.get('pl') and PL.named(L['pl'], x['a']):
            still.append((x['d'], L.get('pl', ''), L.get('lo', ''), E.AREA[x['a']]['name'], tier(x.get('p'))))
    print('\nREPORTS with an area: before %s  after %s' % (dict(before), dict(after)))
    moved.sort(reverse=True)
    print('\nNEWLY PLACED / CHANGED (newest 70): reading place | area | before -> after (conf, id, km from area centre)')
    for d, pl, an, b, p in moved[:70]:
        A = E.AREA[next(a['id'] for a in E.AREAS if a['name'] == an)]
        print('  %s | %s | %s | %s -> %s' % (d[:10], pl[:60], an, '%s(%s)' % (b[0], b[3]) if b else 'area',
              '%s(%s, %s, %s, %.1f km)' % (p[0], p[3], p[6] if len(p) > 6 else '?', p[4] if len(p) > 4 else '?',
                                            PL.km(p[1], p[2], A['lat'], A['lon'])) if p else 'area'))
    still.sort(reverse=True)
    print('\nSTILL NOT ON A SPOT though the reading names a place: %d (newest 80)' % len(still))
    for d, pl, lo, an, t in still[:80]:
        print('  %s | %s | lo=%s | %s | %s' % (d[:10], pl[:70], lo[:25], an, t))

    # Situations: the stored readings applied again and grouped as situations.py does.
    try:
        import situations as SI
        import ml
        rows = json.loads((DATA / 'sitreports.json').read_text('utf-8'))
        judged = []
        for r in rows:
            s = E.situation(r['t'], r['u'], r['d'], kind=r.get('tk'))
            if s:
                judged.append({k: v for k, v in r.items() if k not in ('k', 'a', 'p', 'w', 'st')} | s)
        for r in judged:
            SI.apply_reading(r)
        shown = [r for r in judged if not r.get('nx')]
        groups = E.group_situations(shown, ml.embed(shown) if shown else None)
        old = json.loads((DATA / 'situations.json').read_text('utf-8'))
        print('\nSITUATIONS with an area: before %s  after %s' % (
            dict(Counter(tier(g.get('p')) for g in old if g.get('a'))), dict(Counter(tier(g.get('p')) for g in groups if g.get('a')))))
        for g in sorted(groups, key=lambda g: g['last'], reverse=True)[:60]:
            vn = next((r.get('S', {}).get('vn') for r in g['reports'] if r.get('S', {}).get('vn')), '')
            print('  %s %s | %s | %s | %s' % (g['last'][:10], g['k'], vn[:50], E.AREA[g['a']]['name'] if g.get('a') else '-',
                  '%s (%s, %s)' % (g['p'][0], g['p'][3], g['p'][4] if len(g['p']) > 4 else '?') if g.get('p') else 'area only'))
    except Exception as ex:
        print('situations check failed: %r' % ex)

    print('\nPLACE TESTS (golden.json "place")')
    n = ok = 0
    for t in GOLD['tests']:
        if 'place' not in t:
            continue
        phrase, area, lat, lon, max_m, want = t['place']
        got = PL.resolve(phrase, area)
        good = got is None if want == 'a' else bool(got) and got['tier'] == want and PL.km(got['lat'], got['lon'], lat, lon) * 1000 <= max_m
        n += 1
        ok += good
        print('  %s %s -> %s' % ('PASS' if good else 'FAIL', t['name'], '%s (%s, %s, conf %s), %d m off' % (
            got['name'], got['tier'], got['id'], got['conf'], PL.km(got['lat'], got['lon'], lat, lon) * 1000) if got else 'area only'))
    print('place tests: %d/%d pass' % (ok, n))


if __name__ == '__main__':
    main()
