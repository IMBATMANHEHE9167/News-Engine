"""One de-identified news report, checked through the current reading form."""
import json
import os
import tempfile
from pathlib import Path
from urllib.request import Request, build_opener

import llm
from v4_provider_check import NoRedirect
from v4_provider_pilot import GEMINI_MODEL, gemini_spare

# Indian Express, May 24 2024, article 9348350. Paraphrased without identities.
record = {'id': 'form-probe-9348350', 'd': '2024-05-24T08:19:00Z',
          't': 'One dead and three injured after a car falls into a canal in Pune district'}
body = ('A car fell into a canal in Pune district. One person died and three people were injured. '
        'An FIR concerning this incident was filed at the Uruli Kanchan police station. '
        'The report identifies this station as part of Pune Rural police.')


ROLE_ID = '1nlm0wg'
ROLE_TEXT = ('In Pune, police arrested a private company employee accused, as reported, of trying '
             'to strangle his wife at her home during a dispute over their divorce. '
             'She is a police officer and raised the alarm. The couple have children.')


def role_room(headers, age_seconds, *, free_confirmed, collector_idle, observation_idle):
    """One full-form test only, between observations. Hold six four-call cohorts."""
    if not all(flag is True for flag in (free_confirmed, collector_idle, observation_idle)):
        return False
    if type(age_seconds) is not int or not 600 <= age_seconds <= 3600:
        return False
    if not isinstance(headers, dict):
        return False
    names = ('limit-requests', 'remaining-requests', 'limit-tokens')
    if any(type(headers.get(k)) is not int for k in names):
        return False
    cap, left, tokens = (headers[k] for k in names)
    # The previous minute's token balance is stale. Check the ceiling separately.
    return (0 < left <= cap and left - 24 - 1 >= (cap + 4) // 5
            and tokens >= 8000)


def role_headers(message):
    import re
    if not message.startswith('openai/gpt-oss-20b, 6 structurally valid report readings'):
        return {}
    headers = {}
    for name in ('limit-requests', 'remaining-requests', 'limit-tokens'):
        matches = re.findall(r'(?:^|[;,] )' + name + r'=([^,; ]+)', message)
        if len(matches) != 1 or not re.fullmatch('[0-9]{1,9}', matches[0]):
            return {}
        headers[name] = int(matches[0])
    return headers


def trial_room(message, age, prior_calls, **gates):
    """Deduct all extra requests since the observation, regardless of trial type."""
    headers = role_headers(message)
    if not headers or type(prior_calls) is not int or prior_calls < 0:
        return False
    if headers['remaining-requests'] > headers['limit-requests']:
        return False
    headers['remaining-requests'] -= prior_calls
    return role_room(headers, age, **gates)


def role_trial(message, age, *, prior_calls=None, **gates):
    if not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    reading = groq_form(dict(id=ROLE_ID, t='Arrest after alleged domestic attack in Pune'), ROLE_TEXT)
    return role_score(reading, GROQ_MODEL)


RELATION_GUIDE = (
    'For offender_relationship select partner_or_ex for a current or former spouse or romantic '
    'partner, including a separated spouse. Use family for other relatives. Identify only the '
    'relationship between the accused and the victim. A witness or complainant may be someone '
    'else. If the relationship is unstated, use not_stated.')


MARATHI_GUIDE = (
    ' आरोपीचे पीडित व्यक्तीशी असलेले नाते ओळखा. पती, पत्नी, माजी जोडीदार किंवा विभक्त '
    'जोडीदार यासाठी partner_or_ex निवडा. इतर नातेवाईकांसाठी family निवडा. '
    'फक्त तक्रारदाराचे नाते दिले असल्यास आरोपीचे नाते गृहीत धरू नका.')


