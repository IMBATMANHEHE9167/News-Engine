"""Where exactly: the place resolver.

Turns a place as a report names it ("Vaikunth Smashanbhumi, Navi Peth", "near Ramwadi Chowk, Yerawada", "वैकुंठ
स्मशानभूमीच्या") into a point with an honest precision, from the place list gazetteer.py builds (OpenStreetMap +
Overture, English and Marathi names, data/places.json.gz) and a short hand-kept list of the names newspapers use for
well-known places (placealias.json).

How a name is matched: the words of a place are split into its CLASS words (chowk, bridge, crematorium, स्मशानभूमी,
lodge, hospital, court ...) and its own words ("Vaikunth"). Class words are compared by meaning, in English or Marathi
("Smashanbhumi" = "Crematorium" = "स्मशानभूमी"); own words by sound, the same for both scripts ("वैकुंठ" and
"Vaikunth" -> "vknt"). A name with a class word matches only a place of that class (a "court" is a court, never a
building that shares a word). A shortened name matches its full form when every own word is in it ("Shivajinagar
Court" -> "Shivajinagar District Sessions Court"). A place is accepted only inside the report's area (or near the
neighbourhood the report names with it), and only when its name points to one place there: two different places of
the same name and nothing to tell them apart means no spot, never a guess.

Precision tiers (the map draws only 'x' as an exact dot):
  x  a named spot: a crematorium, chowk, bridge, lodge, hospital, temple, society, hill ...
  n  a neighbourhood, village, or a site spread over more than a kilometre (an industrial estate, a campus): known to
     within about a kilometre
  (none) the area only: resolve() returns None and the caller keeps the area (its centre is not a place)
A result is a dict: id (stable: 'osm:n123', 'ovt:<id>'), name, lat, lon, tier, conf (0-1), src ('osm', 'overture',
'alias'), q (the words that matched). Engine records keep it as p = [name, lat, lon, tier, id, src, conf].

Reusable outside the engine (the knowledge graph): it needs only rules.json (the areas) and the place list."""
import gzip
import json
import math
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
GAZ = HERE.parent / 'data' / 'places.json.gz'
OLD_GAZ = HERE.parent / 'data' / 'places.json'           # the first place list (2026-11-17), used until the new one exists
ALIAS_FILE = HERE / 'placealias.json'
RULES = HERE / 'rules.json'

DEV = re.compile('[ऀ-ॿ]')
TOK = re.compile(r'[A-Za-z]+|[ऀ-ॿ]+')
RADIUS_KM = {'city': 5.0, 'pcmc': 6.0, 'rural': 30.0}    # rural areas are whole talukas
NEAR_KM = 2.5            # a spot must lie this close to the neighbourhood the report names with it
BIG_KM = 0.8             # a mapped shape larger than this is a neighbourhood-sized place, not a spot
MIN_CONF = 0.7
TIER_RANK = {'x': 2, 'n': 1}

