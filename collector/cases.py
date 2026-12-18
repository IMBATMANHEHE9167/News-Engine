"""Reports -> cases. One case = one crime event, with every report about it: other papers' versions, and later developments
(arrests, custody, chargesheets, twists) however many weeks later they come.

Design (v3, 22 Nov 2026). The details read from a report (area, type, day of the crime) are sometimes wrong, so they are
never allowed to decide which reports get compared; they only describe the case once it is formed.

1. Candidates. Every report is compared, by the meaning of its AI case label and summary, with every report published
   within PUB_WINDOW days of it, whatever area, type or crime day each was given; a later development with reports up to
   DEV_SPAN days before it. A shared victim name, an accused named on the same crime day, or a distinctive figure (an
   uncommon sum) also makes a pair a candidate.
2. Links. Two reports are the same case when: a victim is named in both (spelling-proof name keys); or the same accused
   is named on the same crime day; or a distinctive figure is shared; or the AI judge, shown both side by side, says so.
   Until a close pair is judged, only near-identical pairs (PROVISIONAL) are joined.
3. Never together. A judge's "different" is final: those two reports are never in one case, not even through other
   reports. Nor are reports whose named victims differ.
4. Every case is checked against its centre. A report joined through others (A like B, B like C) must itself be the same
   incident as the case's centre report: by a victim name, a shared figure or the judge's own verdict on that pair. Until
   the judge has seen that pair it is asked first; a "different" splits the report off on the next run.
5. The case's details are decided by its reports together: type and area by majority, death or injury only when enough
   of its reports say so, the day of the crime by the days its reports are sure of (impossible days ignored)."""
import os
import re
import sys
from collections import Counter
from datetime import date
from decimal import Decimal

import engine as E

try:
    import numpy as np
except Exception:             # the case builder works without numpy, more slowly
    np = None

PERSON = {'murder', 'women', 'violence'} | E.DISAPPEARANCE_CATEGORIES  # A victim's name can link these reports.
PUB_WINDOW = 4          # days between publication of two reports compared as possible duplicates
DEV_SPAN = 90           # days: a later development is compared with reports this far back
CASE_SPAN = 365         # days: a named victim links a case's reports this far apart
CANDIDATE = 0.55        # similarity from which a pair goes to the judge
DEV_CANDIDATE = 0.70    # similarity from which a development and an older report go to the judge
NEIGHBOUR = 0.30        # same kind of crime, same area, published within two days: from this similarity to the judge
TOP = 6                 # at most this many closest candidates per report (plus every name or figure match)
PROVISIONAL = 0.92      # until judged, pairs this alike (same family, published within 3 days) are joined
RARE_TOKEN = 25         # a lone name word in at most this many reports can identify a person
COVER_FROM = (date(2026, 5, 19) - date(1970, 1, 1)).days   # first day our history covers (collect.HISTORY_FROM)
CONFLICTS = []           # set by build(): judge verdicts that conflict across two cases, for the expert to settle first
CLUSTERS = []            # set by build(): small groups of reports whose verdicts contradict each other (A=B, B=C, A!=C),
                         # for one judge to sort in a single look (llm.judge_clusters): consistent by construction
CLUSTER_MAX = 12         # reports in one such group at most (a long-running story is settled pair by pair instead)
SPOT_KM = 0.5            # two named spots this close are one place ("PMC Building", "Manpa metro station", "Tilak Bridge")
BUSY = {'civic', 'station', 'stop', 'health', 'market', 'edu', 'police', 'building'}   # spots where much else happens too
_NUM = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10}
_DEAD = re.compile(r'\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b(?:\W+\w+){0,4}?\W+(?:died|dead|killed|deaths)\b', re.I)
_HURT = re.compile(r'\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b(?:\W+\w+){0,4}?\W+(?:were\s+)?(?:injured|hurt)\b', re.I)
_ROLE_STOP = set('with from that this their they were year years aged other others people person persons'.split())


_GOLD = re.compile(r'\bgold\b|सोन(?:े|ं|्?य)|सुवर्ण', re.I)
_SURVIVAL = re.compile(r'\bsurviv(?:ed|es) the (?:attack|assault|shooting|stabbing|crash)\b|'
                       r'\b(?:critically injured|in (?:a )?critical condition)\b|'
                       r'गंभीर जखमी|(?:हल्ल्यातून|अपघातातून)\s+बचाव', re.I)
_DEATH = re.compile(r'\b(?:killed|dead|died|succumbed|fatalit(?:y|ies))\b|मृत्यू|ठार', re.I)
_LATER_DEATH = re.compile(r'\b(?:later died|died (?:of|from) (?:his |her |their )?injuries|'
                          r'succumbed to (?:his |her |their )?injuries)\b|'
                          r'उपचारादरम्यान\s+मृत्यू|जखमांमुळे\s+मृत्यू', re.I)
_WEIGHT = re.compile(
    r'(?<![0-9.,])(?:(?P<kg>[0-9]+(?:\.[0-9]+)?)\s*(?:kilograms?|kilos?|kgs?|किलो)(?![A-Za-z])'
    r'(?:\s*(?P<extra>[0-9]+)\s*(?:grams?|g|ग्रॅम|ग्राम)(?![A-Za-z]))?'
    r'|(?P<g>[0-9]+(?:,[0-9]{3})*)\s*(?:grams?|g|ग्रॅम|ग्राम)(?![A-Za-z]))', re.I)