def relation_trial(message, age, *, bilingual=False, readable=True, prior_calls=None, **gates):
    if not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    samples = {
        'a': ('A woman reported that her estranged husband threatened her.', 'partner_or_ex'),
        'b': ('The man was accused of assaulting his adult brother.', 'family'),
        'c': ('Her husband reported the attack. No relationship to the attacker was given.', 'not_stated'),
        'd': ('महिलेने माजी पतीविरुद्ध धमकीची तक्रार दिली.', 'partner_or_ex'),
        'e': ('महिलेने तिच्या भावाविरुद्ध तक्रार केली.', 'family'),
        'f': ('महिलेच्या पतीने तक्रार केली. हल्लेखोराचे नाते नमूद नाही.', 'not_stated'),
    }
    if bilingual:
        samples.update({
            'g': ('व्यक्तीने आपल्या बहिणीविरुद्ध धमकीची तक्रार नोंदवली.', 'family'),
            'h': ('हल्ल्याची माहिती जखमी व्यक्तीच्या पत्नीने पोलिसांना दिली.', 'not_stated'),
            'i': ('एका पुरुषाने त्याच्या पत्नीवर मारहाणीचा आरोप केला.', 'partner_or_ex'),
        })
    choices = llm.COMMON_CHOICES['offender_relationship'] + ['not_stated']
    schema = dict(type='object', additionalProperties=False, required=list(samples),
                  properties={k: dict(type='string', enum=choices) for k in samples})
    result = groq_form({'id': 'synthetic-relations'}, json.dumps({k: v[0] for k, v in samples.items()},
                       ensure_ascii=False), strict=True, schema=schema, readable=readable,
                       instructions=RELATION_GUIDE + (MARATHI_GUIDE if bilingual else '') +
                       ' Return one choice for each independent lettered report.')
    if not isinstance(result, dict) or result.keys() != samples.keys() or any(v not in choices for v in result.values()):
        raise ValueError('Invalid relationship trial')
    return {k: result[k] == v[1] for k, v in samples.items()}


MARATHI_ID = 'synthetic-mr-01'


def marathi_trial(message, age, *, prior_calls=None, **gates):
    if not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    report = dict(id=MARATHI_ID, t='पुण्यात पत्नीला मारहाण केल्याच्या आरोपावरून पतीला अटक')
    text = ('पुण्यात घरगुती वादातून पतीने पत्नीला राहत्या घरी मारहाण केल्याचा आरोप आहे. '
            'पोलिसांनी पतीला अटक केली. पत्नी पोलीस अधिकारी असून पती खासगी कंपनीत काम करतो.')
    return role_score(groq_form(report, text), GROQ_MODEL, expected_id=MARATHI_ID)


def omitted(form, key, *, scoped=False):
    """Only a missing optional field or schema-compatible omission earns credit."""
    schema = llm.ITEM['properties'][key]
    detail = scoped and key in llm.CATEGORY_FIELDS.get(form.get('type'), {})
    if key not in form:
        return not detail and key not in llm.ITEM['required']
    value = form[key]
    return ((value is None and (schema.get('nullable') is True or (detail and key != 'vehicle_classes')))
            or (value == 'not_stated' and 'not_stated' in schema.get('enum', []))
            or (value == [] and schema['type'] == 'ARRAY'))


def role_score(form, model, *, expected_id=ROLE_ID):
    """Score the pre-recorded paraphrase key without logging any free text."""
    if form.get('id') != expected_id or form.get('kind') not in llm.KINDS:
        raise ValueError('Unmatched role test form')
    actions = form.get('police_action')
    if (not isinstance(actions, list) or any(a not in llm.ACTIONS for a in actions)
            or type(form.get('minor_involved')) is not bool):
        raise ValueError('Incomplete role test form')
    saved = llm.compact(form, model)
    facts = saved.get('facts', {})
    role = form.get('offender_public_role')
    role_result = ('omitted' if omitted(form, 'offender_public_role') else
                   'correct' if role == 'neither' else
                   'reversed' if role == 'police_officer' else 'unsupported')
    expected = dict(category=saved['ok'] and saved['c'] == 'women',
                    arrest='arrest' in saved.get('act', []),
                    relationship=facts.get('offender_relationship') == 'partner_or_ex',
                    motive=facts.get('reported_motive') == 'domestic_dispute',
                    venue=facts.get('venue_type') == 'home')
    absent = dict(no_death=form.get('outcome') in ('injured', 'none', 'unknown'),
                  no_child_role=not form['minor_involved'] and omitted(form, 'minor_roles'),
                  no_solved_count=omitted(form, 'cases_solved'),
                  no_item_count=omitted(form, 'items_recovered'))
    raw = form.get('offender_relationship')
    if omitted(form, 'offender_relationship'):
        relationship = 'omitted'
    elif raw not in llm.COMMON_CHOICES['offender_relationship']:
        relationship = 'invalid'
    elif facts.get('offender_relationship') != raw:
        relationship = 'not_retained'
    elif raw in ('partner_or_ex', 'family'):
        relationship = raw
    else:
        relationship = 'other_choice'
    return dict(expected=expected, absent=absent, role=role_result, relationship=relationship)