# Class words: what kind of place a name is, in English, transliterated Marathi and Marathi.
_CLASS_WORDS = {
    'junction': 'chowk chauk chouk chowck square circle phata fata naka corner junction signal crossing '
                'चौक फाटा नाका सर्कल कॉर्नर',
    'bridge': 'bridge flyover overbridge underpass subway separator पूल पुल उड्डाणपूल उड्डाणपुल',
    'hill': 'hill hills tekdi tekadi tekri hillock टेकडी डोंगर',
    'crem': 'crematorium crematoria smashanbhumi shmashanbhumi smashanbhoomi shmashanbhoomi smashan shmashan shamshan '
            'smashaan shamshanbhumi shamshanbhoomi cemetery cemeteries graveyard kabrastan qabrastan burial '
            'स्मशानभूमी स्मशान कब्रस्तान दफनभूमी',
    'worship': 'temple mandir devasthan masjid mosque church dargah gurudwara gurdwara मंदिर देवस्थान मशीद दर्गा चर्च',
    'health': 'hospital hospitals rugnalaya clinic nursing dispensary रुग्णालय हॉस्पिटल दवाखाना',
    'edu': 'college school university vidyalaya mahavidyalaya vidyapeeth vidyapith institute campus academy prashala '
           'महाविद्यालय विद्यालय शाळा कॉलेज विद्यापीठ प्रशाला',
    'station': 'station stand terminus metro railway bus stop स्थानक स्टेशन स्टँड बसस्थानक',
    'depot': 'depot आगार डेपो',
    'lodging': 'lodge lodging motel resort hostel guesthouse लॉज',
    'hotel': 'hotel हॉटेल',
    'food': 'restaurant bar dhaba cafe bakery canteen mess eatery रेस्टॉरंट ढाबा',
    'fuel': 'petrol pump cng पेट्रोल पंप',
    'park': 'garden park baug bagh udyan ground maidan stadium उद्यान बाग मैदान स्टेडियम',
    'water': 'lake talav talao dam dharan तलाव धरण',
    'fort': 'fort killa qila किल्ला',
    'market': 'market mandai bazaar bazar mall मंडई बाजार मॉल',
    'court': 'court courts न्यायालय कोर्ट',
    'office': 'office offices collectorate कार्यालय',
    'tehsil': 'tehsil tahsil tehsildar tahsildar तहसील तहसीलदार',
    'post': 'post पोस्ट',
    'civic': 'bhavan bhawan headquarters hq municipal corporation भवन',
    'industry': 'company pharma factory plant warehouse godown कंपनी कारखाना',
    'society': 'society apartment apartments residency heights tower towers complex enclave chs सोसायटी अपार्टमेंट',
    'building': 'building bungalow इमारत बंगला',
    'road': 'road rd marg path lane galli highway street expressway bypass रस्ता रोड मार्ग महामार्ग',
    'waste': 'garbage kachra kachara waste dumping कचरा',
    'police': 'police chowki पोलीस पोलिस चौकी',
}
CLASS = {w: c for c, ws in _CLASS_WORDS.items() for w in ws.split()}
# Which kinds of place (gazetteer.py) a class word names, when the place's own name does not carry a class word.
KINDS_OF = {
    'junction': {'junction'}, 'bridge': {'bridge'}, 'hill': {'hill'}, 'crem': {'crem'}, 'worship': {'worship'},
    'health': {'health'}, 'edu': {'edu'}, 'station': {'station'}, 'depot': {'station', 'landmark'},
    'lodging': {'lodging'}, 'hotel': {'lodging', 'food'}, 'food': {'food'}, 'fuel': {'fuel'}, 'park': {'park'},
    'water': {'water'}, 'fort': {'landmark', 'hill'}, 'market': {'market'}, 'civic': {'civic'}, 'court': {'civic'},
    'office': {'civic'}, 'tehsil': {'civic'}, 'post': {'civic'},
    'industry': {'industry'}, 'society': {'society'}, 'building': {'building', 'society', 'civic'},
    'road': set(), 'waste': {'landmark'}, 'police': {'police'},
}
SAME_CLASS = [{'hotel', 'lodging', 'food'}, {'station', 'depot'}, {'fort', 'hill'}, {'office', 'civic'}]
# Words that say nothing about which place: dropped before matching.
FILL = set('a an the of and in at on near nearby behind opposite opp outside inside beside next to from front side area '
           'areas locality vicinity premises compound region zone ward public private government govt main local his her '
           'their its own residence house home flat room some certain gate entrance limits jurisdiction no number '
           'परिसर परिसरात परिसरातील भागात भाग हद्दीत येथे येथील जवळ जवळील समोर समोरील मागे मागील शेजारी लगत लगतच्या '
           'शहरातील शहर'.split())
# A part that is only these names the city or the district, not a place in it.
WIDE = set('pune city district maharashtra india pcmc pimpri chinchwad taluka tehsil rural metropolitan region '
           'पुणे शहर जिल्हा तालुका'.split())
_MR_SUFFIX = sorted(['मध्ये', 'मधील', 'मधल्या', 'तील', 'च्या', 'चा', 'ची', 'चे', 'ला', 'त', 'जवळ', 'जवळील', 'येथे', 'येथील',
                     'वर', 'वरील', 'कडे', 'साठी', 'ने', 'ना', 'पर्यंत', 'हून', 'मधून', 'वरून', 'तून', 'ावर', 'ात', 'ाजवळ'],
                    key=len, reverse=True)
# A stop, a building or a shop is a weaker witness than a mapped chowk, temple or hospital of the same name.
KIND_RANK = {'crem': 0, 'junction': 0, 'bridge': 0, 'hill': 0, 'station': 0, 'landmark': 0, 'worship': 0, 'health': 0,
             'edu': 0, 'civic': 0, 'lodging': 0, 'food': 1, 'fuel': 0, 'park': 0, 'water': 0, 'market': 0, 'industry': 1,
             'society': 1, 'bank': 1, 'shop': 1, 'police': 1, 'building': 2, 'stop': 2, 'locality': 3}
WEAK = {'stop', 'building', 'shop', 'bank', 'food'}
# Kinds the headline scan (reports with no AI reading yet) may use: mapped public places, never businesses.
SCAN_KINDS = {'locality', 'hill', 'junction', 'bridge', 'station', 'crem', 'worship', 'landmark', 'civic', 'park', 'water',
              'health', 'edu', 'market'}
SPLIT = re.compile(r'\s*(?:[,;:()/|]|\s-\s|\b(?:near(?:by)?|behind|opposite|opp|outside|inside|beside|next to|'
                   r'in front of|along|off|in|at|on|from|to|between|under|within|towards|via)\b)\s*', re.I)

