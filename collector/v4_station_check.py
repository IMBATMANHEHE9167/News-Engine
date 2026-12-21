"""Measure station-name coverage of dated newspaper evidence on a saved report snapshot."""
import csv
import json
import re
import subprocess
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import engine


def station_key(name):
    name = unicodedata.normalize('NFC', name).casefold()
    name = ' '.join(name.split())
    # Dattawadi also names a chowki. Only the explicit former station name is supported.
    if name in ('dattawadi police station', 'police station dattawadi'):
        return 'dattawadi police station'
    name = name.removeprefix('police station ')
    return re.sub(r'\s+(?:police station|पोलीस ठाणे|पोलिस ठाणे)$', '', name)


def registration_replay(rows):
    """Measure evidence availability without treating model summaries as source text."""
    counts = Counter()
    for row in rows:
        reading = engine.verdict(row)
        if not isinstance(reading, dict) or not reading.get('ok'):
            continue
        counts['settled'] += 1
        saved = (reading.get('facts') or {}).get('registering_force')
        if saved:
            counts['saved force'] += 1
        for source, text in [('headline', row.get('t')), ('summary', reading.get('s'))]:
            if not text:
                continue
            counts[source + ' present'] += 1
            for force in ('pune_city', 'pune_rural', 'pimpri_chinchwad', 'other'):
                candidate = {'registering_force': force}
                engine.check_registering_force(candidate, text)
                if candidate:
                    counts[source + ' explicit registration'] += 1
                    if saved == force:
                        counts[source + ' supports saved force'] += 1
                    break
    return counts


LOCAL_FORCES = {'Pune City': 'pune_city', 'Pune Rural': 'pune_rural', 'Pimpri Chinchwad': 'pimpri_chinchwad'}


def station_candidate(reading, evidence, aliases, transferred):
    """Return a review candidate only. Newspaper dates do not establish registration dates."""
    if not reading.get('ok') or (reading.get('facts') or {}).get('registering_force'):
        return None
    name = station_key(reading.get('ps') or '')
    canonical = aliases.get(name, name)
    if not canonical or canonical in transferred:
        return None
    forces = {item['force_as_reported'] for item in evidence.get(canonical, [])}
    if len(forces) == 1:
        return LOCAL_FORCES.get(next(iter(forces)))
    return None


def unmatched_summary(rows, evidence, aliases, mapped_names):
    """Aggregate only. Never emit a free-text station field or use guesses for assignment."""
    groups, known_places = Counter(), Counter()
    # Search terms for prioritising newspaper research only, separate from verified aliases.
    terms = set('baramati shirur daund indapur junnar manchar yavat rajgurunagar narayangaon '
                'alephata bhor rajgad paud mulshi haveli bhigwan walchandnagar shikrapur '
                'ranjangaon talegaon chakan uruli velha kamshet wada otur supa sasward '
                'wanowrie wanwadi yerwada yerawda mundhawa airport camp khadaki bundgarden '
                'chatushrungi chaturshrungi chatushringi sinhgad kharadi kondhawa '
                'perne lohegaon dhanori katraj vishrambag vishrantwadi'.split())
    terms.update(('baramati city', 'baramati rural', 'baramati taluka', 'baramati town',
                  'pune rural', 'pune city', 'pune railway', 'pune cantonment', 'shivaji nagar',
                  'sinhgad road', 'sinhagad road', 'deccan gymkhana', 'vimaan nagar', 'viman nagar',
                  'warje malvadi', 'wanavdi', 'talegaon dabhade', 'chakan midc', 'lonikand rural',
                  'khadki railway', 'sangavi', 'hinjewadi phase 1', 'marketyard', 'pimpri chinchwad'))
    for row in rows:
        reading = engine.verdict(row)
        if not isinstance(reading, dict) or not reading.get('ok'):
            continue
        name = station_key(reading.get('ps') or '')
        if not name or aliases.get(name, name) in evidence:
            continue
        if name in mapped_names:
            groups['ambiguous map label'] += 1
        elif re.search(r'chowk[iy]|outpost|चौकी', name):
            groups['outpost wording'] += 1
        elif re.search(r'cyber|सायबर|crime branch|गुन्हे शाखा', name):
            groups['special unit wording'] += 1
        elif re.search(r'railway|\bgrp\b|\brpf\b', name):
            groups['railway wording'] += 1
        elif re.search(r'[अ-ह]', name):
            groups['Devanagari'] += 1
        else:
            groups['other'] += 1
        if name in terms:
            known_places[name] += 1
    return groups, known_places