BLIND_ID = '1i9x5r6'
BLIND_URL = ('https://www.hindustantimes.com/cities/pune-news/'
             'student-killed-two-friends-injured-after-speeding-bike-hits-speedbreaker-101779908336112.html')


PROPERTY_ID = '178lqfv'
PROPERTY_URL = ('https://www.hindustantimes.com/cities/pune-news/'
                'employee-booked-for-7-8-lakh-computer-theft-101785953271014.html')


def property_trial(message, age, *, source, prior_calls, **gates):
    """Read one de-identified paraphrase only after a fresh source and budget check."""
    if (not isinstance(source, dict) or source.get('id') != PROPERTY_ID
            or source.get('u') != PROPERTY_URL or source.get('independent') is not True
            or source.get('live_waiting') is not False or source.get('current') is not True):
        return {'deferred': True}
    if not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    report = dict(id=PROPERTY_ID, t='Pune office employee booked over missing computers')
    text = ('Following a complaint, Kharadi police registered a theft case. A technical employee '
            'is accused, as reported, of taking 31 computer systems valued at Rs 780580 from '
            'the company office in Pune in the early hours of June 11.')
    return property_score(groq_form(report, text), GROQ_MODEL)


def property_score(form, model):
    """Check the pre-scored office report without reporting free text or names."""
    if form.get('id') != PROPERTY_ID or form.get('kind') not in llm.KINDS:
        raise ValueError('Unmatched property form')
    actions = form.get('police_action')
    if not isinstance(actions, list) or any(a not in llm.ACTIONS for a in actions):
        raise ValueError('Invalid property actions')
    saved = llm.compact(form, model)
    station = saved.get('ps')
    fields = ('cases_solved', 'items_recovered', 'home_occupied', 'reported_absence_reason',
              'entry_method', 'cctv_evidence', 'home_altar_valuables', 'farm_theft_near_water')
    return dict(theft=saved['ok'] and saved['c'] == 'theft',
                registered='fir_registered' in actions, no_arrest='arrest' not in actions,
                station=isinstance(station, str) and ' '.join(station.casefold().split()) in
                ('kharadi', 'kharadi police station', 'खराडी', 'खराडी पोलीस ठाणे'),
                absent={key: omitted(form, key) for key in fields})


ALANDI_ID = 'b7a5gh'
ALANDI_URL = ('https://marathi.abplive.com/crime/pune-crime-news-young-man-attack-with-sickle-'
              'by-two-men-in-daylight-in-alandi-nagar-parishad-cctv-footage-1445248')
ALANDI_TEXT = ('१३ नोव्हेंबर २०२६ रोजी सकाळी सुमारे साडेदहा वाजता आळंदीत दोन जणांनी '
               'एका व्यक्तीवर कोयत्याने हल्ला केला. आळंदी पोलिसांचा तपास सुरू आहे. '
               'हल्ल्याचे कारण स्पष्ट झालेले नाही.')


def alandi_trial(message, age, *, eligible, prior_calls, **gates):
    """One de-identified sample, only while the reviewed snapshot and allowance are current."""
    if eligible is not True or not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    report = dict(id=ALANDI_ID, t='आळंदीत हल्ला झाल्याची नोंद')
    form = groq_form(report, ALANDI_TEXT)
    return dict(scores=alandi_score(form, GROQ_MODEL), diagnostics=alandi_diagnostics(form))


def field_result(form, field, expected):
    """Compare a raw answer with a manual key. Never infer facts from a missing value."""
    from v4_archive import matches_schema
    if field not in form:
        if field in llm.ITEM['required']:
            return 'invalid'
        missing = True
    else:
        value = form[field]
        if not matches_schema(value, llm.ITEM['properties'][field]):
            return 'invalid'
        if field == 'offenders' and value is not None and value < 0:
            return 'invalid'
        missing = value is None or value in ('unknown', 'not_stated')
    if missing:
        return 'omitted' if expected is None else 'missed'
    if expected is None:
        return 'unsupported'
    return 'matched' if type(value) is type(expected) and value == expected else 'different'


def alandi_diagnostics(form):
    if form.get('id') != ALANDI_ID:
        raise ValueError('Unmatched Marathi form')
    return {k:field_result(form, k, expected) for k, expected in
            [('part_of_day','morning'), ('offenders',2), ('registering_force',None),
             ('reported_motive',None)]}