# ------------------------------------------------------------------ sound of a name (both scripts)
_DEV_CONS = {}
for _chars, _cls in [('कख', 'k'), ('गघ', 'g'), ('चछ', 'c'), ('जझ', 'j'), ('टठतथ', 't'), ('डढदध', 'd'), ('ङञणनमं', 'n'),
                     ('पफ', 'p'), ('बभ', 'b'), ('य', 'y'), ('रऱ', 'r'), ('लळ', 'l'), ('व', 'v'), ('शषस', 's')]:
    for _ch in _chars:
        _DEV_CONS[_ch] = _cls


def sound(s):
    """Consonant skeleton of a name, the same for its Marathi and English spellings ("वैकुंठ", "Vaikunth" -> "vknt").
    The same rules as engine.skeleton (kept separate so this file stands alone)."""
    out = []
    for w in str(s).split():
        if DEV.search(w):
            w = w.replace('क्ष', 'कस')
            out.append(''.join(_DEV_CONS.get(ch, '') for ch in w))
        else:
            w = re.sub(r'[^a-z]', '', w.lower())
            for a, b in (('ksh', 'ks'), ('chh', 'c'), ('sh', 's'), ('ch', 'c'), ('kh', 'k'), ('gh', 'g'), ('th', 't'),
                         ('dh', 'd'), ('ph', 'p'), ('bh', 'b'), ('jh', 'j'), ('x', 'ks'), ('q', 'k'), ('z', 'j'), ('f', 'p'),
                         ('w', 'v'), ('m', 'n')):
                w = w.replace(a, b)
            w = re.sub(r'(?<=[aeiou])y(?![aeiou])', '', w)
            out.append(re.sub(r'[aeiouh]', '', w))
    return re.sub(r'(.)\1+', r'\1', ''.join(out))


def km(lat1, lon1, lat2, lon2):
    return ((lat1 - lat2) ** 2 + ((lon1 - lon2) * math.cos(math.radians((lat1 + lat2) / 2))) ** 2) ** 0.5 * 111.2


def _base(w):
    """A Marathi word without its case ending ("स्मशानभूमीच्या" -> "स्मशानभूमी"); English words as they are."""
    if not DEV.search(w):
        return w
    for s in _MR_SUFFIX:
        if w.endswith(s) and len(w) - len(s) >= 2:
            return w[:-len(s)]
    return w


def parse(text, strip_last=False):
    """The words of a name: (classes, own words, all words). English lower-case; Marathi as written (the last word
    without its case ending when strip_last)."""
    words = [w.lower() for w in TOK.findall(str(text))]
    cls, core, full = set(), [], []
    for i, w in enumerate(words):
        b = _base(w) if (strip_last and i == len(words) - 1) else w
        if w in FILL or b in FILL:
            continue
        c = CLASS.get(w) or CLASS.get(b) or CLASS.get(_base(w))
        full.append(b)
        if c:
            cls.add(c)
        else:
            core.append(b)
    if 'crem' in cls:                       # "Smashan Bhumi" written as two words: the second belongs to the class
        core = [w for w in core if w not in ('bhumi', 'bhoomi', 'भूमी')]
    return cls, core, full


def keys_of(text, strip_last=False):
    """Look-up keys of a name: exact English ('e:'), exact Marathi ('m:'), sound of its own words ('c:')."""
    cls, core, full = parse(text, strip_last)
    out = []
    eng = [w for w in full if not DEV.search(w)]
    dev = [w for w in full if DEV.search(w)]
    if eng and not dev:
        out.append('e:' + ' '.join(eng))
    if dev and not eng:
        out.append('m:' + ' '.join(dev))
    s = sound(' '.join(core)) if core else ''
    if len(s) >= 3:
        out.append('c:' + s)
    return cls, core, out


def name_keys(name):
    return set(keys_of(name)[2])


def word_sounds(core):
    """The sounds of a name's own words (3+ consonants: "Bhusari" -> "bsr"; shorter words tell nothing apart)."""
    return tuple(s for s in (sound(w) for w in core) if len(s) >= 3)


# ------------------------------------------------------------------ the place list and the areas
_ROWS = _IDX = _WORDS = _AREAS = _OWN = None


def areas():
    global _AREAS
    if _AREAS is None:
        r = json.loads(RULES.read_text('utf-8'))
        _AREAS = {a[0]: dict(id=a[0], name=a[1], lat=a[2], lon=a[3], r=a[4], alias=a[5]) for a in r['areas']}
    return _AREAS


def own_keys():
    """Exact keys of the areas' own names ("Kondhwa", "Navi Peth", "Pune railway station", "नवी पेठ")."""
    global _OWN
    if _OWN is None:
        _OWN = {k for a in areas().values() for x in a['alias'] + [a['name']] for k in keys_of(x)[2] if k[0] in 'em'}
    return _OWN