def gold_weights(text):
    """Distinctive gold masses, expressed in grams regardless of how the report writes the units."""
    text = E.to_ascii(text)
    weights = set()
    for match in _WEIGHT.finditer(text):
        if not _GOLD.search(text[max(0, match.start() - 24):match.end() + 24]):
            continue
        grams = (Decimal(match['kg']) * 1000 + int(match['extra'] or 0) if match['kg']
                 else Decimal(match['g'].replace(',', '')))
        if 1000 < grams <= 1000000 and grams == grams.to_integral_value() and grams % 1000:
            weights.add(int(grams))
    return weights


def counts(s):
    """(dead, injured) as a report's English summary states them ("Two students died and three were injured")."""
    out = []
    for rx in (_DEAD, _HURT):
        m = rx.search(s or '')
        out.append(None if not m else int(m.group(1)) if m.group(1).isdigit() else _NUM[m.group(1).lower()])
    return tuple(out)


def role_words(vr):
    """The words of a victim's description ("college students" -> {college, student})."""
    return {w[:-1] if w.endswith('s') else w for w in re.findall(r'[a-z]{4,}', (vr or '').lower()) if w not in _ROLE_STOP}


def outcome_from_reports(category, reports):
    """Settle conflicting outcomes while preserving an explicit later death or a separate fatality."""
    told = [r.get('o') for r in reports if r.get('o')]
    fatal = told.count('fatal')
    hurt = fatal + told.count('injured')
    third = max(1, len(reports) / 3.0)
    outcome = 'fatal' if fatal >= third else 'injured' if hurt >= third else None
    if category == 'murder':
        outcome = 'fatal'
    if outcome != 'fatal' or not (0 < fatal < len(told)):
        return category, outcome

    survival, later_death = [], []
    for report in reports:
        reading = E.best_reading(report) or {}
        # Keep the headline and case summary separate. A summary can mention an earlier death in the background.
        fields = [report.get('t') or '', reading.get('s') or '']
        status, published = report.get('o'), report['d']
        if len(reading.get('vn') or []) > 1 or any((counts(field)[0] or 0) > 1 for field in fields):
            return category, outcome
        if status == 'injured' and any(_SURVIVAL.search(field) and not _DEATH.search(field) for field in fields):
            if any(_SURVIVAL.search(field) and _DEATH.search(field) for field in fields):
                return category, outcome
            survival.append(published)
        elif status == 'fatal' and any(_LATER_DEATH.search(field) for field in fields):
            later_death.append(published)
    if survival and (not later_death or max(survival) > max(later_death)):
        return ('violence' if category == 'murder' else category), 'injured'
    return category, outcome


def pair_key(a, b):
    return '|'.join(sorted((a, b)))


# Reviewed on the 0c9847a2 snapshot. These individual pairs describe different incidents.
REVIEWED_DISTINCT_PAIRS = dict.fromkeys((
    '8ax3zx|p679p7',
    '19i0bd4|36ibd5', '1hwwiaj|36ibd5', '1mis4of|36ibd5',
    '1hwwiaj|4jufdp', '1lhk3ph|rrpzw6',
    '102tx01|vpe2fv', '1jcc1j7|vpe2fv', '1imsmam|vpe2fv', 'jr3qn8|vpe2fv',
    '4hfnha|hz4ud3', 'hz4ud3|qlz2o6', '1gozrxd|troglw',
), 'diff')


def distinctive(t):
    """A figure that identifies a case: a sum with decimals ("1.38C") or an uncommon number ("90916"), not "10L"."""
    if E.is_sum(t):
        return '.' in t
    return t.isdigit() and len(t) >= 4 and not t.endswith('00')