def alandi_score(form, model):
    """Separate the original weapon answer from the existing headline and body correction."""
    import engine
    if form.get('id') != ALANDI_ID or form.get('kind') not in llm.KINDS:
        raise ValueError('Unmatched Marathi form')
    actions = form.get('police_action')
    if not isinstance(actions, list) or any(a not in llm.ACTIONS for a in actions):
        raise ValueError('Invalid actions')
    if form.get('weapon') not in llm.WEAPONS or form.get('outcome') not in llm.ITEM['properties']['outcome']['enum']:
        raise ValueError('Missing weapon or outcome')
    corrected = engine.reported_weapon('', form['weapon'], ALANDI_TEXT)
    stored = llm.compact(dict(form, weapon=corrected), model)
    return dict(category=stored['ok'] and stored['c'] == 'violence',
                morning=stored.get('pd') == 'morning',
                day=stored.get('dt') == '2026-11-13' and stored.get('dc') is True,
                offenders=type(stored.get('n')) is int and stored['n'] == 2,
                weapon_raw=form['weapon'] == 'koyta', weapon_corrected=stored.get('w') == 'koyta',
                no_arrest='arrest' not in actions, outcome_unknown=form['outcome'] == 'unknown',
                no_force=omitted(form, 'registering_force'), no_motive=omitted(form, 'reported_motive'))


TEMPLE_ID = '18bdpq9'
TEMPLE_URL = ('https://www.hindustantimes.com/cities/pune-news/'
              'servant-held-for-allegedly-stealing-money-from-temple-donation-box-101779560637568.html')
TEMPLE_ABSENT = ('registering_force', 'cases_solved', 'items_recovered', 'alcohol_involved',
                 'entry_method', 'entry_period', 'home_occupied', 'reported_absence_reason',
                 'home_altar_valuables', 'farm_theft_near_water')


def temple_trial(message, age, *, eligible, prior_calls, **gates):
    """One fixed paraphrase only. No article text, identities or model answers in the log."""
    if eligible is not True or not trial_room(message, age, prior_calls, **gates):
        return {'deferred': True}
    report = dict(id=TEMPLE_ID, t='Temple worker arrested over missing donations in Alandi')
    body = ('Temple staff noticed a donation shortfall of about Rs 15000 during checks involving '
            'camera surveillance. Management complained at Alandi police station. An employee '
            'accused, as reported, of taking cash from the collection box was arrested on Friday.')
    return temple_score(groq_form(report, body), GROQ_MODEL, body)


def temple_score(form, model, body, *, scoped=False):
    """Use the pre-recorded article key. Score unsupported values before and after filtering."""
    from v4_archive import archive_view
    if form.get('id') != TEMPLE_ID or form.get('kind') not in llm.KINDS:
        raise ValueError('Unmatched temple report')
    actions = form.get('police_action')
    if not isinstance(actions, list) or any(a not in llm.ACTIONS for a in actions):
        raise ValueError('Invalid temple actions')
    saved = archive_view(llm.compact(form, model), body)
    def station(value):
        return isinstance(value, str) and ' '.join(value.casefold().split()) in (
            'alandi', 'alandi police station', 'आळंदी', 'आळंदी पोलीस ठाणे')
    return dict(raw=dict(theft=form.get('type') == 'theft' and form['kind'] != 'not_incident',
                         arrest='arrest' in actions, station=station(form.get('police_station')),
                         date=form.get('incident_date') == '' and form.get('incident_date_certain') is False),
                retained=dict(theft=saved['ok'] and saved['c'] == 'theft',
                              arrest='arrest' in saved.get('act', ()), station=station(saved.get('ps')),
                              date=not saved.get('dt') and not saved.get('dc')),
                raw_absent={k:omitted(form, k, scoped=scoped) for k in TEMPLE_ABSENT},
                filtered_absent={k:k not in saved['facts'] for k in TEMPLE_ABSENT})