def load(path=None):
    """Read the place list: rows (id, name, marathi, kind, lat, lon, size_km, src, other names) and the key indexes."""
    global _ROWS, _IDX, _WORDS
    rows = []
    p = Path(path) if path else GAZ
    try:
        if p.exists():
            data = json.loads(gzip.decompress(p.read_bytes()).decode('utf-8'))
            for r in data['rows']:
                rid, name, mr, kind, lat, lon, size, alts = r
                rows.append((rid, name, mr, kind, lat, lon, size, 'overture' if rid.startswith('ovt:') else 'osm', alts))
        elif OLD_GAZ.exists():
            for n, (name, mr, kind, lat, lon) in enumerate(json.loads(OLD_GAZ.read_text('utf-8'))):
                rows.append(('old:%d' % n, name, mr, kind, lat, lon, 0.0, 'osm', []))
    except (OSError, ValueError, KeyError):
        rows = []
    idx, words = {}, {}

    def add(key, ri, cls):
        idx.setdefault(key, []).append((ri, cls))
    for ri, r in enumerate(rows):
        for nm in [r[1], r[2]] + list(r[8] or []):
            if not nm:
                continue
            cls, core, ks = keys_of(nm)
            if 'road' in cls and r[3] != 'bridge':
                continue                     # a road ("Walhekarwadi-Chapekar Chowk Road") is not a spot; its bridges are
            fc = frozenset(cls)
            for k in ks:
                add(k, ri, fc)
            ws = word_sounds(core)
            if len(core) >= 2 and ws:
                for w in set(ws):
                    words.setdefault(w, []).append((ri, fc, frozenset(ws), len(core)))
    # Names newspapers use for well-known places, pointing at a row of the list (or at a point, with its source).
    try:
        al = json.loads(ALIAS_FILE.read_text('utf-8')).get('aliases', [])
    except (OSError, ValueError):
        al = []
    for a in al:
        target = None
        if a.get('to'):
            hits = [ri for k in keys_of(a['to'])[2] if k[0] in 'em' for ri, _ in idx.get(k, ())]
            if a.get('near'):
                hits = [ri for ri in hits if km(rows[ri][4], rows[ri][5], *a['near']) <= a.get('within', 1.5)]
            if hits:
                target = min(hits, key=lambda ri: (rows[ri][7] != 'osm', km(rows[ri][4], rows[ri][5], *(a.get('near') or rows[ri][4:6]))))
        if target is not None and a.get('kind'):          # the list maps it as something else (a chowk as a locality)
            t = rows[target]
            rows.append((t[0], t[1], t[2], a['kind'], t[4], t[5], 0.0, t[7], []))
            target = len(rows) - 1
        if target is None and a.get('at'):
            rows.append(('alias:' + a['id'], a['names'][0], '', a.get('kind', 'landmark'), a['at'][0], a['at'][1],
                         a.get('size', 0.0), 'alias', []))
            target = len(rows) - 1
        if target is None:
            continue
        for nm in a['names']:
            cls, core, ks = keys_of(nm)
            for k in ks:
                if k[0] in 'em':                                     # aliases match only as written
                    add(k, target, frozenset(cls) | {'alias'})
    _ROWS, _IDX, _WORDS = rows, idx, words
    return rows


def rows():
    if _ROWS is None:
        load()
    return _ROWS


def index():
    if _IDX is None:
        load()
    return _IDX


_COUNT = {}


def _count(key):
    """How many different places of the list answer to a key (aliases left out)."""
    if key not in _COUNT:
        _COUNT[key] = len({ri for ri, nc in index().get(key, ()) if 'alias' not in nc})
    return _COUNT[key]


def words_index():
    if _WORDS is None:
        load()
    return _WORDS


# ------------------------------------------------------------------ matching one part of a place
def tier_of(row, part_cls=()):
    if row[3] == 'locality' or (row[6] or 0) > BIG_KM:
        return 'n'
    if row[3] in ('station', 'stop') and not part_cls:
        return 'n'          # "Ramwadi" alone is the neighbourhood, even where a metro station carries its name
    return 'x'


def _class_fit(cls, nc, kind):
    """How well a place of this kind, whose name carries the classes nc, answers a phrase with the classes cls:
    a confidence, or None when it does not."""
    if not cls:
        return 0.85 if not nc else None
    if nc == cls:
        return 0.88
    if nc & cls:
        return min(0.9, 0.82 + 0.06 * (len(nc & cls) - 1))     # "railway flyover": the name with both words wins
    if any(cls & g and nc & g for g in SAME_CLASS):
        return 0.82
    if not nc and any(kind in KINDS_OF.get(c, ()) for c in cls):
        return 0.82
    return None