def build(items, vec=None, verdicts=None):
    """items: judged reports (no 'nx'). Returns (events, pairs_to_ask): pairs_to_ask = [(key, rec_a, rec_b)], most
    important first (checks of cases already shown, then the closest open pairs, newest first)."""
    verdicts = {**(verdicts or {}), **REVIEWED_DISTINCT_PAIRS}
    recs = []
    for r in items:
        L = E.best_reading(r) or {}
        pub = E.day_of(r['d'])
        day = (E.date.fromisoformat(r['i']) - E.date(1970, 1, 1)).days if r.get('i') else pub
        fp = list(dict.fromkeys(r.get('f') if r.get('f') is not None else E.fingerprint(r['t'])))
        weights = gold_weights(' '.join((r['t'], L.get('cl') or '', L.get('s') or ''))) if r['c'] in ('theft', 'burglary') else set()
        restored_death = E.is_recovered_death(r, L)
        cause = E.fatal_accident_cause(r['t'], L.get('s') or '') if restored_death and r['c'] == 'accident' else None
        fraud_channel = None
        if r['c'] in E.FRAUD_CATEGORIES and not r.get('uv'):
            fraud_channel = E.fraud_channel(r['t'], L.get('cl') or '', L.get('s') or '', article_channel=r.get('fc'))
        abduction = (r['c'] in E.DISAPPEARANCE_CATEGORIES and not r.get('uv')
                     and E.reported_abduction(r['t'], L.get('s') or ''))
        recs.append(dict(r=r, id=r['id'], c=E.category_id(r['c']), f=E.fam(r['c']), a=r.get('a'), day=day, pub=pub, stated=bool(r.get('ip')),
                         dev=r.get('k') == 'f', restored_death=restored_death, cause=cause, fraud_channel=fraud_channel,
                         abduction=abduction,
                         vn=L.get('vn') or [], an=L.get('an') or [], fp=fp,
                         fig={t for t in fp if distinctive(t)}, p=r.get('p'), h=r.get('h'), o=r.get('o'),
                         role=role_words(L.get('vr')), age=L.get('va') if isinstance(L.get('va'), int) else None,
                         cnt=counts(L.get('s')), weights=weights, station=' '.join(E.norm(L.get('ps') or '').casefold().split())))
    n = len(recs)
    ids = [x['id'] for x in recs]
    tok = Counter(t for x in recs for nm in x['vn'] + x['an'] for t in set(nm))
    rare = {t for t, k in tok.items() if k <= RARE_TOKEN}

    SIM = None
    if vec and np is not None:
        dim = len(next(iter(vec.values())))
        M = np.zeros((n, dim), dtype=np.float32)
        for i, k in enumerate(ids):
            if k in vec:
                M[i] = vec[k]
        SIM = M @ M.T                             # every pair's similarity at once

    def sim(i, j):
        if SIM is not None:
            return float(SIM[i, j])
        if vec and ids[i] in vec and ids[j] in vec:
            return sum(p * q for p, q in zip(vec[ids[i]], vec[ids[j]]))
        return 0.0

    def compatible(x, y):
        return x['f'] == y['f'] or (x['c'] in PERSON and y['c'] in PERSON)

    def victim_link(x, y):
        if (x['a'] and y['a'] and x['a'] != y['a'] and not x['dev'] and not y['dev']
                and abs(x['day'] - y['day']) > 7
                and (abs(x['pub'] - y['pub']) > 7 or
                     (x['c'] != y['c'] and (x['stated'] or y['stated'])))
                and not E.names_meet(x['an'], y['an'], rare)):
            return False
        return bool(x['vn'] and y['vn']) and compatible(x, y) and E.names_meet(x['vn'], y['vn'], rare)

    def accused_link(x, y):
        return x['f'] == y['f'] and x['stated'] and y['stated'] and abs(x['day'] - y['day']) <= 2 \
            and bool(x['an'] and y['an']) and E.names_meet(x['an'], y['an'], rare)

    def figure_link(x, y):
        return x['f'] == y['f'] and abs(x['pub'] - y['pub']) <= 7 and bool(x['fig'] & y['fig'])

    def recovery_link(x, y):
        return ((x['dev'] or y['dev']) and x['station'] and x['station'] == y['station']
                and x['a'] and x['a'] == y['a'] and bool(x['weights'] & y['weights'])
                and abs(x['pub'] - y['pub']) <= DEV_SPAN
                and not (x['stated'] and y['stated'] and abs(x['day'] - y['day']) > 3))

    def event_link(x, y):
        """The same named spot (within SPOT_KM, by the place resolver), the same sure day of the crime, the same kind of
        crime and the same outcome, another detail agreeing (the hour within one, the victims' description, the numbers
        killed or hurt, the victim's age, a figure) and nothing contradicting (hours, numbers, ages, sums or victims'
        names that differ). Papers name one spot differently ("outside PMC Building", "Manpa metro station bridge",
        "Tilak Bridge near Congress Bhawan": the Shivajinagar crash of 30 Nov 2026, kept in four cases by a fast judge
        that called those different places). A spot where much else happens (a court, a station, a hospital) needs two
        agreeing details. Never a later development: it may be weeks after, at the same court."""
        p, q = x['p'], y['p']
        if not (p and q and p[3] == 'x' and q[3] == 'x') or x['dev'] or y['dev'] or x['f'] != y['f'] or x['o'] != y['o']:
            return False
        # The same day: both say it and agree; or one says it and the other (a post with no date) came out that day or
        # the next; or neither says it, both came out within a day, and one more detail must agree.
        need = 1
        if x['stated'] and y['stated']:
            if x['day'] != y['day']:
                return False
        elif x['stated'] or y['stated']:
            s_, u_ = (x, y) if x['stated'] else (y, x)
            if not 0 <= u_['pub'] - s_['day'] <= 1:
                return False
        elif abs(x['pub'] - y['pub']) <= 1:
            need = 2
        else:
            return False
        if not ((len(p) > 4 and len(q) > 4 and p[4] == q[4]) or E.PL.km(p[1], p[2], q[1], q[2]) <= SPOT_KM):
            return False
        support = against = 0
        if x['h'] is not None and y['h'] is not None:
            dh = abs(x['h'] - y['h'])
            dh = min(dh, 24 - dh)
            support += dh <= 1
            against += dh > 3
        support += bool(x['role'] & y['role'])
        for a, b in zip(x['cnt'], y['cnt']):
            if a is not None and b is not None:
                support += a == b
                against += a != b
        if x['age'] is not None and y['age'] is not None:
            support += abs(x['age'] - y['age']) <= 1
            against += abs(x['age'] - y['age']) > 3
        support += bool(x['fig'] & y['fig'])
        if E.ages_differ(x['fp'], y['fp']) or E.sums_differ(x['fp'], y['fp']):
            against += 1
        if x['vn'] and y['vn'] and not E.names_meet(x['vn'], y['vn'], rare):
            against += 1
        busy = (p[7] if len(p) > 7 else '') in BUSY or (q[7] if len(q) > 7 else '') in BUSY
        return not against and support >= need + busy

    # 1. Candidates.
    order = sorted(range(n), key=lambda i: recs[i]['pub'])
    cand = {}                                    # key -> (i, j, similarity)

    def add(i, j):
        k = pair_key(ids[i], ids[j])
        x, y = recs[i], recs[j]
        # Original coverage of a restored death and a different kind of incident weeks apart need expert confirmation.
        if ((x['restored_death'] or y['restored_death']) and x['f'] != y['f'] and not (x['dev'] or y['dev'])
                and abs(x['pub'] - y['pub']) > 14 and verdicts.get(k) != 'same'):
            return
        # Two newly recovered original reports with different accident mechanisms and ages can describe separate deaths.
        if (x['cause'] and y['cause'] and x['cause'] != y['cause'] and not (x['dev'] or y['dev'])
                and x['age'] is not None and y['age'] is not None and abs(x['age'] - y['age']) > 3
                and verdicts.get(k) != 'same'):
            return
        if k not in cand:
            cand[k] = (i, j, sim(i, j))

    by_tok = {}
    for i, x in enumerate(recs):
        for nm in x['vn'] + x['an']:
            for t in nm:
                by_tok.setdefault(t, set()).add(i)
    for i, x in enumerate(recs):
        near = set()
        for nm in x['vn'] + x['an']:
            for t in nm:
                near |= by_tok.get(t, set())
        for j in near:
            if j != i and abs(recs[j]['pub'] - x['pub']) <= CASE_SPAN and (victim_link(x, recs[j]) or accused_link(x, recs[j])):
                add(i, j)
    for p, i in enumerate(order):
        x, close = recs[i], []
        for q in range(p + 1, n):
            j = order[q]
            y = recs[j]
            gap = y['pub'] - x['pub']
            if gap > DEV_SPAN:
                break
            if gap > PUB_WINDOW and not y['dev']:
                continue                          # only a later development is compared with older reports
            s = sim(i, j)
            # Same kind of crime in the same area, published within two days: always a candidate, however differently
            # worded ("sepoy injured in shooting" one day, "security man dies of gunshot" the next).
            # A later development (arrest, custody) of the same kind in the same area within 30 days: likewise.
            neighbour = (gap <= 2 or (y['dev'] and gap <= 30)) and x['f'] == y['f'] and x['a'] and x['a'] == y['a'] and s >= NEIGHBOUR
            if figure_link(x, y) or neighbour or (s >= (CANDIDATE if gap <= PUB_WINDOW else DEV_CANDIDATE)):
                close.append((s, j, figure_link(x, y) or neighbour))
        close.sort(reverse=True)
        for k, (s, j, fig) in enumerate(close):
            if k < TOP or fig:
                add(i, j)
    # The same named spot within a day: always a candidate (event_link decides whether it joins).
    spots = {}
    for i, x in enumerate(recs):
        if x['p'] and x['p'][3] == 'x' and not x['dev']:
            spots.setdefault(x['f'], []).append(i)
    for fam_ in spots.values():
        fam_.sort(key=lambda i: recs[i]['day'])
        for a_ in range(len(fam_)):
            for b_ in range(a_ + 1, len(fam_)):
                if recs[fam_[b_]]['day'] - recs[fam_[a_]]['day'] > 2:
                    break
                if event_link(recs[fam_[a_]], recs[fam_[b_]]):
                    add(fam_[a_], fam_[b_])
    recoveries = {}
    for i, x in enumerate(recs):
        if x['station'] and x['a']:
            for weight in x['weights']:
                key = x['station'], x['a'], weight
                for j in recoveries.get(key, ()):
                    if recovery_link(x, recs[j]):
                        add(i, j)
                recoveries.setdefault(key, []).append(i)
    originals = {}
    for i, x in enumerate(recs):
        if x['stated'] and x['station'] and not x['dev'] and not x['r'].get('uv'):
            originals.setdefault((x['day'], x['station'], x['f']), []).append(i)
    followup_candidates = {}
    for i, x in enumerate(recs):
        if x['dev'] and x['stated'] and x['station']:
            for j in originals.get((x['day'], x['station'], x['f']), ()):
                if recs[j]['pub'] <= x['pub']:
                    add(i, j)
                    followup_candidates[pair_key(ids[i], ids[j])] = i, j
    # Every pair the judge has already decided stays a candidate, whatever today's shortlist says: its verdict must count.
    # (A verdict outside the shortlist was silently ignored; an expert's "same" on the court attack's X post was one.)
    pos = {x: i for i, x in enumerate(ids)}
    for k in verdicts:
        a, b = k.split('|')
        if a in pos and b in pos:
            add(pos[a], pos[b])

    # 2-3. Links and never-together pairs.
    # Never together. The expert's "different" is final (hard). The fast judge's "different" is soft: it keeps reports
    # apart unless firmer evidence joins them, namely the expert's "same" or a victim named in both (papers differ on
    # details such as "knife" and "sickle"; the expert re-checks these "different"s first).
    hard, soft = {}, {}
    for k, v in verdicts.items():
        if v == 'diff' or v is False:
            a, b = k.split('|')
            d = hard if v == 'diff' else soft
            d.setdefault(a, set()).add(b)
            d.setdefault(b, set()).add(a)
    up = list(range(n))
    members = [[i] for i in range(n)]
    names = [list(x['vn']) for x in recs]
    # Independent accounts of fresh events need compatible dates even when a chain of other evidence joins them.
    fresh_days = [{x['day']} if x['stated'] and not x['dev'] and x['r'].get('stage') != 'arrest'
                  and 0 <= x['pub'] - x['day'] <= 3 else set()
                  for x in recs]
    fresh_crash_days = [days if x['c'] == 'accident' else set() for x, days in zip(recs, fresh_days)]
    first_crash_pub = [x['pub'] if x['c'] == 'accident' and not x['dev'] else None for x in recs]
    old_crash_days = [{x['day']} if x['c'] == 'accident' and x['dev'] and x['stated']
                      and x['pub'] - x['day'] > 30 else set() for x in recs]

    def find(i):
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i

    def join(i, j, firm=False):
        ri, rj = find(i), find(j)
        if ri == rj:
            return True
        if len(members[ri]) < len(members[rj]):
            ri, rj = rj, ri
        joined_days = fresh_days[ri] | fresh_days[rj]
        span = max(joined_days) - min(joined_days) if joined_days else 0
        previous_span = max((max(days) - min(days) for days in (fresh_days[ri], fresh_days[rj]) if days), default=0)
        if span > max(2, previous_span):
            x, y = recs[i], recs[j]
            same_people = (x['a'] and x['a'] == y['a'] and victim_link(x, y)
                           and E.names_meet(x['an'], y['an'], rare))
            confirmed = verdicts.get(pair_key(ids[i], ids[j])) == 'same'
            # Close date errors also occur in separate write-ups of the same incident. Require the expert's direct
            # agreement or the same locality and names on both sides of the incident, with a cap on the cluster span.
            if span > 7 or not (confirmed or same_people):
                return False
        # Keep confirmed old crashes apart from newly dated crashes. In other categories, a follow-up often describes
        # several incidents in a feud and its stored old date can describe background rather than the current case.
        joined_crashes = fresh_crash_days[ri] | fresh_crash_days[rj]
        joined_old = old_crash_days[ri] | old_crash_days[rj]
        if joined_crashes and joined_old and max(joined_crashes) - min(joined_old) > 30:
            return False
        first_crash = min((day for day in (first_crash_pub[ri], first_crash_pub[rj]) if day is not None), default=None)
        if joined_crashes and first_crash is not None and min(joined_crashes) > first_crash + 7:
            return False                         # an earlier original report cannot describe a much later crash
        inside = {ids[m] for m in members[ri]}
        diffs = sum(len(hard.get(ids[m], set()) & inside) for m in members[rj])
        if diffs:                                 # the expert said "different" for pairs across them
            if not firm:
                return False
            # The expert also joined them, or they share a victim: the stronger side, counted pair by pair, decides.
            pos = sum(1 for m in members[rj] for o in members[ri]
                      if verdicts.get(pair_key(ids[m], ids[o])) == 'same' or victim_link(recs[m], recs[o]))
            if pos <= diffs:
                return False
        if not firm:
            # The fast judge said "different" for some pairs across them: kept apart unless its own "same"s across them
            # clearly outweigh those (3 to 1). One stray "different" among 120 "same"s used to split a story covered for
            # days into separate cases (26 Nov 2026, Mandar Kiwale court attack: 119 "same" vs 3 "different").
            neg = sum(len(soft.get(ids[m], set()) & inside) for m in members[rj])
            if neg and sum(1 for m in members[rj] for o in members[ri] if E.same(verdicts.get(pair_key(ids[m], ids[o])))) < 3 * neg:
                return False
        # Both name their victims and the names differ: kept apart, unless the judge (who reads both articles in full)
        # said this very pair is the same incident. Names are read by the AI and their keys are lossy: "Kivle" and
        # "Kivale" of one man once kept a court attack in two cases against 24 "same" verdicts of the judge.
        if names[ri] and names[rj] and not E.names_meet(names[ri], names[rj], rare) \
                and not E.same(verdicts.get(pair_key(ids[i], ids[j]))):
            return False
        up[rj] = ri
        members[ri] += members[rj]
        names[ri] += names[rj]
        fresh_days[ri] = joined_days
        fresh_crash_days[ri] = joined_crashes
        first_crash_pub[ri] = first_crash
        old_crash_days[ri] = joined_old
        return True

    strong, recovered, weak = [], [], []
    for k, (i, j, s) in cand.items():
        x, y = recs[i], recs[j]
        v = verdicts.get(k)
        ev = v != 'diff' and event_link(x, y)
        if v is False and not victim_link(x, y) and not ev:
            continue                              # the fast judge said "different" for this very pair
        recovery = v != 'diff' and recovery_link(x, y)
        if E.same(v) or victim_link(x, y) or accused_link(x, y) or figure_link(x, y) or ev:
            strong.append((2 if (v == 'same' or victim_link(x, y) or ev) else 1, s, i, j))
        elif recovery:
            recovered.append((2, s, i, j))
        elif k not in verdicts and s >= PROVISIONAL and x['f'] == y['f'] and abs(x['pub'] - y['pub']) <= 3 \
                and not E.ages_differ(x['fp'], y['fp']) and not E.sums_differ(x['fp'], y['fp']):
            weak.append((0, s, i, j))
    # Form the original case from the established links before its recovery update is attached. This keeps the update's
    # indirect fast-judge votes from blocking the original reports from joining each other.
    for f, _, i, j in sorted(strong, reverse=True) + sorted(recovered, reverse=True) + sorted(weak, reverse=True):
        join(i, j, firm=f == 2)               # firm: the expert's "same" or a shared victim; joined first

    # 4. Each case checked against its centre: the report with the most firm links inside the case.
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    firm = {}

    def is_firm(i, j):
        k = pair_key(ids[i], ids[j])
        return E.same(verdicts.get(k)) or victim_link(recs[i], recs[j]) or figure_link(recs[i], recs[j]) \
            or (verdicts.get(k) != 'diff' and event_link(recs[i], recs[j])) \
            or (verdicts.get(k) not in (False, 'diff') and recovery_link(recs[i], recs[j]))

    checks = []
    for g in groups.values():
        if len(g) < 2:
            continue
        for i in g:
            firm[i] = sum(1 for j in g if j != i and is_firm(i, j))
        centre = max(g, key=lambda i: (firm[i], not recs[i]['dev'], -recs[i]['pub']))
        for i in g:
            if i != centre and not is_firm(i, centre):
                k = pair_key(ids[i], ids[centre])
                if k not in verdicts:
                    checks.append((k, recs[i]['r'], recs[centre]['r']))

    # A case that may be a repeat of another (a pair the judge has not decided yet) is held as "being checked" and not
    # counted until the judge decides: the newer side of each open pair, among reports of the last 7 days. Without this
    # the same story from a second source (an outlet's post on X, a follow-up) was counted twice until judged.
    # The side held is the newcomer: the smaller case (on equal size, the one that began later), never an established
    # case it may repeat (a 58-report court case was once held because one of its reports had an open pair).
    newest = max((x['pub'] for x in recs), default=0)
    start, size = {}, Counter()
    for x in range(n):
        r = find(x)
        start[r] = min(start.get(r, 10 ** 9), recs[x]['pub'])
        size[r] += 1
    restored_groups = {root for root, group in groups.items() if all(recs[i]['restored_death'] for i in group)}
    established_groups = {root for root, group in groups.items()
                          if any(not recs[i]['restored_death'] and not recs[i]['r'].get('uv')
                                 and recs[i]['pub'] < newest - 7 for i in group)}
    held = set()
    trace_ids = set(os.environ.get('V4_TRACE_HELD_CASES', '').split())

    def trace_hold(root, reason, pair):
        if trace_ids:
            for case_id in sorted(trace_ids.intersection(ids[m] for m in groups[root])):
                print(f'::notice title=E5 hold {case_id}::{reason}; {pair}', file=sys.stderr)

    for k, (i, j, s) in cand.items():
        ri, rj = find(i), find(j)
        if k in followup_candidates:
            continue                             # never hold a known original just because a follow-up might match it
        if k not in verdicts and ri != rj:
            # A restored report alone should not suspend either of two established cases. Keep the comparison queued.
            if (recs[i]['restored_death'] or recs[j]['restored_death']) and ri in established_groups and rj in established_groups:
                continue
            gated = recs[i]['r'].get('tg') or recs[j]['r'].get('tg')   # let in by the AI gate (also months back)
            if gated or max(recs[i]['pub'], recs[j]['pub']) >= newest - 7:
                # The smaller side is held (on equal size, the later one). An established story (5 reports or more) is
                # never held by an undecided pair: on 26 Nov 2026 the 137-report Kiwale court attack went to "being
                # checked" because it began after an older court story it had an open pair with.
                side = min((ri, rj), key=lambda root: (root not in restored_groups, size[root], -start[root]))
                if size[side] < 5:
                    held.add(side)
                    trace_hold(side, 'awaiting duplicate decision', k)
    # Judged "same" by the fast judge, yet left in two cases (another pair across them was judged "different"): the verdicts
    # conflict. These go to the expert first (llm.audit_judges, CONFLICTS): the pair itself and the "different"s across the
    # two cases. The expert's word is final, so the conflict is settled for good on its next runs.
    global CONFLICTS
    CONFLICTS = []
    for k, v in verdicts.items():
        a, b = k.split('|')
        if v is True and a in pos and b in pos and find(pos[a]) != find(pos[b]):
            A, B = groups[find(pos[a])], {ids[m] for m in groups[find(pos[b])]}
            CONFLICTS.append(k)
            CONFLICTS.extend(pair_key(ids[m], o) for m in A for o in soft.get(ids[m], set()) & B)
    # A fast rejection of a specific possible follow-up duplicate goes to the existing expert audit.
    CONFLICTS.extend(k for k, (i, j) in followup_candidates.items()
                     if verdicts.get(k) is False and find(i) != find(j)
                     and all(recs[m]['dev'] for m in groups[find(i)]))
    CONFLICTS = list(dict.fromkeys(CONFLICTS))
    # Contradicting verdicts (A=B, B=C, A!=C) leave one incident in several cases. Until it is settled, the newer, smaller
    # side is held as "being checked" (as for an open pair), so the same crash is not counted and listed twice; and the
    # reports of the cases involved go together to one judge, who sorts them all in a single look (llm.judge_clusters).
    global CLUSTERS
    joined = {}
    for k, v in verdicts.items():
        a, b = k.split('|')
        if E.same(v) and a in pos and b in pos and find(pos[a]) != find(pos[b]):
            ra, rb = find(pos[a]), find(pos[b])
            if max(recs[pos[a]]['pub'], recs[pos[b]]['pub']) >= newest - 7:
                side = ra if (size[ra], -start[ra]) < (size[rb], -start[rb]) else rb
                if size[side] < 5:
                    held.add(side)
                    trace_hold(side, 'conflicting duplicate decisions', k)
            ga, gb = joined.get(ra, {ra}), joined.get(rb, {rb})
            if ga is not gb:
                ga |= gb
                for r_ in ga:
                    joined[r_] = ga
    CLUSTERS = []
    for g in {id(v): v for v in joined.values()}.values():
        members_ = [ids[m] for r_ in g for m in groups[r_]]
        if len(members_) <= CLUSTER_MAX:
            CLUSTERS.append(sorted(members_))
    CLUSTERS.sort(key=lambda c: max(recs[pos[x]]['pub'] for x in c), reverse=True)
    pending_followups = {find(i) for key, (i, j) in followup_candidates.items()
                         if verdicts.get(key) != 'diff' and find(i) != find(j)}
    events = []
    for root, g in groups.items():
        e = _case([recs[i] for i in g])
        if e.get('uv'):
            trace_hold(root, 'all reports awaiting reading decisions', '')
        if root in pending_followups and all(recs[i]['dev'] for i in g):
            e['orphan'] = True                    # a dated follow-up with a plausible original is not a second count
        if root in held:
            e['uv'] = 1
        events.append(e)
    # Connected incidents: a connection a report names (e.g. "revenge for the murder of X a year ago") is tied to the case
    # whose victims (or accused) are the people it names and that came first; both cases show the link. A connection to
    # an incident before our records stays on the case as a description only.
    keys = []
    for e in events:
        vn, an = [], []
        for r in e['reports']:
            L = E.best_reading(r) or {}
            vn += L.get('vn') or []
            an += L.get('an') or []
        keys.append((vn, an))
    for n_, e in enumerate(events):
        for rl in e.get('rel') or []:
            for m_, o in enumerate(events):
                if m_ == n_ or o.get('orphan') or o['d'] > e['d']:
                    continue
                if (rl.get('vn') and E.names_meet(rl['vn'], keys[m_][0], rare)) or \
                        (rl.get('an') and E.names_meet(rl['an'], keys[m_][1] + keys[m_][0], rare) and rl.get('r') == 'same_accused'):
                    rl['to'] = o['id']
                    o.setdefault('by', []).append(dict(fr=e['id'], r=rl.get('r')))
                    break
    open_ = [(s, k, recs[i]['r'], recs[j]['r']) for k, (i, j, s) in cand.items()
             if k not in verdicts and (find(i) != find(j) or not is_firm(i, j))]
    open_.sort(key=lambda t: (max(t[2]['d'], t[3]['d'])[:10], t[0]), reverse=True)
    # Asked first: the open pairs that hold a case back (two cases, last 7 days): each is a possible double count, and the
    # held case is not counted until the judge answers. Then the checks of cases already shown, then the rest.
    urgent = [(k, recs[i]['r'], recs[j]['r']) for k, (i, j, s) in sorted(cand.items(), key=lambda kv: max(recs[kv[1][0]]['pub'], recs[kv[1][1]]['pub']), reverse=True)
              if k not in verdicts and find(i) != find(j)
              and (max(recs[i]['pub'], recs[j]['pub']) >= newest - 7 or recs[i]['r'].get('tg') or recs[j]['r'].get('tg'))]
    seen = {k for k, _, _ in urgent}
    rest = [c for c in checks if c[0] not in seen]
    seen |= {k for k, _, _ in rest}
    return events, urgent + rest + [(k, a, b) for _, k, a, b in open_ if k not in seen]