GAHUNJE_ID = '1lxdy9'
EMAIL_ID = '1ncafel'
DECEMBER_KEYS = {
    GAHUNJE_ID: ('https://www.hindustantimes.com/cities/pune-news/elderly-man-assaulted-in-upscale-building-in-gahunje-101779820046498.html',
                 '2026-05-27', '2026-05-24', 'Assault reported at a home in Gahunje',
                 'Four people allegedly entered a flat and assaulted a resident at about 2:45 am on Sunday. '
                 'Shirgaon police station recorded the case. The motive remains under investigation.'),
    EMAIL_ID: ('https://www.tv9marathi.com/maharashtra/an-email-threatening-to-blow-up-the-pune-court-with-bomb-has-been-received-1814059.html',
               '2026-11-26', '2026-11-26', 'पुण्यात ईमेलद्वारे धमकी',
               'कालच्या वेगळ्या घटनेनंतर आज पुण्यातील न्यायालयाला आणखी एक धमकीचा ईमेल आला. '
               'तपासणी सुरू असताना आलेला हा तिसरा ईमेल होता. परिसर रिकामा करण्यात आला.'),
}


def december_trial(key, message, age, *, verification, snapshot, prior_calls, **gates):
    """Send one fixed paraphrase only after checking both source records."""
    import re
    if (key not in DECEMBER_KEYS or not isinstance(snapshot, str)
            or not re.fullmatch('[a-f0-9]{40}', snapshot)
            or not isinstance(verification, dict) or verification.get('all_verified') is not True
            or verification.get('snapshot') != snapshot
            or any(verification.get(k) != len(DECEMBER_KEYS) for k in ('eligible','expected'))
            or llm.form_revision() != '8ef3c842a017d139'
            or not trial_room(message, age, prior_calls, **gates)):
        return {'deferred':True}
    _, publication, _, title, text = DECEMBER_KEYS[key]
    answer = groq_form(dict(id=key, d=publication, t=title), text)
    return december_score(key, answer, GROQ_MODEL)


def december_score(key, form, model):
    """Grade the pre-recorded fields only. Preserve invalid raw answers as failures."""
    from v4_archive import archive_view, matches_schema, valid_clock
    if (key not in DECEMBER_KEYS or not isinstance(form, dict) or form.get('id') != key
            or llm.form_revision() != '8ef3c842a017d139' or not matches_schema(form, llm.ITEM)):
        raise ValueError('Invalid December form or identity')
    _, _, target, _, body = DECEMBER_KEYS[key]
    saved = archive_view(llm.compact(form, model), body)
    def station(value):
        return ' '.join((value or '').casefold().split()) in (
            'shirgaon', 'shirgaon police station', 'शिरगाव', 'शिरगाव पोलीस ठाणे')
    def grade(ok, day, certain, actions, clock, category, stage, ps):
        result = dict(day=ok and day == target and certain is True,
                      no_arrest='arrest' not in actions)
        if key == GAHUNJE_ID:
            result.update(violence=ok and category == 'violence', initial=ok and stage == 'new_incident',
                          clock=clock == '02:45', station=station(ps))
        else:
            result['clock'] = 'omitted' if not clock else 'unsupported' if valid_clock(clock) else 'invalid'
        return result
    raw = grade(form['kind'] != 'not_incident', form['incident_date'], form['incident_date_certain'],
                form['police_action'], form['time'], form['type'], form.get('story_stage'), form['police_station'])
    retained = grade(saved['ok'], saved.get('dt'), saved.get('dc'), saved.get('act', []), saved.get('tm'),
                     saved.get('c'), saved.get('stage'), saved.get('ps'))
    expected = 4 if key == GAHUNJE_ID else None
    raw['offenders'] = field_result(form, 'offenders', expected)
    retained['offenders'] = field_result({'offenders':saved.get('n')}, 'offenders', expected)
    for field in (['registering_force','reported_motive'] if key == GAHUNJE_ID else ['registering_force']):
        raw[field] = field_result(form, field, None)
        retained[field] = 'unsupported' if field in saved.get('facts', {}) else 'omitted'
    return dict(raw=raw, retained=retained)


FOLLOWUP_SOURCES = {
    'amoybp': 'https://www.hindustantimes.com/cities/pune-news/police-bust-transformer-theft-gang-linked-to-48-cases-101779820167808.html',
    'v2xpzu': 'https://marathi.abplive.com/crime/pune-crime-news-youth-abducted-following-a-dispute-over-a-car-forcibly-taken-from-a-hotel-threatened-with-a-revolver-brutally-beaten-incident-in-pune-1446031',
}

REVIEW_HOLDS = {
    'text_unavailable': {'rd4tu5', 'f2mcpo', 'dcj0s0', '1bl6oi1', '3376nw', 'jnmhy8', 'phjaqg', 'syb6ze', 'orucnx', '1sfe3jd','1h5cyne'},
    'sensitive': {'19jwre3', '1v5yk15', '54ytkq', 'uubvt1', 'c8iwru', 'lqdgcv'},
}