def _other_kind(nc, cls, kind):
    """Whether a place's name carries a class word the phrase does not ("Post" in "Junnar Post Office" for "Junnar
    Tehsil Office"): then it is another kind of place. A road's name and a railway "Junction" do not count."""
    extra = {c for c in nc - cls if c != 'road' and not any(c in g and cls & g for g in SAME_CLASS)}
    if 'station' in cls and kind == 'station':
        extra.discard('junction')
    return bool(extra)


GENERIC = {'office', 'civic', 'building', 'road'}
CIVIC_TYPES = {'tehsil', 'court', 'post', 'office', 'civic', 'police'}


def _lacks(cls, nc, kind):
    """Whether a place's name (which carries class words) lacks a specific class the phrase states: "MSEB Office,
    Junnar" is no tehsil office. A missing class is excused where the place's kind says it ("Daund Junction" is a
    railway station), but never for offices and courts, whose kind is too broad to tell."""
    return any(c not in nc and c not in GENERIC and not (kind in KINDS_OF.get(c, ()) and c not in CIVIC_TYPES) for c in cls)


def _spread(ris):
    """In how many separate places (more than 1.5 km apart) these rows lie: one flyover mapped in three pieces is one."""
    R, centres = rows(), []
    for ri in ris:
        if not any(km(R[ri][4], R[ri][5], la, lo) <= 1.5 for la, lo in centres):
            centres.append((R[ri][4], R[ri][5]))
    return len(centres)


_PART = {}


def match_part(part, police=False, strip_last=False, strict=False):
    """Every place of the list one part of a place phrase can mean: [(row index, conf, tier)], not yet limited to an
    area. strict (headline and article scanning, no AI reading): public places only, English by exact name only."""
    ck = (part.lower(), police, strip_last, strict)
    if ck in _PART:
        return _PART[ck]
    cls, core, keys = keys_of(part, strip_last)
    if not keys or not core or (all(w in WIDE for w in core) and not cls) or cls == {'road'}:
        _PART[ck] = []
        return []
    # An area's own name ("Navi Peth", "Koregaon Park", "Pune railway station"): its neighbourhood, or a public place
    # of the class the name states, or a place the alias list names; never a business that happens to share the name.
    own = any(k in own_keys() for k in keys if k[0] in 'em')
    # Only area names and no class word ("Baner-Balewadi"): the area or its neighbourhood, never a business or a road
    # bridge named after it.
    areaish = not cls and (own or all(('e:' + w) in own_keys() or ('m:' + w) in own_keys() for w in core))
    dev = bool(DEV.search(part))
    R, I, out = rows(), index(), {}

    def consider(ri, conf, nc, alias=False, common=False):
        row = R[ri]
        kind = row[3]
        if kind == 'police' and not (police or 'police' in cls):
            return
        if (own or areaish) and not alias and kind != 'locality' and not (row[7] == 'osm' and nc & cls and kind in KINDS_OF.get(next(iter(nc & cls)), ())):
            return
        if strict and (kind not in SCAN_KINDS or row[7] != 'osm') and not alias:
            return
        if row[7] == 'overture':
            conf -= 0.05
        if ri not in out or out[ri][0] < conf:
            out[ri] = (conf, tier_of(row, cls), common and not alias)

    for k in keys:
        hits = []                                  # (row, conf, its name's classes, by alias) for this key
        for ri, ncls in I.get(k, ()):
            alias = 'alias' in ncls
            nc = ncls - {'alias'}
            kind = R[ri][3]
            if k[0] in 'em':
                if alias:
                    hits.append((ri, 0.95, nc, True))
                    continue
                fit = _class_fit(cls, nc, kind) if cls else 0.95
                if cls and fit is None and nc != cls:
                    fit = 0.8 if not (nc - cls) else None       # the exact name, its class word worded differently
                if fit is not None and not (cls and (_other_kind(nc, cls, kind) or (nc and _lacks(cls, nc, kind)))):
                    hits.append((ri, min(0.95, fit + 0.07), nc, False))
            else:
                if len(k) < 5 or (strict and not (cls or dev)):
                    continue                     # English headline words match by sound only with a class word
                if len(k) == 5 and not (nc & cls or (not nc and R[ri][7] == 'osm' and any(kind in KINDS_OF.get(c, ()) for c in cls))):
                    continue        # 3-consonant names ("Torna", "Mundhwa") only for a place of the class the phrase says
                fit = _class_fit(cls, nc, kind)
                if fit is None and not cls and len(k) >= 7 and kind not in WEAK:
                    fit = 0.75                   # "Dagdusheth" for "Dagdusheth Halwai Ganpati Temple"
                if fit is not None and not (cls and (_other_kind(nc, cls, kind) or (nc and _lacks(cls, nc, kind)))):
                    hits.append((ri, fit, nc, False))
        # The same name for places of this sort in 4+ separate spots across the district: a chain or a generic name.
        many = _spread({h[0] for h in hits if not h[3]}) >= 4
        for ri, conf, nc, alias in hits:
            consider(ri, conf, nc, alias, common=many)
    # A shortened name: every own word of the phrase is in the place's name, and the name carries the phrase's class
    # ("Shivajinagar Court" -> "Shivajinagar District Sessions Court"; "Bhusari Colony" -> "Right Bhusari Colony").
    ws = word_sounds(core)
    if ws and not strict and not areaish and sum(map(len, ws)) >= (3 if cls else 6) and (cls or len(ws) >= 2):
        W = words_index()
        cands = None
        for w in set(ws):
            got = {e[0]: e for e in W.get(w, ())}
            cands = got if cands is None else {ri: e for ri, e in cands.items() if ri in got}
        sub = []
        for ri, (_, nc, nws, ncore) in (cands or {}).items():
            if ri in out or ncore - len(core) > 2 or not set(ws) <= nws:
                continue
            if cls and not (nc & cls or any(cls & g and nc & g for g in SAME_CLASS)):
                continue
            if cls and (_other_kind(nc, cls, R[ri][3]) or _lacks(cls, nc, R[ri][3])):
                continue                 # "Junnar Tehsil Office" is not "Junnar Post Office" nor "MSEB Office, Junnar"
            if R[ri][3] == 'stop' and not cls & {'station', 'junction'}:
                continue
            if not cls and (nc or R[ri][3] in WEAK or R[ri][7] != 'osm'):
                continue
            sub.append((ri, nc))
        many = _spread([ri for ri, _ in sub]) >= 4
        for ri, nc in sub:
            consider(ri, 0.78, nc, common=many)
    # (row, conf, tier, common): a common name ("HP Petrol Pump", found 4+ times in the district) is a chain or a
    # generic name; it is a spot only beside the neighbourhood the report names with it.
    res = [(ri, c, t, cm) for ri, (c, t, cm) in out.items()]
    _PART[ck] = res
    return res