def corroborated_arrest_day(xs):
    """Use an older incident date only for agreement across arrest reports."""
    from urllib.parse import urlsplit
    if len(xs) < 2 or any(x['dev'] or x['stated'] for x in xs):
        return None
    news = {'ie', 'ht', 'toi', 'ptm', 'pkn', 'ppl', 'pcl', 'fpj', 'tv9', 'abp', 'prb', 'lks', 'pud', 'lkm', 'skl'}
    hosts = {f['id']: urlsplit(f['url']).hostname for f in E.FEEDS if f['id'] in news}
    days, sources = set(), set()
    for x in xs:
        row = x.get('r') or {}
        if row.get('stage') != 'arrest' or row.get('uv') or row.get('nx'):
            return None
        form = E.verdict(row)
        if (not isinstance(form, dict) or form.get('ok') is not True or form.get('ro')
                or form.get('dc') is not True or not E.valid_day(form.get('dt'))
                or E.story_stage(row.get('t') or '', form) != 'arrest'):
            return None
        days.add(E.valid_day(form['dt']))
        for field in ('L', 'L2', 'X'):
            other = row.get(field)
            if isinstance(other, dict) and other.get('ok') is True and E.valid_day(other.get('dt')):
                days.add(E.valid_day(other['dt']))
        try:
            link = urlsplit(row.get('u') or '')
        except ValueError:
            return None
        title = ' '.join((row.get('t') or '').casefold().split())
        if title and link.scheme == 'https' and link.netloc == hosts.get(row.get('s')) and link.path.strip('/'):
            sources.add((link.netloc, title))
    if len(days) != 1 or len({host for host, _ in sources}) < 2 or len({t for _, t in sources}) < 2:
        return None
    day = (date.fromisoformat(next(iter(days))) - date(1970, 1, 1)).days
    return day if COVER_FROM <= day < min(x['pub'] for x in xs) - 60 else None


