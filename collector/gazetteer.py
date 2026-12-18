"""Build data/places.json.gz: the place list of Pune district, so an incident or a situation can be put on the spot a
report names (a crematorium, a chowk, a lodge, a petrol pump, a hill, a bridge, a society, a village) instead of the
centre of its area. places.py looks places up in it.

Two free, open sources, read on GitHub Actions only (gazetteer.yml); nothing is queried while the engine runs:
- OpenStreetMap: Geofabrik's file for western India, cut to Pune district and to named features by osmium, exported as
  one GeoJSON feature per line (with its OpenStreetMap id).
- Overture Maps places (optional second file, GeoParquet): businesses and landmarks OpenStreetMap lacks (lodges, petrol
  pumps, hospitals, companies), kept only where Overture is fairly sure the place exists (confidence >= MIN_CONF) and
  where OpenStreetMap has no place of the same name within 250 m.

Each row: [id, name, marathi_name, kind, lat, lon, size_km, other_names]
  id          stable: 'osm:n123', 'osm:w123', 'osm:r123' (OpenStreetMap node, way, relation) or 'ovt:<Overture id>'
  kind        what the place is (KINDS); it decides how precisely the place pins an incident
  size_km     rough extent of a mapped shape (0 for a point): a large shape (an industrial estate, a campus) is
              neighbourhood-sized, not a spot
  other_names alternative, old, short and official names (English or Marathi)
Runs monthly. usage: python gazetteer.py <osm.geojsonseq> [<overture_places.parquet>]"""
import gzip
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import places as P

OUT = Path(__file__).resolve().parent.parent / 'data' / 'places.json.gz'
DEV = re.compile('[ऀ-ॿ]')
MIN_CONF = 0.7

LOCALITY = {'suburb', 'neighbourhood', 'quarter', 'village', 'hamlet', 'locality', 'town', 'city_block',
            'isolated_dwelling', 'borough', 'plot', 'farm'}
SHOPS = {'mall', 'supermarket', 'department_store', 'jewelry', 'alcohol', 'wine', 'beverages', 'mobile_phone',
         'electronics', 'bakery', 'hardware', 'car', 'motorcycle', 'furniture', 'clothes', 'chemist', 'general', 'convenience'}