def _choose(cands, lat, lon, radius, prefer_locality=False):
    """The one place the candidates point to near (lat, lon), or None when none is near or two different places of the
    name are and neither is clearly nearer."""
    R = rows()
    near = [(ri, c, t, km(R[ri][4], R[ri][5], lat, lon)) for ri, c, t, *_ in cands]
    near = [x for x in near if x[3] <= radius]
    if not near:
        return None
    rank = (lambda k: 0 if k == 'locality' else 1) if prefer_locality else (lambda k: KIND_RANK.get(k, 2))
    near.sort(key=lambda x: (-x[1], rank(R[x[0]][3]), x[3]))
    top = near[0]
    # A station or stop named after a village is not another place of that name: only places of the same sort compete.
    same_sort = (lambda x: (R[x[0]][3] == 'locality') == (R[top[0]][3] == 'locality')) if prefer_locality else (lambda x: True)
    rivals = [x for x in near[1:] if x[1] >= top[1] - 0.05 and same_sort(x)
              and km(R[x[0]][4], R[x[0]][5], R[top[0]][4], R[top[0]][5]) > 0.8]
    if rivals:
        d = sorted(near[:1] + rivals, key=lambda x: x[3])
        if d[0][3] * 2 + 0.3 > d[1][3]:
            return None                               # same name, different places, nothing to tell them apart
        top = (d[0][0], d[0][1] - 0.1, d[0][2], d[0][3])
    return top if top[1] >= MIN_CONF else None


def _result(ri, conf, tier, q):
    r = rows()[ri]
    return dict(id=r[0], name=r[1], lat=r[4], lon=r[5], tier=tier, conf=round(conf, 2), src=r[7], q=q, kind=r[3])


def parts_of(phrase):
    return [p.strip() for p in SPLIT.split(str(phrase or '')) if p and p.strip() and TOK.search(p)]


def _is_area_name(text, A, strip_last=False):
    """Whether text is the area's own name ("Kondhwa", "कोंढवा" for Kondhwa; "Undri" for "NIBM / Undri"): it says no more
    than the area. Another neighbourhood inside the area ("Navi Peth" in the old-city peths) does."""
    _, core, ks = keys_of(text, strip_last)
    s = sound(' '.join(core))
    for x in A['name'].split('/'):
        _, xc, xs = keys_of(x.strip())
        if set(ks) & set(xs) or (s and s == sound(' '.join(xc))):
            return True
    return False