def blind_pool(events, shortlist, excluded, *, holds=None):
    """Partition candidates by case before choosing one report per unexposed case."""
    from collections import defaultdict
    index = defaultdict(list)
    for event in events:
        members = [r['id'] for r in event['reports']]
        for key in members:
            index[key].append((event, members))
    keys = {row['id'] for row in shortlist}
    if len(keys) != len(shortlist):
        raise ValueError('Duplicate blind candidates')
    result = defaultdict(list)
    for key in sorted(keys):
        if len(index[key]) != 1:
            reason = 'ambiguous_or_missing'
        else:
            event, members = index[key][0]
            if excluded.intersection(members):
                reason = 'overlap'
            elif (holds or {}).get('sensitive', set()).intersection(members):
                reason = 'sensitive'
            elif event.get('uv') or event.get('orphan') or any(len(index[m]) != 1 for m in members):
                reason = 'held'
            elif (hold := next((reason for reason, ids in (holds or {}).items() if key in ids), None)):
                reason = hold
            elif key != min(keys.intersection(members).difference(*(holds or {}).values())):
                reason = 'same_case'
            else:
                reason = 'review'
        result[reason].append(key)
    return dict(result)


def blind_eligible(events, shortlist):
    rows = [row for row in shortlist if row['id'] == BLIND_ID]
    groups = [event for event in events if any(r['id'] == BLIND_ID for r in event['reports'])]
    return (len(rows) == 1 and rows[0].get('u') == BLIND_URL and len(groups) == 1
            and len(groups[0]['reports']) == 1 and not groups[0].get('orphan') and not groups[0].get('uv'))


BLIND_ABSENT = ('registering_force', 'ambulance_minutes', 'traffic_signal_reported', 'pedestrian_crossing_reported')


def blind_coverage():
    """Coverage of added questions with an answer key, independent of any model reply."""
    common = set(llm.COMMON_CHOICES) | set(llm.COMMON_LISTS) | set(llm.COMMON_COUNTS) | {'prior_incident_date'}
    scoped = set(llm.CATEGORY_FIELDS['accident'])
    positive = {'vehicle_classes', 'road_stretch'}
    absent = set(BLIND_ABSENT)
    if not (positive | absent) <= (common | scoped):
        raise ValueError('Blind key does not match form')
    return {scope: dict(positive=sorted(keys & positive), absent=sorted(keys & absent),
                        unscored=sorted(keys - positive - absent))
            for scope, keys in [('common', common), ('accident', scoped)]}


def keyed_article(report):
    return ((report.get('id') == BLIND_ID and report.get('u') == BLIND_URL) or
            (report.get('id') == TEMPLE_ID and report.get('u') == TEMPLE_URL))


def blind_inputs(report, body):
    """Capture the scoring boundary before dispatch without retaining article text."""
    from v4_article_probe import article_digest
    if (not keyed_article(report)
            or not isinstance(body, str) or len(body.strip()) < 120):
        raise ValueError('Invalid blind article input')
    visible = llm.reader_body(body, minimum_chars=120)
    return dict(digest=article_digest(report, body), revision=llm.form_revision(),
                sent_chars=len(visible), sent_digest=article_digest(report, visible))


def blind_gemini_score(response, report, body, *, digest, revision, sent_chars, sent_digest):
    """Score a single raw reply before the reader removes unsupported claims."""
    from v4_archive import complete_gemini_answer
    from v4_article_probe import article_digest
    if (not keyed_article(report)
            or not isinstance(body, str) or len(body.strip()) < 120
            or digest != article_digest(report, body) or revision != llm.form_revision()
            or type(sent_chars) is not int or not 120 <= sent_chars <= len(body)
            or sent_digest != article_digest(report, body[:sent_chars])):
        raise ValueError('Invalid blind article input')
    forms = complete_gemini_answer(response)
    if not forms:
        raise ValueError('Missing complete blind answer')
    visible = body[:sent_chars]
    scorer = temple_score if report['id'] == TEMPLE_ID else blind_score
    scores = scorer(forms[0], GEMINI_MODEL, (report.get('t') or '') + '\n' + visible)
    return dict(scope='full' if visible == body else 'excerpt', scores=scores)