def kind_of(t):
    """What an OpenStreetMap feature is (its tags), or None when it is not a place an incident could happen at."""
    nm = ' '.join(t.get(k, '') for k in ('name', 'name:en', 'name:mr'))
    am, hw, lu = t.get('amenity'), t.get('highway'), t.get('landuse')
    if t.get('place') in LOCALITY:
        return 'locality'
    if am == 'police' or re.search(r'\bpolice\b|पोलीस|पोलिस|chowki|चौकी', nm, re.I):
        return 'police'
    if am in ('crematorium', 'grave_yard') or lu == 'cemetery' or re.search(r'cremato|smashan|shmashan|shamshan|स्मशान|'
                                                                           r'cemeter|kabrastan|qabrastan|कब्रस्तान|burial', nm, re.I):
        return 'crem'
    roadname = re.search(r'\b(road|marg|path|rasta|highway|street|lane)\b|रस्ता|मार्ग|रोड', nm, re.I)
    if t.get('place') == 'square' or t.get('junction') or hw in ('traffic_signals', 'mini_roundabout') or \
            (hw and not roadname and re.search(r'chowk|chauk|चौक|phata|फाटा|circle|\bnaka\b|नाका|corner', nm, re.I)):
        return 'junction'                       # a road named after a chowk ("... Chowk Road") is a road, not the chowk
    if t.get('bridge') or t.get('man_made') == 'bridge' or \
            (hw and re.search(r'bridge|पूल|पुल|flyover|over ?bridge|underpass|subway|separator', nm, re.I)):
        return 'bridge'
    if t.get('railway') in ('station', 'halt') or t.get('public_transport') == 'station' or am == 'bus_station' \
            or t.get('aeroway') in ('aerodrome', 'terminal'):
        return 'station'
    if hw == 'bus_stop' or (t.get('public_transport') == 'platform' and t.get('bus')):
        return 'stop'
    if hw or t.get('railway') or t.get('waterway') in ('river', 'stream', 'canal', 'drain'):
        return None                                   # a road, rail line or river: not a spot
    if t.get('natural') in ('peak', 'hill', 'ridge', 'cliff', 'saddle') or \
            (re.search(r'tekdi|tekadi|टेकडी|\bhills?\b', nm, re.I) and not (t.get('building') or lu or am or t.get('shop'))):
        return 'hill'
    if am in ('hospital', 'clinic', 'doctors', 'nursing_home') or t.get('healthcare') in ('hospital', 'clinic', 'centre'):
        return 'health'
    if am in ('school', 'college', 'university', 'kindergarten', 'training') or t.get('building') in ('school', 'college', 'university'):
        return 'edu'
    if t.get('tourism') in ('hotel', 'guest_house', 'motel', 'hostel', 'resort', 'chalet'):
        return 'lodging'
    if am in ('restaurant', 'bar', 'pub', 'cafe', 'fast_food', 'food_court', 'nightclub', 'biergarten'):
        return 'food'
    if am == 'fuel':
        return 'fuel'
    if am in ('townhall', 'courthouse', 'prison', 'post_office', 'fire_station', 'community_centre', 'library',
              'social_facility', 'public_building') or t.get('office') == 'government' or t.get('government'):
        return 'civic'
    if am == 'marketplace' or t.get('shop') in ('mall', 'supermarket', 'department_store'):
        return 'market'
    if am in ('bank', 'atm', 'bureau_de_change'):
        return 'bank'
    if am == 'place_of_worship' or t.get('building') in ('temple', 'mosque', 'church'):
        return 'worship'
    if am in ('waste_disposal', 'recycling', 'waste_transfer_station') or lu == 'landfill':
        return 'landmark'
    if t.get('leisure') in ('park', 'garden', 'stadium', 'sports_centre', 'nature_reserve', 'playground', 'pitch',
                            'swimming_pool', 'water_park', 'golf_course') or lu == 'recreation_ground':
        return 'park'
    if t.get('natural') == 'water' or t.get('water') or t.get('waterway') == 'dam' or lu == 'reservoir':
        return 'water'
    if t.get('historic') or t.get('tourism') in ('attraction', 'viewpoint', 'museum', 'zoo', 'theme_park') or \
            am in ('cinema', 'theatre', 'arts_centre', 'events_venue', 'conference_centre') or lu == 'military':
        return 'landmark'
    if lu == 'industrial' or t.get('man_made') == 'works' or t.get('industrial') or t.get('office') == 'company' or \
            t.get('building') in ('industrial', 'warehouse'):
        return 'industry'
    if t.get('shop') in SHOPS:
        return 'shop'
    if lu == 'residential' or t.get('building') in ('apartments', 'residential', 'dormitory') or t.get('residential'):
        return 'society'
    if t.get('building') or t.get('office') or t.get('shop') or lu in ('commercial', 'retail'):
        return 'building'
    return None


def extent(geom):
    """A representative point (lat, lon) and the rough size of the shape in km (0 for a point)."""
    g, c = geom['type'], geom['coordinates']
    if g == 'Point':
        return c[1], c[0], 0.0
    if g == 'LineString':
        pts = c
    elif g == 'Polygon':
        pts = c[0]
    elif g == 'MultiPolygon':
        pts = [p for poly in c for p in poly[0]]
    elif g == 'MultiLineString':
        pts = [p for line in c for p in line]
    else:
        return None
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if g in ('Polygon', 'MultiPolygon') and len(pts) >= 4:
        # Area-weighted centre of the (largest) outer ring: the vertex average drifts towards the detailed side.
        ring = c[0] if g == 'Polygon' else max((poly[0] for poly in c), key=len)
        a = cx = cy = 0.0
        for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
            k = x0 * y1 - x1 * y0
            a += k
            cx += (x0 + x1) * k
            cy += (y0 + y1) * k
        if abs(a) > 1e-12:
            lon, lat = cx / (3 * a), cy / (3 * a)
        else:
            lon, lat = sum(xs) / len(xs), sum(ys) / len(ys)
    else:
        lon, lat = sum(xs) / len(xs), sum(ys) / len(ys)
    size = math.hypot((max(xs) - min(xs)) * 111.0 * math.cos(math.radians(lat)), (max(ys) - min(ys)) * 111.0)
    return lat, lon, size