def resolve(phrase, area, locality='', police=None):
    """The place a phrase names inside an area: a result dict (tier 'x' or 'n') or None (the area only).
    phrase: the AI's place or venue ("near Dange Chowk, Wakad"); locality: its neighbourhood field, used only to tell
    same-named places apart and as the fallback neighbourhood."""
    A = areas().get(area)
    if not A or not (phrase or locality):
        return None
    if police is None:
        police = bool(re.search(r'police|पोलीस|पोलिस', str(phrase), re.I))
    radius = RADIUS_KM.get(A['r'], 6.0)
    ps = parts_of(phrase)
    los = [p for p in parts_of(locality) if p.lower() not in {x.lower() for x in ps}]
    cands = [(p, match_part(p, police)) for p in ps]
    # The neighbourhood the report names: the first part (or the locality field) that is one, inside the area.
    anchor = None
    for p, cs in cands + [(p, match_part(p)) for p in los]:
        best = _choose([c for c in cs if c[2] == 'n'], A['lat'], A['lon'], radius, prefer_locality=True)
        if best:
            if not _is_area_name(p, A):           # the area's own name ("Kondhwa" in Kondhwa) is no neighbourhood
                anchor = (p, best)
            break
    R = rows()
    if anchor:
        alat, alon, arad = R[anchor[1][0]][4], R[anchor[1][0]][5], NEAR_KM
    else:
        alat, alon, arad = A['lat'], A['lon'], radius
    for p, cs in cands:
        if not anchor:
            cs = [c for c in cs if not c[3]]          # a chain's name with no neighbourhood beside it: no spot
        best = _choose(cs, alat, alon, arad)          # all of a part's places: a spot only when it is the one meant
        if best and best[2] == 'x' and km(R[best[0]][4], R[best[0]][5], A['lat'], A['lon']) <= radius + 1.0:
            return _result(best[0], best[1], 'x', p)
    if anchor:
        return _result(anchor[1][0], anchor[1][1], 'n', anchor[0])
    return None


def scan(text, area, limit=400, tied=None):
    """The most specific place named anywhere in a text (a headline, an article) inside an area, or None. Used only where
    there is no AI reading: mapped public places, exact names (or a Marathi name by sound). tied(text, start, end):
    whether the wording ties a place in an article to the incident."""
    A = areas().get(area)
    if not A or not text:
        return None
    radius = RADIUS_KM.get(A['r'], 6.0)
    toks = [(m.start(), m.group(0)) for m in TOK.finditer(str(text)[:limit])]
    best, best_key = None, None
    R = rows()
    for i in range(len(toks)):
        for n in (4, 3, 2, 1):
            if i + n > len(toks):
                continue
            seq = toks[i:i + n]
            pos, end = seq[0][0], seq[-1][0] + len(seq[-1][1])
            frag = text[pos:end]
            words = [w for _, w in seq]
            mr = bool(DEV.search(words[-1]))
            if n == 1 and not DEV.search(words[0]) and (len(words[0]) < 5 or words[0].lower() in FILL | WIDE):
                continue
            if any(w.lower() in FILL for w in (words[0], words[-1])):
                continue
            cs = match_part(frag, strip_last=mr, strict=True)
            if n == 1 and not mr:
                cs = [c for c in cs if R[c[0]][3] in ('locality', 'hill', 'junction', 'bridge', 'station')]
            cs = [c for c in cs if not c[3]]
            if not cs:
                continue
            got = _choose(cs, A['lat'], A['lon'], radius)
            if not got:
                continue
            if tied and not tied(text, pos, end):
                continue
            ri, conf, tier, _ = got
            if tier == 'n' and _is_area_name(frag, A, mr):
                continue
            rank = (-TIER_RANK[tier], KIND_RANK.get(R[ri][3], 2), -n, pos)
            if best_key is None or rank < best_key:
                best, best_key = _result(ri, conf, tier, frag), rank
    return best


# ------------------------------------------------------------------ engine records
def as_p(r):
    """A result as an engine record's p: [name, lat, lon, tier, id, src, conf, kind] (the page reads the first four)."""
    return [r['name'], r['lat'], r['lon'], r['tier'], r['id'], r['src'], r['conf'], r.get('kind', '')] if r else None


def area_of(lat, lon):
    """The area a point lies in: the one whose centre is nearest, among those whose reach covers it."""
    best = None
    for a in areas().values():
        d = km(lat, lon, a['lat'], a['lon'])
        if d <= RADIUS_KM.get(a['r'], 6.0) and (best is None or d < best[0]):
            best = (d, a['id'])
    return best[1] if best else None