def case_day(xs, new):
    """Prefer original reporting, then compatible follow-up evidence, then a publication fallback."""
    first_pub = min(x['pub'] for x in xs)
    stated = Counter(x['day'] for x in new if x['stated'] and first_pub - 60 <= x['day'] <= first_pub)
    if not stated:
        # A follow-up-only case may reach back years. In a mixed case, a distant background date must not
        # replace the original event's date just because its initial reports do not give an exact day.
        stated = Counter(x['day'] for x in xs if x['dev'] and x['stated'] and x['day'] <= first_pub
                         and (not new or x['day'] >= first_pub - 60))
    if stated:
        best = max(stated.values())
        return min(day for day, votes in stated.items() if votes == best), True
    older = corroborated_arrest_day(xs)
    if older is not None:
        return older, True
    return min(x['pub'] for x in (new or xs)), False


def _case(xs):
    reports = sorted((x['r'] for x in xs), key=lambda r: r['d'], reverse=True)
    new = [x for x in xs if not x['dev']]
    base = new or xs
    # Type: the one most reports give (new-incident reports count double); ties go to the gravest.
    votes = Counter()
    offline_votes = 0
    for x in xs:
        weight = 1 if x['dev'] else 2
        category = 'cyber' if x['c'] in E.FRAUD_CATEGORIES else 'kidnap' if x['c'] == 'missing_person' else x['c']
        votes[category] += weight
        if x['c'] == 'fraud':
            offline_votes += weight
    top = max(votes.values())
    c = min((k for k, v in votes.items() if v == top), key=E.SEVERITY.index)
    if c == 'cyber':
        channels = {x['fraud_channel'] for x in xs}
        if 'cyber' not in channels and ('fraud' in channels or offline_votes * 2 > votes['cyber']):
            c = 'fraud'
    if c == 'kidnap' and any(x['c'] == 'missing_person' for x in xs) and not any(x['abduction'] for x in xs):
        c = 'missing_person'
    # Death or injury: only when at least a third of the reports that state an outcome say so (one misread report
    # cannot make a death); an attack whose victim died later becomes a murder the same way.
    c, o = outcome_from_reports(c, reports)
    if (c == 'violence' or c in E.DISAPPEARANCE_CATEGORIES) and o == 'fatal' and any(x['c'] == 'murder' for x in xs):
        c = 'murder'
    areas = Counter(x['a'] for x in base if x['a']) or Counter(x['a'] for x in xs if x['a'])
    a = areas.most_common(1)[0][0] if areas else None
    day, sure = case_day(xs, new)
    lead = next((x for x in sorted(new, key=lambda x: x['r']['d']) if x['r'].get('b')), None)
    # Place: the finest any report gives, then the one most reports name. A report filed under a neighbouring area
    # counts when its place lies inside this case's area ("a lodge in Kondhwa" and "a lodge in Mohammadwadi").
    spots = [r['p'] for r in reports if r.get('p') and (r.get('a') == a or E.PL.in_area(r['p'], a))]
    # A court-only case, verdict, multi-case bust or round-up does not establish a new incident. Other developments
    # can establish one if they give a certain crime date within coverage and the original report never reached us.
    only_followups = all(r.get('stage') in E.FOLLOWUP_ONLY for r in reports)
    orphan = only_followups or (not new and not (sure and day >= COVER_FROM))
    e = dict(c=c, a=a, d=E.day_str(day) + 'T06:30:00.000Z', last=reports[0]['d'], stated=sure,
             orphan=orphan, h=lead['r'].get('h') if lead else None, b=lead['r'].get('b') if lead else None,
             o=o, p=E.PL.choose_p(spots), reports=reports)
    if all(r.get('uv') for r in reports):
        e['uv'] = 1
    # A stable name for the case (its first report), so other cases and the knowledge graph can point at it.
    e['id'] = min(reports, key=lambda r: (r['d'], r['id']))['id']
    # Separate incidents its reports say it is connected to (revenge for, retaliation, same feud, same accused, sequel).
    rel = []
    for x in xs:
        for rl in (E.best_reading(x['r']) or {}).get('rel') or []:
            if not any(rl.get('r') == o.get('r') and (rl.get('cl') or '')[:24] == (o.get('cl') or '')[:24] for o in rel):
                rel.append(dict(rl))
    if rel:
        e['rel'] = rel[:3]
    return e