def coverage(rows, evidence, aliases, mapped_names, transferred):
    counts = Counter()
    unresolved = Counter()
    date_review = Counter()
    for row in rows:
        reading = engine.verdict(row)
        if not isinstance(reading, dict) or not reading.get('ok'):
            continue
        name = station_key(reading.get('ps') or '')
        if not name:
            counts['no station in settled reading'] += 1
            continue
        canonical = aliases.get(name, name)
        if canonical in transferred:
            # Neither publication day nor crime day establishes the original registration day.
            date_review[canonical] += 1
            counts['registration date required after transfer'] += 1
            continue
        observations = evidence.get(canonical, [])
        if not observations:
            counts['no exact station match'] += 1
            if name in mapped_names:
                unresolved[name] += 1
        elif len({item['force_as_reported'] for item in observations}) > 1:
            counts['different forces in dated evidence'] += 1
        elif observations[0]['force_as_reported'] not in LOCAL_FORCES:
            counts['documented force outside the three local forces'] += 1
        elif canonical != name:
            counts['verified alternate name matches evidence'] += 1
        else:
            counts['station name matches evidence'] += 1
    return counts, unresolved, date_review


if __name__ == '__main__':
    evidence = defaultdict(list)
    citations = set()
    path = Path(__file__).with_name('station_force_evidence.csv')
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for item in csv.DictReader(stream):
            date.fromisoformat(item['source_date'])
            if not item['source'].startswith(('https://', 'http://')) or not item['force_as_reported']:
                raise ValueError('Incomplete station evidence')
            name = station_key(item['station'])
            citation = (name, item['force_as_reported'], item['source'])
            if citation in citations:
                raise ValueError(f'Duplicate station citation for {name}')
            citations.add(citation)
            evidence[name].append(item)
    assert 'bhosari' in evidence and 'bhosari midc' in evidence
    assert station_key(' Bhosari  MIDC Police Station ') == 'bhosari midc'
    assert station_key('Bhosari police chowki') not in evidence
    aliases = {}
    alias_dates = {}
    with path.with_name('station_name_evidence.csv').open(encoding='utf-8-sig', newline='') as stream:
        for item in csv.DictReader(stream):
            date.fromisoformat(item['source_date'])
            canonical = station_key(item['station'])
            name = station_key(item['published_name'])
            if canonical not in evidence or not name or not item['source']:
                raise ValueError('Incomplete station name evidence')
            if (name in evidence and canonical != name) or aliases.setdefault(name, canonical) != canonical:
                raise ValueError('Conflicting station name evidence')
            alias_dates[name] = min(alias_dates.get(name, date.max), date.fromisoformat(item['source_date']))
    assert aliases.get(station_key('खराडी पोलीस ठाणे')) == 'kharadi'
    assert station_key('खराडी पोलीस चौकी') not in aliases
    snapshot = '9367548c80ee6f0f30d9b967d260b2906c6b9d4a'
    rows = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/incidents.json']))
    with path.with_name('station_review_candidates.csv').open(encoding='utf-8-sig', newline='') as stream:
        mapped_names = {station_key(item['map_label']) for item in csv.DictReader(stream)}
    # Preserve visibility of the ambiguous short form without accepting it as an alias.
    if 'dattawadi police station' in mapped_names:
        mapped_names.add('dattawadi')
    transferred = set()
    with path.with_name('station_force_transfers.csv').open(encoding='utf-8-sig', newline='') as stream:
        for item in csv.DictReader(stream):
            day = date.fromisoformat(item['effective_date'])
            name = station_key(item['station'])
            if not item['source'] or item['previous_force'] == item['new_force']:
                raise ValueError('Incomplete transfer evidence')
            if not any(e['force_as_reported'] == item['previous_force'] and date.fromisoformat(e['source_date']) < day
                       for e in evidence[name]):
                raise ValueError('Transfer lacks pre-transfer evidence')
            if not any(e['force_as_reported'] == item['new_force'] and date.fromisoformat(e['source_date']) >= day
                       for e in evidence[name]):
                raise ValueError('Transfer lacks corroborating later force evidence')
            transferred.add(name)
    counts, unresolved, date_review = coverage(rows, evidence, aliases, mapped_names, transferred)
    def candidate(reading):
        return station_candidate(reading, evidence, aliases, transferred)

    assert candidate({'ok': True, 'ps': 'Police Station Ravet'}) == 'pimpri_chinchwad'
    for label, force in [('Uttam Nagar','pune_city'), ('Bhigwan','pune_rural'), ('Ranjangaon MIDC','pune_rural')]:
        assert candidate({'ok':True,'ps':label+' Police Station'}) == force
        assert candidate({'ok':True,'ps':label+' chowki'}) is None
        assert len({urlsplit(x['source']).hostname.removeprefix('www.') for x in evidence[station_key(label)]}) >= 2
    assert station_key('Ranjangaon MIDC') not in aliases
    assert candidate({'ok':True, 'ps':'Velha Police Station'}) == 'pune_rural'
    assert candidate({'ok':True, 'ps':'Velha chowki'}) is None
    for label in ('Chatushrungi', 'Wanowrie', 'Deccan Gymkhana', 'Sinhgad Road', 'Wanwadi'):
        assert candidate({'ok': True, 'ps': label + ' Police Station'}) == 'pune_city'
        assert candidate({'ok': True, 'ps': label + ' chowki'}) is None
    assert candidate({'ok': True, 'ps': 'Airport'}) is None
    for label in ('Daund', 'Manchar', 'Baramati Taluka', 'Baramati City'):
        assert candidate({'ok': True, 'ps': label + ' Police Station'}) == 'pune_rural'
    for label in ('Baramati', 'Daund Railway', 'Daund GRP'):
        assert candidate({'ok': True, 'ps': label + ' Police Station'}) is None
    assert candidate({'ok': True, 'ps': 'Dattawadi Police Station'}) == 'pune_city'
    for label in ('Dattawadi', 'Dattawadi police chowki', 'Dattawadi Police Station Road'):
        assert candidate({'ok': True, 'ps': label}) is None
    assert candidate({'ok': True, 'ps': 'Police Chowki Ravet'}) is None
    assert candidate({'ok': True, 'ps': 'Police Station Khed'}) is None
    assert {item['force_as_reported'] for item in evidence['supa']} == {'Pune Rural','Ahmednagar district'}
    assert candidate({'ok': True, 'ps': 'Supa Police Station'}) is None
    assert candidate({'ok': True, 'ps': 'Supa', 'a':'baramati'}) is None
    assert candidate({'ok': True, 'ps': 'Police Station Lonikand'}) is None
    current = json.loads(subprocess.check_output(['git', 'show', 'origin/main:data/incidents.json']))
    current_counts, mapped, dates = coverage(current, evidence, aliases, mapped_names, transferred)
    current_registration = registration_replay(current)
    assert current_registration['settled'] == sum(current_counts.values())
    print('::notice title=Current registration evidence::' + json.dumps(current_registration))
    groups, places = unmatched_summary(current, evidence, aliases, mapped_names)
    assert sum(groups.values()) == current_counts['no exact station match']
    print('::notice title=Current unmatched station groups::' + json.dumps({
        'groups': groups, 'research_terms': places.most_common(12)}, ensure_ascii=False))
    print('::notice title=Current station coverage::' + json.dumps(current_counts))
    print('::notice title=Current unresolved map labels::' + json.dumps(mapped))
    print('::notice title=Current transfer holds::' + json.dumps(dates))
    current_candidates = Counter()
    before_evidence = Counter()
    single_host = Counter()
    later_corroboration = Counter()
    later_alias = Counter()
    publishers = {name: {urlsplit(item['source']).hostname.removeprefix('www.') for item in observations}
                  for name, observations in evidence.items()}
    earliest = {name: min(date.fromisoformat(item['source_date']) for item in observations)
                for name, observations in evidence.items() if observations}
    for record in current:
        decision = engine.verdict(record)
        if isinstance(decision, dict) and decision.get('ok'):
            proposed = candidate(decision)
            current_candidates[proposed or 'held_or_already_recorded'] += 1
            if proposed:
                key = station_key(decision['ps'])
                canonical = aliases.get(key, key)
                if len(publishers[canonical]) == 1:
                    single_host[canonical] += 1
                published = date.fromisoformat(engine.day_str(engine.day_of(record['d'])))
                if key in alias_dates and published < alias_dates[key]:
                    later_alias[canonical] += 1
                if published < earliest[canonical]:
                    before_evidence[canonical] += 1
                # Later corroboration cannot establish what was known on publication day.
                known = {urlsplit(item['source']).hostname.removeprefix('www.')
                         for item in evidence[canonical] if date.fromisoformat(item['source_date']) <= published}
                if len(known) < 2 and len(publishers[canonical]) >= 2:
                    later_corroboration[canonical] += 1
    print('::notice title=Current alternate name evidence after report date::' + json.dumps({
        'reports': sum(later_alias.values()), 'stations': later_alias.most_common(15)}))
    print('::notice title=Current second publisher after report date::' + json.dumps({
        'reports': sum(later_corroboration.values()), 'stations': len(later_corroboration),
        'largest': later_corroboration.most_common(10)}))
    print('::notice title=Current publication predates force evidence::' + json.dumps({
        'reports': sum(before_evidence.values()), 'stations': len(before_evidence),
        'largest': before_evidence.most_common(10)}))
    assert sum(current_candidates.values()) == sum(current_counts.values())
    print('::notice title=Current review candidates::' + json.dumps(current_candidates))
    print('::notice title=Current evidence from one publisher host::' + json.dumps({
        'reports': sum(single_host.values()), 'stations': len(single_host),
        'largest': single_host.most_common(20)}))
    for station in ('Khed', 'Lonikand', 'Loni Kalbhor', 'Daund Railway', 'Lonavala', ''):
        assert candidate({'ok': True, 'ps': station}) is None
    example = {'ok': True, 'ps': 'खराडी पोलीस ठाणे'}
    assert candidate(example) == 'pune_city'
    assert candidate(dict(example, facts={'registering_force': 'pune_rural'})) is None
    assert candidate(dict(example, ok=False)) is None
    candidates = Counter()
    regions = {'pune_city': 'city', 'pimpri_chinchwad': 'pcmc', 'pune_rural': 'rural'}
    comparisons = Counter()
    disagreements = Counter()
    report_regions = {}
    report_stations = {}
    disputed_ids = set()
    earlier_reports = Counter()
    for row in rows:
        reading = engine.verdict(row)
        if isinstance(reading, dict):
            force = candidate(reading)
            if force:
                candidates[force] += 1
                name = station_key(reading['ps'])
                canonical = aliases.get(name, name)
                current = engine.AREA.get(row.get('a'), {}).get('r')
                proposed = regions[force]
                report_regions[row['id']] = proposed
                report_stations[row['id']] = canonical
                comparisons[f'{current or "unplaced"} to {proposed}'] += 1
                if current and current != proposed:
                    disagreements[canonical] += 1
                    disputed_ids.add(row['id'])
                published = date.fromisoformat(engine.day_str(engine.day_of(row['d'])))
                if published < earliest[canonical]:
                    earlier_reports[canonical] += 1
    print('::notice title=Published before first station force evidence::'
          f'{sum(earlier_reports.values())} reports, {len(earlier_reports)} stations, '
          f'largest groups {json.dumps(earlier_reports.most_common(10))}')
    print('::notice title=Station review candidates by force::' + json.dumps(candidates))
    assert sum(comparisons.values()) == sum(candidates.values())
    print('::notice title=Report area versus station region::' + json.dumps(comparisons))
    print('::notice title=Station disagreements by report::'
          f'{sum(disagreements.values())} reports, largest groups {json.dumps(disagreements.most_common(10))}')
    events = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/events.json']))
    affected = Counter()
    all_cases = Counter()
    transitions = Counter()
    covered = set()
    review = []
    for event in events:
        if event.get('uv'):
            continue
        ids = {report['id'] for report in event['reports']}
        disputed = ids & disputed_ids
        proposals = {report_regions[key] for key in ids if key in report_regions}
        if not proposals:
            all_cases['no candidate'] += 1
            continue
        current = engine.AREA.get(event.get('a'), {}).get('r')
        if len(proposals) > 1:
            status = 'competing forces'
        elif not current:
            status = 'unplaced'
        elif current in proposals:
            status = 'case agrees'
        else:
            status = 'case differs'
        all_cases[status] += 1
        if status == 'competing forces' or (status == 'case differs' and not disputed):
            stations = [(key, report_stations[key], report_regions[key]) for key in sorted(ids)
                        if key in report_stations]
            review.append((current, sorted(ids), stations))
        if status in ('case differs', 'unplaced'):
            transitions[f'{current or "unplaced"} to {next(iter(proposals))}'] += 1
        if not disputed:
            continue
        covered.update(disputed)
        point = event.get('p')
        precision = 'exact' if point and point[3] == 'x' else 'no exact point'
        affected[f'{status}, {precision}'] += 1
    assert sum(all_cases.values()) == sum(not event.get('uv') for event in events)
    print('::notice title=All counted case regions::' + json.dumps(all_cases))
    import cases
    pairs = json.loads(subprocess.check_output(['git', 'show', f'{snapshot}:data/pairs4.json']))
    categories = {category['id'] for category in engine.CATS}
    inputs = [row for row in rows if row.get('c') in categories and not row.get('nx')]
    import importlib.util
    import tempfile
    from copy import deepcopy
    baseline = '6fad318ded8384d307c3b0a187494b6fab0cf43e'
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'baseline_cases.py'
        source.write_bytes(subprocess.check_output(['git', 'show', f'{baseline}:collector/cases.py']))
        spec = importlib.util.spec_from_file_location('baseline_cases', source)
        previous = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(previous)
        before, prior_queue = previous.build(deepcopy(inputs), verdicts=pairs)
    rebuilt, queue = cases.build(inputs, verdicts=pairs)
    membership = {report['id']: index for index, event in enumerate(rebuilt) for report in event['reports']}
    for related in (('1c15867', 'kep4vy', 'ns551u', 'e32nua'), ('akufui', 'yax8rw')):
        assert len({membership[key] for key in related}) == 1
    assert membership['1c15867'] != membership['akufui']
    assert membership['13n7m0t'] == membership['p679p7'] != membership['8ax3zx']
    assert membership['1ld5laz'] == membership['kayfj1'] != membership['10xjpe2']
    new_pairs = {key for key, _, _ in queue} - {key for key, _, _ in prior_queue}
    print('::notice title=New review pairs::' + json.dumps(sorted(new_pairs)))
    splits = []
    for event in before:
        groups = defaultdict(list)
        for report in event['reports']:
            groups[membership[report['id']]].append(report['id'])
        if len(groups) > 1:
            splits.append([sorted(group) if len(group) <= 6 else [min(group), len(group)] for group in groups.values()])
    print('::notice title=Case split audit::' + json.dumps({
        'counted': [sum(not event.get('uv') for event in batch) for batch in (before, rebuilt)],
        'queue': [len(prior_queue), len(queue)], 'splits': splits}))
    print('::notice title=Joined case replay::' + json.dumps({
        ids[0]: Counter(membership.get(key) for key in ids).most_common()
        for _, ids, _ in review}))
    print('::notice title=Case region review directions::' + json.dumps(transitions))
    print('::notice title=Counted cases containing disputed reports::'
          f'{len(covered)} reports in {sum(affected.values())} cases, {json.dumps(affected)}, '
          f'{len(disputed_ids - covered)} reports outside counted cases')
    replay = registration_replay(rows)
    assert replay['settled'] == sum(counts.values())
    print('::notice title=Registration evidence replay::' + json.dumps(replay))
    if not counts['station name matches evidence']:
        raise ValueError('No station evidence matched the saved readings')
    print(f'::notice title=Station evidence coverage::{len(evidence)} station names, {json.dumps(counts)}')
    # Only published map labels may appear in the output. Never print unchecked text from an article.
    print('::notice title=Unresolved mapped station names::' + json.dumps(unresolved.most_common(10)))
    print('::notice title=Registration date review for transferred stations::' + json.dumps(date_review))