def scan_anywhere(text, limit=400):
    """For a headline the area words miss: a named public spot in it so exact that it needs no area (one place in the
    district carries the name: "वैकुंठ स्मशानभूमीची दुरावस्था" names Vaikunth crematorium). Returns (area, result) or
    (None, None). Two words at least; no chains or generic names."""
    R = rows()
    toks = [(m.start(), m.group(0)) for m in TOK.finditer(str(text)[:limit])]
    best, key = None, None
    for i in range(len(toks)):
        for n in (4, 3, 2):
            if i + n > len(toks):
                continue
            seq = toks[i:i + n]
            pos, end = seq[0][0], seq[-1][0] + len(seq[-1][1])
            frag = text[pos:end]
            words = [w for _, w in seq]
            if any(w.lower() in FILL for w in (words[0], words[-1])):
                continue
            cs = [c for c in match_part(frag, strip_last=bool(DEV.search(words[-1])), strict=True)
                  if c[1] >= 0.9 and c[2] == 'x' and not c[3]]
            if not cs or _spread([c[0] for c in cs]) != 1:
                continue
            c = max(cs, key=lambda c: c[1])
            rank = (-n, -c[1], pos)
            if key is None or rank < key:
                best, key = (c, frag), rank
    if not best:
        return None, None
    (ri, conf, _, _), frag = best
    a = area_of(R[ri][4], R[ri][5])
    return (a, _result(ri, conf, 'x', frag)) if a else (None, None)


def resolve_anywhere(phrase):
    """For a report the words could not give an area: a place named so exactly that it needs none (a newspaper alias or
    a name only one spot in the district carries, e.g. "Pune Municipal Corporation Metro Station"), and the area it lies
    in. Returns (area, result) or (None, None)."""
    R = rows()
    for part in parts_of(phrase):
        cs = [c for c in match_part(part) if c[1] >= 0.9 and c[2] == 'x' and not c[3]]
        if not cs or _spread([c[0] for c in cs]) != 1:
            continue
        best = max(cs, key=lambda c: c[1])
        a = area_of(R[best[0]][4], R[best[0]][5])
        if a:
            return a, _result(best[0], best[1], 'x', part)
    return None, None


def conf_of(p):
    return p[6] if p and len(p) > 6 else 0.8


def better(p, old):
    """Whether p should replace old: a finer tier always; at the same tier a surer (or newer-list) answer."""
    if not p:
        return False
    if not old:
        return True
    a, b = TIER_RANK.get(p[3], 0), TIER_RANK.get(old[3], 0)
    if a != b:
        return a > b
    if len(old) < 5:
        return True                    # made from the first place list: the new list's answer replaces it
    return conf_of(p) >= conf_of(old)


def mentioned(p, text):
    """Whether a place found by the word rules is the place a reading names too (the same name in any part of it)."""
    if not p or not text:
        return False
    mine = set(keys_of(p[0])[2])
    return any(set(keys_of(x)[2]) & mine for x in parts_of(text))


def in_area(p, area, slack=1.0):
    A = areas().get(area)
    return bool(p and A and km(p[1], p[2], A['lat'], A['lon']) <= RADIUS_KM.get(A['r'], 6.0) * slack)


def choose_p(ps):
    """The place of a case or a situation from its reports' places: the finest tier, then the place most reports
    name (the same place = the same id or within 300 m), then the surest."""
    groups = []
    for p in [p for p in ps if p]:
        for g in groups:
            q = g[0]
            if (len(p) > 4 and len(q) > 4 and p[4] == q[4]) or km(p[1], p[2], q[1], q[2]) <= 0.3:
                g[1] += 1
                if (TIER_RANK.get(p[3], 0), conf_of(p)) > (TIER_RANK.get(q[3], 0), conf_of(q)):
                    g[0] = p
                break
        else:
            groups.append([p, 1])
    if not groups:
        return None
    return max(groups, key=lambda g: (TIER_RANK.get(g[0][3], 0), g[1], conf_of(g[0])))[0]


def same_spot(p, ps):
    """Whether p is a named spot (tier 'x') that one of ps names too: the same place id, or within 150 m."""
    if not p or p[3] != 'x':
        return False
    return any(q and q[3] == 'x' and ((len(p) > 4 and len(q) > 4 and p[4] == q[4]) or km(p[1], p[2], q[1], q[2]) <= 0.15)
               for q in ps)


def named(phrase, area=None):
    """Whether a place phrase names something more specific than an area: used to measure what is still unplaced."""
    for p in parts_of(phrase):
        cls, core, keys = keys_of(p)
        if not core or all(w in WIDE for w in core) or cls == {'road'}:
            continue
        if not cls and any(k in own_keys() for k in keys if k[0] in 'em'):
            continue
        return True
    return False


def trace(phrase, area, locality=''):
    """Why a phrase lands where it does (for checking by hand): each part's candidates near the area."""
    A = areas().get(area)
    R, out = rows(), []
    for p in parts_of(phrase) + parts_of(locality):
        cs = match_part(p, bool(re.search(r'police', phrase, re.I)))
        near = sorted(((km(R[ri][4], R[ri][5], A['lat'], A['lon']), ri, c, t, cm) for ri, c, t, cm in cs), key=lambda x: x[0])
        out.append('%s -> %s' % (p, '; '.join('%s [%s %s %s %.2f%s] %.1fkm' % (R[ri][1], R[ri][3], R[ri][0], t, c, ' common' if cm else '', d)
                                              for d, ri, c, t, cm in near[:5]) or '-'))
    return out