def blind_score(form, model, text, *, scoped=False):
    """Return field checks only. Keep raw omissions separate from evidence filtering."""
    from v4_archive import archive_view
    if form.get('id') != BLIND_ID or form.get('kind') not in llm.KINDS:
        raise ValueError('Unmatched blind form')
    saved = llm.compact(form, model)
    filtered = archive_view(saved, text)
    def normalized(value):
        return ' '.join(value.casefold().split()) if isinstance(value, str) else ''
    expected = dict(category=form.get('type') == 'accident' and saved['ok'],
                    outcome=form.get('outcome') == 'fatal',
                    vehicle=form.get('vehicle_classes') == ['motorcycle_or_scooter'],
                    road=normalized(form.get('road_stretch')) == 'sus road',
                    station=normalized(form.get('police_station')) in ('baner', 'baner police station'))
    facts = filtered['facts']
    retained = dict(category=filtered.get('c') == 'accident' and filtered['ok'],
                    outcome=filtered.get('o') == 'fatal',
                    vehicle=facts.get('vehicle_classes') == ['motorcycle_or_scooter'],
                    road=normalized(facts.get('road_stretch')) == 'sus road',
                    station=normalized(filtered.get('ps')) in ('baner', 'baner police station'))
    return dict(expected=expected, retained=retained, raw_absent={k: omitted(form, k, scoped=scoped) for k in BLIND_ABSENT},
                filtered_absent={k: k not in facts for k in BLIND_ABSENT})


def verify(form, model, *, expected_id=record['id'], expected_vehicle='car', expected_force='pune_rural',
           expected_details=None, scoped=False):
    if form.get('id') != expected_id:
        raise ValueError('Returned form does not match report ID')
    saved = llm.compact(form, model)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'reading.json'
        path.write_text(json.dumps(saved), encoding='utf-8')
        loaded = json.loads(path.read_text(encoding='utf-8'))
    if (loaded != saved or not loaded['ok'] or loaded['c'] != 'accident'
            or loaded.get('facts', {}).get('registering_force') != expected_force):
        raise ValueError('Category, stated force or persistence check failed')
    facts = loaded.get('facts', {})
    expected_classes = [expected_vehicle] if isinstance(expected_vehicle, str) else list(expected_vehicle or ())
    if facts.get('vehicle_classes', []) != expected_classes:
        raw_classes = form.get('vehicle_classes')
        shape = type(raw_classes).__name__ if 'vehicle_classes' in form else 'absent'
        raise ValueError(f'Reported vehicle class mismatch: source field {shape}, '
                         f'accepted classes {facts.get("vehicle_classes", [])}')
    expected_details = expected_details or {}
    for key, expected in expected_details.items():
        if facts.get(key) != expected:
            raise ValueError(f'Incorrect accident detail: {key}')
    unstated = set(llm.CATEGORY_FIELDS['accident']) - {'vehicle_classes'} - expected_details.keys()
    if expected_force is None:
        unstated.add('registering_force')
    if not expected_classes:
        unstated.add('vehicle_classes')
    if any(not omitted(form, key, scoped=scoped) for key in unstated):
        raise ValueError('Malformed or unsupported raw accident details')
    unexpected = sorted(unstated.intersection(facts))
    if unexpected:
        raise ValueError('Unstated accident fields recorded: ' + ', '.join(unexpected))
    print(f'::notice title=Expanded form verified::{model}: {expected_id} category, force, vehicle and unstated details verified')


GROQ_MODEL = 'openai/gpt-oss-20b'


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Repeated response field')
    return result