def osm_id(feat):
    """'osm:n123' / 'osm:w123' / 'osm:r123'. osmium's type_id ids name areas 'a' + 2 x way id (or 2 x relation id + 1)."""
    i = str(feat.get('id') or '')
    m = re.match(r'^([nwra])(\d+)$', i)
    if not m:
        return None
    t, n = m.group(1), int(m.group(2))
    if t == 'a':
        t, n = ('w', n // 2) if n % 2 == 0 else ('r', (n - 1) // 2)
    return 'osm:%s%d' % (t, n)


def split_names(v):
    return [x.strip() for x in str(v or '').split(';') if x.strip()]


def from_osm(src, rows, seen, counts):
    with open(src, encoding='utf-8') as f:
        for line in f:
            line = line.strip().lstrip('\x1e')          # geojsonseq lines may start with a record separator
            if not line:
                continue
            try:
                feat = json.loads(line)
            except ValueError:
                continue
            t = feat.get('properties') or {}
            kind = kind_of(t)
            if not kind or not feat.get('geometry'):
                continue
            raw = (t.get('name') or '').strip()
            en = (t.get('name:en') or '').strip()
            name = en or raw
            mr = (t.get('name:mr') or (raw if DEV.search(raw) else '') or
                  (t.get('name:hi') if DEV.search(t.get('name:hi', '')) else '')).strip()
            if DEV.search(name) and not en:
                name = raw                              # Marathi only: kept as it is written
            alts = []
            for k in ('alt_name', 'old_name', 'short_name', 'official_name', 'loc_name', 'alt_name:en', 'alt_name:mr',
                      'old_name:en', 'old_name:mr', 'name:hi'):
                alts += split_names(t.get(k))
            if raw and raw != name and raw != mr:
                alts.append(raw)
            alts = [a for a in dict.fromkeys(alts) if a not in (name, mr)][:6]
            pt = extent(feat['geometry'])
            oid = osm_id(feat)
            if not name or not pt or not oid:
                continue
            lat, lon, size = pt
            # The same named thing mapped twice nearby (both sides of a road for a bus stop, a node and a shape):
            # keep the first.
            key = (name.lower(), kind, round(lat, 3 if kind != 'stop' else 2), round(lon, 3 if kind != 'stop' else 2))
            if key in seen:
                continue
            seen.add(key)
            rows.append([oid, name, mr if mr != name else '', kind, round(lat, 5), round(lon, 5), round(size, 2), alts])
            counts['osm:' + kind] = counts.get('osm:' + kind, 0) + 1


# Overture's category names -> our kinds (first match wins).
OVT = [(re.compile(p), k) for p, k in [
    (r'cremat|cemeter|funeral', 'crem'),
    (r'police', 'police'),
    (r'hotel|motel|lodg|guest_house|hostel|resort|bed_and_breakfast|\binn\b', 'lodging'),
    (r'gas_station|fuel|petrol', 'fuel'),
    (r'hospital|clinic|medical_cent|nursing|health_cent|emergency|diagnostic|maternity', 'health'),
    (r'school|college|universit|educat|academ|institut|kindergarten|preschool|coaching', 'edu'),
    (r'temple|church|mosque|gurudwara|gurdwara|religio|place_of_worship|synagogue|buddhis|jain|shrine|dargah', 'worship'),
    (r'restaurant|\bbar\b|_bar\b|pub\b|cafe|coffee|bakery|food|dhaba|eatery|lounge|night_?club|brewery|tea_room|dessert|sweet|canteen|mess', 'food'),
    (r'\bbank|atm|credit_union|financ', 'bank'),
    (r'shopping_cent|\bmall|supermarket|department_store|market', 'market'),
    (r'jewel|liquor|wine|beer|mobile_phone|electronics|hardware|furniture', 'shop'),
    (r'train_station|railway|bus_station|metro_station|transportation|airport|bus_stop', 'station'),
    (r'government|courthouse|court|post_office|fire_department|fire_station|town_hall|city_hall|municipal|public_service|'
     r'social_service|community_cent|library|prison|jail', 'civic'),
    (r'park|garden|stadium|sports|playground|swimming|lake|fort|castle|monument|landmark|historic|museum|zoo|tourist|'
     r'attraction|waterfall|\bdam\b|reservoir|cinema|theat|wedding|banquet|event_venue|lawn', 'landmark'),
    (r'factory|manufactur|industr|pharmaceut|chemical|warehouse|logistic|automotive_parts|steel|engineering|plant\b', 'industry'),
    (r'apartment|condominium|housing|residential_build|gated_community', 'society'),
]]


def from_overture(src, rows, counts):
    """Overture places that OpenStreetMap does not already have (same sound of name within 250 m)."""
    import pyarrow.parquet as pq
    have = set(pq.read_schema(src).names)
    t = pq.read_table(src, columns=[c for c in ('id', 'names', 'categories', 'basic_category', 'confidence', 'bbox', 'geometry')
                                    if c in have])
    if 'categories' not in have:                    # newer releases: one plain category per place
        import pyarrow as pa
        base = t.column('basic_category').to_pylist() if 'basic_category' in have else [None] * t.num_rows
        t = t.append_column('categories', pa.array([dict(primary=b or '', alternate=[]) for b in base]))
    print('overture columns: %s' % sorted(have))
    if 'bbox' not in have:                          # older files: the point from the geometry (WKB point)
        import struct
        pts = []
        for g in t.column('geometry').to_pylist():
            try:
                bo = '<' if g[0] == 1 else '>'
                x, y = struct.unpack(bo + 'dd', g[5:21])
                pts.append(dict(xmin=x, xmax=x, ymin=y, ymax=y))
            except Exception:
                pts.append(None)
        import pyarrow as pa
        t = t.append_column('bbox', pa.array(pts))
    known = {}
    for r in rows:
        for nm in [r[1], r[2]] + r[7]:
            for k in P.name_keys(nm):
                known.setdefault(k, []).append((r[4], r[5]))
    kept = 0
    for i, n, c, conf, b in zip(*(t.column(x).to_pylist() for x in ('id', 'names', 'categories', 'confidence', 'bbox'))):
        if not n or not b or (conf or 0) < MIN_CONF:
            continue
        name = (n.get('primary') or '').strip()
        if len(name) < 3:
            continue
        cats = [(c or {}).get('primary') or ''] + list((c or {}).get('alternate') or [])
        kind = next((k for cat in cats if cat for p, k in OVT if p.search(cat)), None)
        if not kind:
            continue
        lat, lon = (b['ymin'] + b['ymax']) / 2, (b['xmin'] + b['xmax']) / 2
        if any(P.km(lat, lon, la, lo) < 0.25 for k in P.name_keys(name) for la, lo in known.get(k, ())):
            continue
        common = n.get('common') or []
        common = dict(common) if isinstance(common, list) else dict(common)
        mr = (common.get('mr') or common.get('hi') or '').strip()
        rows.append(['ovt:' + i, name, mr, kind, round(lat, 5), round(lon, 5), 0.0, []])
        counts['ovt:' + kind] = counts.get('ovt:' + kind, 0) + 1
        kept += 1
    print('overture: %d places kept of %d' % (kept, t.num_rows))


def main(osm, ovt=None):
    rows, seen, counts = [], set(), {}
    from_osm(osm, rows, seen, counts)
    osm_count = len(rows)
    if ovt and Path(ovt).exists():
        try:
            from_overture(ovt, rows, counts)
        except Exception as ex:
            del rows[osm_count:]  # discard partial imports, even after a late parse error
            counts = {k: v for k, v in counts.items() if not k.startswith('ovt:')}
            print('overture skipped: %s' % str(ex)[:200])
    if len(rows) == osm_count and OUT.exists():
        with gzip.open(OUT, 'rt', encoding='utf-8') as previous:
            if any(r[0].startswith('ovt:') for r in json.load(previous)['rows']):
                print('::warning::Overture contributed no places. Keeping the previous two-source list.')
                return
    for k, n in sorted(counts.items()):
        print('%-16s %d' % (k, n))
    print('places=%d' % len(rows))
    if len(rows) < 5000:
        raise SystemExit('too few places (%d): keeping the old list' % len(rows))
    meta = dict(v=2, built=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ'),
                row=['id', 'name', 'marathi', 'kind', 'lat', 'lon', 'size_km', 'other_names'],
                sources=['OpenStreetMap contributors (ODbL), Geofabrik western-zone extract'])
    if len(rows) > osm_count:
        meta['sources'].append('Overture Maps Foundation places (CDLA-Permissive-2.0 / ODbL)')
    body = json.dumps(dict(meta, rows=rows), ensure_ascii=False, separators=(',', ':'))
    OUT.write_bytes(gzip.compress(body.encode('utf-8'), compresslevel=9, mtime=0))   # same list -> same file
    print('wrote %s (%.1f MB unpacked)' % (OUT.name, len(body.encode('utf-8')) / 1e6))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