def completed_form(result):
    choices = result.get('choices') if isinstance(result, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError('Expected one response')
    choice = choices[0]
    message = choice.get('message')
    if (choice.get('finish_reason') != 'stop' or not isinstance(message, dict)
            or message.get('refusal') or not isinstance(message.get('content'), str)):
        raise ValueError('Incomplete provider response')
    form = json.loads(message['content'], object_pairs_hook=unique_object)
    if not isinstance(form, dict):
        raise ValueError('Expected an answer object')
    return form


def groq_form(report, text, *, instructions=llm.SYSTEM, schema=llm.ITEM, strict=False, readable=True):
    model = GROQ_MODEL
    payload = {'model': model, 'temperature': 0, 'reasoning_effort': 'low', 'max_completion_tokens': 2048,
               'response_format': {'type': 'json_object'},
               'messages': [{'role': 'system', 'content': instructions + '\nReturn one JSON object. Form: '
                             + json.dumps(schema, separators=(',', ':'))},
                            {'role': 'user', 'content': json.dumps({**report, 'text': text}, ensure_ascii=not readable)}]}
    if strict:
        payload['response_format'] = {'type': 'json_schema', 'json_schema': {
            'name': 'category_reading', 'strict': True, 'schema': schema}}
    request = Request('https://api.groq.com/openai/v1/chat/completions', data=json.dumps(payload).encode(),
                      headers={'Authorization': 'Bearer ' + os.environ['GROQ_API_KEY'],
                               'Content-Type': 'application/json', 'User-Agent': 'VIDRAKSH-provider-check/1.0'})
    with build_opener(NoRedirect()).open(request, timeout=60) as response:
        result = json.load(response, object_pairs_hook=unique_object)
    return completed_form(result)


def groq_category_form(report, text):
    form = groq_form(report, text)
    if not isinstance(form, dict) or form.get('id') != report['id']:
        raise ValueError('Category reader received a mismatched initial report')
    if form.get('kind') not in llm.KINDS:
        raise ValueError('Invalid report kind')
    if form['kind'] == 'not_incident':
        return form
    if form.get('type') not in llm.TYPES:
        raise ValueError('Invalid incident category')
    fields = llm.CATEGORY_FIELDS.get(form.get('type'), {})
    if not fields:
        return form
    properties = {'id': {'type': 'string', 'enum': [report['id']]}}
    for key in fields:
        source = llm.ITEM['properties'][key]
        prop = {'type': source['type'].lower()}
        if 'enum' in source:
            prop['enum'] = source['enum']
        if 'items' in source:
            prop['items'] = {'type': 'string', 'enum': source['items']['enum']}
        properties[key] = prop if key == 'vehicle_classes' else {'anyOf': [prop, {'type': 'null'}]}
    schema = {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}
    instructions = llm.CATEGORY_INSTRUCTIONS
    if form['type'] == 'accident':
        instructions = (
            ' Read the headline and text for vehicles involved in this crash. Include vehicle nouns '
            'inside hyphenated compounds and plural phrases. Put each involved class once in vehicle_classes, '
            'regardless of the number of vehicles. Use [] when no involved class is stated. '
            'Exclude bystanders and responders. '
            'Only record crossings, signals, parking, hit and run or entry hours when explicitly stated. '
            'Use only public place names for road and junction labels.'
        )
    details = groq_form(report, text, schema=schema, strict=True,
                        instructions=f'Extract only explicitly stated facts. Your response must have '
                        f'a top-level "id" with the exact value {json.dumps(report["id"])}. '
                        'Use the field names and allowed values in the form. Return null for unstated nullable fields. '
                        'Use an array for a list even when it contains only one value. '
                        'Do not infer a road name, dates, counts or negative answers from silence.'
                        + instructions)
    if not isinstance(details, dict) or details.get('id') != report['id']:
        raise ValueError('Category details did not match the original report')
    if details.keys() != properties.keys():
        raise ValueError('Incomplete or unexpected category fields')
    for key in fields:
        value = details[key]
        prop = properties[key]
        if 'anyOf' in prop:
            if value is None:
                continue
            prop = prop['anyOf'][0]
        kind = prop['type']
        if kind == 'array':
            valid = isinstance(value, list) and all(item in prop['items']['enum'] for item in value)
        elif kind == 'integer':
            valid = type(value) is int and value >= 0
        elif kind == 'number':
            import math
            valid = (type(value) is int or (type(value) is float and math.isfinite(value))) and value > 0
        elif kind == 'boolean':
            valid = type(value) is bool
        else:
            valid = kind == 'string' and isinstance(value, str) and ('enum' not in prop or value in prop['enum'])
        if not valid:
            raise ValueError('Invalid category field value')
    merged = {**{k: v for k, v in form.items() if k not in fields},
              **{k: details[k] for k in fields}}
    # Validate against the actual storage rules before counting a complete response.
    # A missing required answer differs from a permitted null or empty list.
    retained = llm.compact(merged, GROQ_MODEL).get('facts', {})
    if any(key not in retained and not omitted(merged, key, scoped=True) for key in fields):
        raise ValueError('Category answer would be lost during storage')
    return merged


if __name__ == '__main__':
    if gemini_spare():
        verify(llm.read(os.environ['GEMINI_API_KEY'], GEMINI_MODEL, [(record, body)])[record['id']], GEMINI_MODEL)
    else:
        print('::notice title=Gemini form check::Deferred for live news')
    verify(groq_form(record, body), GROQ_MODEL)
