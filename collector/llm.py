"""The LLM layer (version 2): a language model reads each stored report's full article (Marathi or English), fills a fixed
form, and that reading DECIDES: whether the report is a real incident in Pune district, its type, whether it is a new
incident or a later development in a known case, the day the crime happened, and the facts that identify the case (the
names of victims and accused, kept only as matching keys, and a short neutral label).

Google Gemini, free tier (key in the GEMINI_API_KEY secret). Checks, so no single reading decides alone:
  1. A reader (Flash-Lite) reads every report.
  2. Where the reader and the rules disagree (incident or not, or the family of type), a SECOND reader of a different model
     reads the article on its own. Two readings that agree decide; otherwise the one the rules agree with (two of three).
  3. Only when all three differ does an expert (Flash, ~20 a day) read it.
  4. Judges: when two reports are close (same kind of crime, same area, within two days) but not certainly the same
     incident, a reader is shown both and says whether they are the same incident. Verdicts are kept (data/pairs.json).
The form is enforced by a response schema. Daily use is counted per model (resets at midnight Pacific time); on a
"limit reached" answer the model is rested until then. Progress and errors go to llmstate.json."""
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import engine as E

DATA = Path(__file__).resolve().parent.parent / 'data'
API = 'https://generativelanguage.googleapis.com/v1beta'
CFG = E.R['llm']
VERSION = CFG['version']
DEADLINE = float('inf')   # set by collect.py: no AI work starts after it, so a run always ends in time to save
TYPES = [c['id'] for c in E.CATS]
PARTS = ['morning', 'afternoon', 'evening', 'night', 'unknown']
WEAPONS = ['koyta', 'sword_or_knife', 'firearm', 'blunt_object', 'vehicle', 'fire_or_acid', 'none_or_unknown']
ACTIONS = ['arrest', 'detained', 'fir_registered', 'mcoca', 'mpda', 'externment', 'chargesheet', 'property_action', 'none']
KINDS = ['new_incident', 'development', 'not_incident']
EMPTY_TEXT = re.compile(r'\b(text|article|content|page)\b[^.]{0,30}\b(is |was )?(empty|missing|not (available|provided)|blank)\b|'
                        r'\b(empty|no|missing) (article )?(text|content)\b', re.I)
WHY = ['none', 'outside_pune_district', 'no_specific_incident', 'suicide_or_natural_death', 'animal_attack', 'other']

COMMON_CHOICES = {
    'registering_force': ['pune_city', 'pimpri_chinchwad', 'pune_rural', 'other'],
    'offender_relationship': ['stranger', 'partner_or_ex', 'family', 'neighbour', 'colleague',
                              'acquaintance', 'other'],
    'reported_motive': ['financial', 'domestic_dispute', 'personal_dispute', 'retaliation',
                        'robbery', 'political', 'other'],
    'offender_public_role': ['police_officer', 'other_public_servant', 'neither'],
    'alcohol_involved': ['yes', 'no'],
    'round_up': ['yes', 'no'],
}
COMMON_COUNTS = ('cases_solved', 'items_recovered')
REGISTRATION_FIELDS = {
    'initial_registration': ['missing_person', 'kidnap', 'robbery', 'extortion', 'other'],
    'forced_upi_transfer': 'yes_no',
    'reported_pretext': ['official_business', 'employment', 'service_or_sale', 'personal_request', 'other'],
    'spray_or_chilli_reported': 'yes_no',
}
FIRE_SITUATION_FIELDS = {
    'cylinder_change': 'yes_no', 'battery_involved': 'yes_no', 'power_cut': 'yes_no',
    'electric_vehicle_involved': 'yes_no', 'repeat_fire_site': 'yes_no',
    'premises_authorisation': ['authorised', 'unauthorised', 'under_review'],
    'hoax_channel': ['phone', 'email', 'social_media', 'messaging_app', 'letter', 'other'],
    'hoax_target_type': ['educational', 'transport', 'commercial', 'residential', 'public_office', 'other'],
}
THEFT_FIELDS = {
    'home_occupied': 'yes_no',
    'reported_absence_reason': ['travel', 'work', 'medical', 'other'],
    'entry_period': PARTS[:-1],
    'entry_method': ['forced_entry', 'unsecured_entry', 'key_used', 'other'],
    'cctv_evidence': ['investigators_used_footage', 'interference_reported', 'both'],
    'home_altar_valuables': 'yes_no',
    'farm_theft_near_water': 'yes_no',
}
CATEGORY_FIELDS = {
    'theft': THEFT_FIELDS,
    'burglary': THEFT_FIELDS,
    'cyber': {
        'first_contact_date': 'date', 'last_transfer_date': 'date', 'complaint_date': 'date',
        'called_1930': 'yes_no', 'minutes_to_1930': 'count',
        'frozen_rupees': 'count', 'refunded_rupees': 'count',
        'first_contact_channel': ['phone', 'sms', 'messaging_app', 'social_network', 'email', 'website', 'other'],
        'fraud_pretext': ['investment', 'employment', 'impersonation', 'purchase', 'credit', 'other'],
        'arrested_role': ['money_mule', 'sim_seller', 'organiser', 'other', 'multiple'],
        'retired_from_sector': ['public_service', 'armed_forces', 'banking', 'education', 'private_sector', 'other'],
    },
    'murder': {
        'body_identified_date': 'date', 'initial_death_report': ['accident', 'suicide', 'other'],
        'dowry_mentioned': 'yes_no',
    },
    'accident': {
        'hit_and_run': 'yes_no', 'parked_vehicle_involved': 'yes_no', 'ambulance_minutes': 'count',
        'inside_heavy_vehicle_entry_hours': 'yes_no',
        'pedestrian_crossing_reported': 'yes_no', 'traffic_signal_reported': 'yes_no',
        'road_stretch': 'place_label', 'nearest_crossing': 'place_label', 'nearest_traffic_signal': 'place_label',
        'vehicle_classes': ('bicycle', 'motorcycle_or_scooter', 'autorickshaw', 'car', 'van', 'bus',
                            'truck', 'tractor', 'train', 'other'),
    },
    'missing_person': {'person_returned': 'yes_no',
                       'reported_disappearance': ['missing', 'abduction_alleged', 'abduction_confirmed']},
    'women': {
        'disclosure_context': ['hospital', 'pregnancy', 'school_session', 'helpline', 'other', 'multiple'],
        'days_to_complaint': 'count', 'intimate_images_involved': 'yes_no',
        'venue_type': ['home', 'lodging', 'workplace', 'educational_setting', 'public_space', 'other'],
        'identification_taken': 'yes_no',
    },
    'violence': {'victim_had_objected': 'yes_no', 'bail_date': 'date', 'hearing_date': 'date',
                 'reported_firearm_origin': ['domestic_manufacture', 'foreign_manufacture', 'both'],
                 'firearm_misfire_reported': 'yes_no', 'second_weapon_reported': 'yes_no'},
    'intoxicants': {'drug_only_value_rupees': 'count', 'named_enforcement_drive': 'yes_no',
                    'reported_substances': ('cannabis', 'mephedrone', 'methamphetamine', 'heroin', 'cocaine',
                                            'mdma', 'lsd', 'illicit_liquor', 'tobacco_or_gutkha', 'other'),
                    'total_seized_weight_grams': 'mass',
                    'reported_source_region': 'place_label', 'reported_destination_region': 'place_label',
                    'reported_role': ['courier', 'seller', 'producer', 'user', 'other', 'multiple'],
                    'reported_legal_regime': ('ndps', 'excise_or_prohibition', 'food_safety', 'other'),
                    'reported_arresting_unit': ['local_police', 'crime_branch', 'anti_narcotics_unit', 'excise',
                                              'central_agency', 'food_safety', 'multiple', 'other']},
    'kidnap': {**REGISTRATION_FIELDS, 'person_returned': 'yes_no',
               'reported_disappearance': ['missing', 'abduction_alleged', 'abduction_confirmed']},
    'robbery': REGISTRATION_FIELDS,
    'extortion': {**REGISTRATION_FIELDS,
                  'reported_extorter_role': ['public_official', 'impersonator', 'gang_member', 'acquaintance', 'other'],
                  'reported_threat_type': ['physical_harm', 'disclosure', 'property_damage', 'official_action', 'other']},
    'fire': FIRE_SITUATION_FIELDS,
}
COMMON_LISTS = {
    'prior_incidents_between_parties': ['complaint', 'attack', 'threat'],
    'minor_roles': ['attacker', 'victim', 'hired', 'carrier'],
    'event_context': ['festival', 'procession', 'sporting_event', 'public_gathering', 'other_event'],
    'social_media_roles': ['reel', 'threat', 'deal', 'other'],
}

SYSTEM = """You read Indian news reports (Marathi or English) about Pune district, Maharashtra, for a crime-incident database.
Accuracy matters more than anything: read the whole article, answer only from it, never guess. Some sites block us, so
the text may be empty or not the article (a sign-in or cookie notice): then decide from the headline alone. A missing text
is never a reason for not_incident; a headline that reports a specific in-scope incident is enough.
For each article:
- kind:
  new_incident = the article reports a specific crime, fire or accident that happened, including the first report of
    an arrest for a recent specific crime. Accident types are listed below.
  development = the article is mainly about a later stage of one specific earlier case: arrest days or weeks later,
    custody, chargesheet, court hearing, probe details, new twist, victim's family speaking, protest over that case.
  not_incident = anything else: policy, infrastructure, buildings, statistics, crime trends, features, opinion,
    advisories, awareness drives, festivals, political statements, court rulings on general matters, natural deaths,
    suicides with no reported link to dowry or marital harassment, deaths with no clearly reported in-scope cause,
    animal attacks, and ANY incident outside Pune district
    (Pune city, Pimpri-Chinchwad and Pune rural talukas only).
- not_reason: why it is not_incident; "none" otherwise.
- story_stage: new_incident for the original event; arrest for a report centred on one arrest; arrest_multiple when the
  arrest or operation solves several distinct cases; court_or_bail for hearings, bail and court procedure; verdict for
  acquittal, conviction or sentence; round_up for separate events reported together; other_development for other follow-ups.
  A newly reported crime at a court is a new incident. Report the arrests or other action separately from when the crime happened.
  When an arrest solves multiple cases, set story_stage to "arrest_multiple" and put the explicit number of
  cases in the top-level cases_solved field as an integer, converting number words to digits. Count cases
  separately from people arrested. Leave items_recovered unset if only the value of property is known.
  When police recover a stated number of stolen objects, write that number as an integer in items_recovered.
  Multiple objects, suspects or recovery locations alone do not establish multiple cases. Use arrest for
  an arrest report unless several distinct cases are explicitly linked to the operation.
- type: murder = intentional killing (not a road death, not attempt to murder); women = rape, molestation, dowry
  harassment (including reported suicides linked to dowry or marital harassment), POCSO, stalking, domestic violence
  against women or children; kidnap when an abduction is reported; missing_person when someone is reported missing
  or left voluntarily and the article gives no evidence of abduction. A kidnapping complaint filed after a disappearance
  does not by itself establish abduction; extortion (incl. ransom, sextortion and protection money);
  bribery when a report describes an improper payment offered, requested or accepted in exchange for official action
  or misuse of an entrusted role. Impersonating an official to extract money or threatening someone for payment is not
  bribery by itself; robbery (incl. chain or mobile snatching, dacoity, armed robbery); burglary (house, shop, temple
  break-in); intoxicants (narcotics enforcement, illicit liquor or hooch including poisoning, and reported banned
  tobacco or illegal vaping products); cyber (a digital method is central to the deception, such as phishing, digital arrest or a fake
  trading app); fraud (offline cheating, document or property fraud and embezzlement). A phone call, bank transfer or
  online ad alone does not make a fraud cybercrime. Use the deception method, even if a different channel was used to
  transfer money; violence (assault, attack with weapons, attempt to
  murder, gang clash, firing without death, illegal weapons seized); theft; accident (road crashes, including a
  vehicle hitting a person, accidental drowning or electrocution, well or excavation collapse, landslide, explicitly
  accidental fall or accidental firearm discharge). A fall with unclear cause is not an accident. Fire = fire or
  explosion. For a development, use the type of the original incident. "none" only
  if not_incident.
- incident_date: the day the crime itself happened (YYYY-MM-DD), for developments too (the day of the original crime,
  e.g. "the June 22 murder"). The article's publication date is given: resolve "yesterday", "on Monday", "last week",
  Marathi dates against it. Empty if the article does not state or clearly imply it. Never the publication date by default.
- incident_date_certain: true if the day is stated or clearly implied; false if approximate.
- victims: names of the victims exactly as given, in English letters (transliterate Marathi). Empty list if unnamed.
- accused: names of the accused or suspects, in English letters. Empty list if unnamed.
- case_label: 6 to 14 words in English that identify THIS specific case so that another report of the same case would
  get almost the same label, with NO personal names: who, what, where, e.g. "realtor pushed off Lohagad Fort by fiancee
  and her lover", "trainee police sub-inspector harassed wife for dowry, threatened with pistol".
- outcome: fatal if anyone died, injured if someone was hurt and no one died, none if no one was hurt, unknown if not stated.
- place: the most specific place where it happened, as written, in English letters, e.g. "Vetal Tekdi, Kothrud" or
  "near Dange Chowk, Wakad". Empty if not stated. Never a person's home town, residence, or the court or police station
  where the case is being heard.
- locality: the neighbourhood, village or town where it happened, in English letters. Empty if not stated.
- police_station: the police station that registered the case, in English letters, without the words "police station".
- time: 24-hour HH:MM if stated, else empty. part_of_day from the article.
- weapon: use koyta for a koyta, कोयता, sickle or billhook.
- method: how it was done, at most 12 words, no names.
- victim_role: e.g. delivery worker, woman pedestrian, jeweller, senior citizen; empty if not stated.
- gang: the name of a criminal gang as the article names it (e.g. "Andekar gang"); empty if none.
- summary: one neutral English sentence, at most 30 words, with NO personal names.
- connected: other, SEPARATE incidents this one is said to be connected to (at most 2), e.g. an attack described as revenge
  for an earlier murder, a gang clash in retaliation for an earlier assault, an earlier crime by the same accused that the
  article names. Not other reports of this same incident. For each: relation (revenge = done to avenge it; retaliation =
  a counter-attack in a feud; feud = part of the same rivalry; same_accused = an earlier crime of the same accused;
  sequel = a later incident caused by it), description (6 to 14 words in English, NO personal names, e.g. "murder of a
  young man in Katraj a year earlier"), date (YYYY-MM-DD, may be approximate; empty if unknown), victims and accused of
  THAT incident (names in English letters, empty lists if unnamed). An empty list if none is mentioned."""

ITEM = {
    'type': 'OBJECT',
    'properties': {
        'id': {'type': 'STRING'},
        'kind': {'type': 'STRING', 'enum': KINDS},
        'story_stage': {'type': 'STRING', 'enum': list(E.STORY_STAGES)},
        'not_reason': {'type': 'STRING', 'enum': WHY},
        'type': {'type': 'STRING', 'enum': TYPES + ['none']},
        'incident_date': {'type': 'STRING'},
        'incident_date_certain': {'type': 'BOOLEAN'},
        'victims': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'accused': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'case_label': {'type': 'STRING'},
        'outcome': {'type': 'STRING', 'enum': ['fatal', 'injured', 'none', 'unknown']},
        'place': {'type': 'STRING'},
        'locality': {'type': 'STRING'},
        'police_station': {'type': 'STRING'},
        'time': {'type': 'STRING'},
        'part_of_day': {'type': 'STRING', 'enum': PARTS},
        'weapon': {'type': 'STRING', 'enum': WEAPONS},
        'method': {'type': 'STRING'},
        'victim_role': {'type': 'STRING'},
        'victim_age': {'type': 'INTEGER', 'nullable': True},
        'offenders': {'type': 'INTEGER', 'nullable': True},
        'minor_involved': {'type': 'BOOLEAN'},
        'gang': {'type': 'STRING'},
        'police_action': {'type': 'ARRAY', 'items': {'type': 'STRING', 'enum': ACTIONS}},
        'summary': {'type': 'STRING'},
        'connected': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
            'relation': {'type': 'STRING', 'enum': ['revenge', 'retaliation', 'feud', 'same_accused', 'sequel']},
            'description': {'type': 'STRING'}, 'date': {'type': 'STRING'},
            'victims': {'type': 'ARRAY', 'items': {'type': 'STRING'}}, 'accused': {'type': 'ARRAY', 'items': {'type': 'STRING'}}},
            'required': ['relation', 'description', 'date', 'victims', 'accused']}},
    },
    'required': ['id', 'kind', 'not_reason', 'type', 'incident_date', 'incident_date_certain', 'victims', 'accused',
                 'case_label', 'outcome', 'place', 'locality', 'police_station', 'time', 'part_of_day', 'weapon', 'method',
                 'victim_role', 'minor_involved', 'gang', 'police_action', 'summary', 'connected'],
}
SYSTEM += """
For incident reports, record the registering force only if the report identifies it. An arresting unit,
place or station name alone does not establish the force. Use the reported relationship of the accused
to the victim and the stated motive. Only record alcohol involvement or an official role when supported
by the report. Round-up means the report covers several separate incidents. Cases solved and items
recovered are counts, never currency amounts, weights or estimates. Omit unstated facts. Use zero or
an explicit negative only when reported. Use other only for a stated fact outside the listed choices.
Record prior complaints, attacks or threats only between the same parties. Give the most recent such
date in prior_incident_date if expressly dated (YYYY-MM-DD). A minor can have multiple roles; give
roles only, never identities. Record festival or other event context and social media roles only
when connected to this incident. Omit unstated lists."""
for field, choices in COMMON_CHOICES.items():
    ITEM['properties'][field] = {'type': 'STRING', 'enum': choices + ['not_stated']}
for field in COMMON_COUNTS:
    ITEM['properties'][field] = {'type': 'INTEGER', 'nullable': True}
for field, choices in COMMON_LISTS.items():
    ITEM['properties'][field] = {'type': 'ARRAY', 'items': {'type': 'STRING', 'enum': choices}}
ITEM['properties']['prior_incident_date'] = {'type': 'STRING'}
CATEGORY_INSTRUCTIONS = """
For category-specific questions include only facts explicitly reported for that category. Use YYYY-MM-DD
for an explicitly dated event. Use initial_registration only when the report identifies the original
registration before a change in classification. Do not infer retired_from_sector from age, or a
reported extorter role from the type of threat. A claimed official title is not evidence of a public post.
Use reported_pretext only for a reason given before the incident, not an investigator's account of motive.
For a disappearance, distinguish someone reported missing from an alleged or explicitly confirmed
abduction. A missing-person complaint, a later return, or the article category alone cannot establish abduction.
For theft, distinguish the time of entry from discovery. Record a reason for absence only when the
report explicitly links it to an empty home. A camera mentioned in passing does not establish CCTV evidence.
For a seizure, record only the law and the unit explicitly reported to have made the arrest. A substance name alone
does not establish which law was applied. For violence, distinguish a reported misfire from a missed shot.
For total_seized_weight_grams, convert an expressly reported total mass to grams. A weight for the sole
substance seized is also a total. Omit partial weights in a mixed seizure and never convert volume,
tablets, packets, plants, or money to mass. Record named substances independently of weight.
Do not infer premises authorisation from the fact that a fire occurred. Use inside_heavy_vehicle_entry_hours only
if the report explicitly establishes whether the permitted hours applied. Use YYYY-MM-DD
for dates. minutes_to_1930 is the reported delay between the loss and calling the Indian cyber helpline.
ambulance_minutes is the reported time between the call and the ambulance arriving. Use whole rupees
for frozen and refunded amounts separately; a reported loss is neither. Omit unknown amounts and durations.
For a disclosure record how the incident first came to light; later treatment alone does not establish
hospital disclosure. Record the reported delay to complaint in whole days. For seizures exclude vehicles,
cash and other property from the drug-only value; omit the value if only a combined total is reported.
For an accident, record whether a pedestrian crossing and a traffic signal were explicitly reported
present or absent at the crash location. Silence about either feature leaves its answer unknown.
For an accident, put every explicitly identified vehicle class into the top-level vehicle_classes
array, even if only one vehicle is involved. Use the schema's exact enum spellings.
Do not leave a stated category-specific answer only in the summary or nest it inside facts.
For intoxicants, record reported_source_region and reported_destination_region independently.
Use only a state or country explicitly reported as the shipment origin or intended destination.
Leave unstated endpoints empty. A seizure site, person's address or arrest location alone does not establish either.
Give road_stretch as the reported road or section name.
Give nearest_crossing and nearest_traffic_signal only when identified as nearest in the report.
Use short public place labels only, without personal details or commentary. Omit unknown labels.
Record a bail or hearing date only for the corresponding proceeding."""
CATEGORY_INSTRUCTIONS += (
    " For violence reports, record firearm origin only when the report explicitly describes domestic"
    " or foreign manufacture. Use both only for multiple firearms with both origins stated."
    " A brand, seizure location, or owner's nationality alone does not establish manufacture."
)
for fields in CATEGORY_FIELDS.values():
    for field, spec in fields.items():
        if spec == 'count':
            ITEM['properties'][field] = {'type': 'INTEGER', 'nullable': True}
        elif spec == 'mass':
            ITEM['properties'][field] = {'type': 'NUMBER', 'nullable': True}
        elif spec in ('date', 'place_label'):
            ITEM['properties'][field] = {'type': 'STRING'}
        elif isinstance(spec, tuple):
            ITEM['properties'][field] = {'type': 'ARRAY', 'items': {'type': 'STRING', 'enum': list(spec)}}
        else:
            choices = ['yes', 'no'] if spec == 'yes_no' else spec
            ITEM['properties'][field] = {'type': 'STRING', 'enum': choices + ['not_stated']}
SCHEMA = {'type': 'ARRAY', 'items': ITEM}
HOAX_INSTRUCTION = (' Record hoax_channel and hoax_target_type only when the article explicitly '
                    'identifies a hoax. An unconfirmed threat is insufficient. Omit unstated details.')
CATEGORY_INSTRUCTIONS += HOAX_INSTRUCTION
SYSTEM += CATEGORY_INSTRUCTIONS

JUDGE = """You compare pairs of news reports from Pune district. For each pair, decide whether both reports are about the
SAME single incident or case: the same crime event with the same victims. One may be another newspaper's version (often in
Marathi while the other is in English), or a later development of the other (arrest, custody, chargesheet, new details).
Decide on the specific facts: who the victims and accused are (their roles, ages, jobs), what exactly happened, where,
and the sums or numbers involved. The "happened" dates were read automatically and are sometimes wrong, and a report can
appear days after the crime: do not decide on dates alone. Two similar crimes of the same kind in the same area are NOT
the same incident: different victims, different sums or a different sequence of events mean different incidents.
If the facts do not clearly show it is the same incident, answer false.
An arrest or bust that solves several cases (a gang held for 13 chain snatchings, valuables recovered from many thefts)
is its own incident: it is the same as a single crime only when it names that very crime (its victim, place and day).
Papers often name one spot differently: a nearby landmark, building, bridge or metro station ("outside PMC Building",
"Manpa metro station bridge" and "Tilak Bridge near Congress Bhawan" are one spot). When a pair says how far apart its two
places are on the map, places a few hundred metres apart are the same place: never answer false for the place's wording
alone. Times stated may differ by up to an hour between papers."""
PAIR = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {'pair': {'type': 'STRING'}, 'same': {'type': 'BOOLEAN'}},
                                   'required': ['pair', 'same']}}


class Busy(Exception):
    """The model is overloaded right now (HTTP 500/503): try again shortly or use the next model. Not counted."""


class Gone(Exception):
    """The model refuses this key (retired, or not available to new users): rest it for the day. Not counted."""


class Limit(Exception):
    """The model's allowance is used up for now."""


def pacific_day():
    return datetime.now(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d')


def call(key, model, payload, timeout=150):
    req = urllib.request.Request('%s/models/%s:generateContent' % (API, model), data=json.dumps(payload).encode('utf-8'),
                                 headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        full = e.read().decode('utf-8', 'replace')[:6000]   # Google names the limit hit (quotaId) deep in the reply
        body = full[:300]
        if e.code in (500, 503, 504):
            raise Busy(body) from None
        if e.code in (403, 404):
            raise Gone(body) from None
        if e.code == 429:
            # Only the daily limit rests a model for the day. A per-minute limit is a pause, like "busy": treating every
            # 429 as the daily limit put all readers out for the day after ~230 of their 500 requests (26 Nov 2026).
            if re.search(r'per ?day|PerDay|daily', full, re.I) or not re.search(r'per ?minute|PerMinute', full, re.I):
                raise Limit(body) from None
            raise Busy(body) from None
        raise RuntimeError('HTTP %d %s' % (e.code, body)) from None


def answer(res):
    """The JSON text of an answer. A missing answer (blocked, cut off) is an error naming the reason."""
    try:
        return json.loads(res['candidates'][0]['content']['parts'][0]['text'])
    except (KeyError, IndexError, TypeError, ValueError):
        why = (res.get('promptFeedback') or {}).get('blockReason') or ((res.get('candidates') or [{}])[0].get('finishReason'))
        raise RuntimeError('no usable answer (%s)' % (why or 'empty')) from None


def resolve_models(key):
    """Our configured names -> the IDs this key can actually use (Google renames and retires models)."""
    req = urllib.request.Request(API + '/models?pageSize=500', headers={'x-goog-api-key': key})
    with urllib.request.urlopen(req, timeout=30) as r:
        models = json.loads(r.read().decode('utf-8')).get('models', [])
    usable = [m['name'].split('/', 1)[1] for m in models if 'generateContent' in m.get('supportedGenerationMethods', [])]
    out = {}
    for role in ('readers', 'experts'):
        out[role] = []
        for want in CFG[role]:
            exact = [u for u in usable if u == want]
            close = sorted(u for u in usable if u.startswith(want + '-') and 'tts' not in u and 'image' not in u)
            pick = (exact or [u for u in close if 'preview' not in u] or close or [None])[0]
            if pick:
                out[role].append(pick)
    return out


def reader_body(text, minimum_chars=200):
    return text[:CFG['chars']] if len((text or '').strip()) >= minimum_chars else ''


def read(key, model, batch, *, decode=None, minimum_chars=200):
    """One request: several articles -> {id: filled form}."""
    bodies = {rec['id']: reader_body(text, minimum_chars) for rec, text in batch}
    missing = '(not available: the page could not be read; decide from the headline)'
    parts = ['ARTICLE id=%s\nPublished: %s\nHeadline: %s\nText: %s' %
             (rec['id'], E.day_str(E.day_of(rec['d'])), rec['t'], bodies[rec['id']] or missing)
             for rec, _ in batch]
    payload = {
        'systemInstruction': {'parts': [{'text': SYSTEM}]},
        'contents': [{'role': 'user', 'parts': [{'text': '\n\n-----\n\n'.join(parts)}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': SCHEMA, 'temperature': 0},
    }
    # An ambiguous answer must not overwrite another reading for the same report.
    forms, repeated = {}, set()
    parse = answer if decode is None else decode
    for form in parse(call(key, model, payload)):
        rid = form.get('id') if isinstance(form, dict) else None
        if not isinstance(rid, str) or rid not in bodies or rid in repeated:
            continue
        if rid in forms:
            del forms[rid]
            repeated.add(rid)
        else:
            forms[rid] = form
    for rec, _ in batch:
        form = forms.get(rec['id'])
        if form and form.get('kind') in ('new_incident', 'development'):
            E.check_registering_force(form, rec['t'] + '\n' + bodies[rec['id']])
            form['weapon'] = E.reported_weapon(rec['t'], form.get('weapon'), bodies[rec['id']])
    return forms


def form_revision():
    """Identify the questions and schema, independently of any answers withheld."""
    import hashlib
    signature = json.dumps([VERSION, SYSTEM, ITEM], sort_keys=True).encode()
    return hashlib.sha256(signature).hexdigest()[:16]


def compact(f, model):
    """The stored form: short keys, empty fields left out. Names are kept only as matching keys (E.name_keys)."""
    kind = f.get('kind') if f.get('kind') in KINDS else 'not_incident'
    ok = kind != 'not_incident'
    out = dict(v=VERSION, m=model, ok=ok, k={'new_incident': 'n', 'development': 'd'}.get(kind, 'x'),
               why=f.get('not_reason') if not ok else '', c=E.category_id(f.get('type')) if ok else 'none', fu=kind == 'development',
               dt=E.valid_day(f.get('incident_date', '')), dc=f.get('incident_date_certain') is True,
               vn=E.name_keys(f.get('victims') or []), an=E.name_keys(f.get('accused') or []), cl=(f.get('case_label') or '')[:140],
               o=f.get('outcome'), pl=f.get('place', ''), lo=f.get('locality', ''), ps=f.get('police_station', ''),
               tm=f.get('time', ''), pd=f.get('part_of_day', ''), w=f.get('weapon', ''), mo=f.get('method', ''),
               vr=f.get('victim_role', ''), va=f.get('victim_age'), n=f.get('offenders'), j=bool(f.get('minor_involved')),
               g=f.get('gang', ''), act=[a for a in (f.get('police_action') or []) if a != 'none'], s=f.get('summary', ''),
               rel=[{k: v for k, v in dict(r=c.get('relation'), cl=(c.get('description') or '')[:120], dt=E.valid_day(c.get('date', '')),
                                          vn=E.name_keys(c.get('victims') or []), an=E.name_keys(c.get('accused') or [])).items() if v}
                    for c in (f.get('connected') or [])[:2] if ok and c.get('relation')])
    # Retain unrelated answers when an individual optional field is malformed.
    if not E.valid_clock(out['tm']):
        out.pop('tm')
    if out['pd'] not in PARTS:
        out.pop('pd')
    if type(out['n']) is not int or out['n'] < 0:
        out.pop('n')
    out['form_revision'] = form_revision()
    if ok and f.get('story_stage') in E.STORY_STAGES:
        out['stage'] = f['story_stage']
    if ok:
        facts = {key: f[key] for key, choices in COMMON_CHOICES.items() if f.get(key) in choices}
        for key, choices in COMMON_LISTS.items():
            values = f.get(key)
            if isinstance(values, list):
                selected = [choice for choice in choices if choice in values]
                if selected:
                    facts[key] = selected
        if 'prior_incidents_between_parties' in facts and isinstance(f.get('prior_incident_date'), str):
            day = E.valid_day(f['prior_incident_date'])
            if day:
                facts['prior_incident_date'] = day
        for key in COMMON_COUNTS:
            value = f.get(key)
            if type(value) is int and value >= 0:
                facts[key] = value
        for key, spec in CATEGORY_FIELDS.get(out['c'], {}).items():
            value = f.get(key)
            if spec == 'date':
                if isinstance(value, str) and E.valid_day(value):
                    facts[key] = value.strip()
            elif spec == 'place_label':
                if isinstance(value, str):
                    label = value.strip()
                    if key == 'road_stretch' and re.fullmatch(
                            r'(?:(?:a|an|the) )?(?:(?:national|state) )?(?:road|highway|expressway|street|lane)'
                            r'|(?:(?:राष्ट्रीय|राज्य|द्रुतगती)\s*)?(?:महामार्ग|मार्ग|रस्ता|रस्त्यावर|महामार्गावर)',
                            label, re.I):
                        continue
                    if 0 < len(label) <= 120 and label.casefold() not in ('unknown', 'none', 'not stated', 'not_stated'):
                        facts[key] = label
            elif isinstance(spec, tuple):
                if isinstance(value, list):
                    selected = [choice for choice in spec if choice in value]
                    if selected:
                        facts[key] = selected
            elif spec == 'count':
                if type(value) is int and value >= 0:
                    facts[key] = value
            elif spec == 'mass':
                if type(value) in (int, float) and value > 0 and (type(value) is int or math.isfinite(value)):
                    facts[key] = value
            elif value in (['yes', 'no'] if spec == 'yes_no' else spec):
                facts[key] = value
        if facts.get('home_occupied') == 'yes':
            facts.pop('reported_absence_reason', None)
        if facts:
            out['facts'] = facts
    if out['c'] not in TYPES:
        out['c'] = 'none'
    return {k: v for k, v in out.items() if v not in ('', None, [], 'unknown', 'none_or_unknown', 'none') or k in ('ok', 'c', 'v', 'm', 'k')}


def _side(r):
    """One report as the judges see it."""
    L = E.best_reading(r) or {}
    return 'published %s | headline: %s | summary: %s | case: %s | happened: %s%s | where: %s | outcome: %s' % (
        E.day_str(E.day_of(r['d'])), r['t'], L.get('s', ''), L.get('cl', ''), r.get('i', ''),
        ' about %s' % L['tm'] if E.reading_clock(L) else '',
        ', '.join(x for x in (L.get('pl', ''), L.get('lo', ''), E.AREA[r['a']]['name'] if r.get('a') in E.AREA else '') if x),
        r.get('o') or L.get('o') or 'not stated')


def _apart(a, b):
    """How far apart the two reports' places are on the map, when both name a spot (places.py)."""
    p, q = a.get('p'), b.get('p')
    if not (p and q and p[3] == 'x' and q[3] == 'x'):
        return ''
    return '\nplaces on the map: %s and %s, about %d m apart' % (p[0], q[0], round(E.PL.km(p[1], p[2], q[1], q[2]) * 1000, -1))


CLUSTER = """You sort news reports from Pune district into incidents. The reports below were each compared in pairs and the
answers contradict each other (A and B the same, B and C the same, A and C different), so look at all of them together.
Put reports about the SAME single incident (the same crime event or accident with the same victims) into one group: other
papers' versions, posts on X, reports in Marathi and English, later developments. Different victims, different numbers
of dead or injured, a different sequence of events, or a different day mean a different incident. Papers often name one
spot differently (a nearby landmark, building, bridge or metro station): a few hundred metres apart is the same place.
Times may differ by up to an hour. An arrest or bust that solves several cases (a gang held for 13 chain snatchings,
valuables recovered from many thefts) is its own incident: a single crime goes in its group only when the bust report
names that very crime (its victim, place and day); otherwise the single crime is a group of its own, however alike.
Every report goes in exactly one group; a report unlike all others is a group alone."""
CLUSTER_SCHEMA = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
    'set': {'type': 'STRING'},
    'groups': {'type': 'ARRAY', 'items': {'type': 'ARRAY', 'items': {'type': 'STRING'}}}},
    'required': ['set', 'groups']}}


def sort_clusters(key, model, clusters, by_id):
    """One request: up to 3 sets of reports -> {set number: [[report ids of one incident], ...]}, each set checked to
    hold every report exactly once (an answer that loses or repeats a report is dropped)."""
    text, names = [], {}
    for n, ids in enumerate(clusters, 1):
        lines = []
        for m, rid in enumerate(ids, 1):
            names[(str(n), 'R%d' % m)] = rid
            lines.append('R%d: %s' % (m, _side(by_id[rid])))
        text.append('SET %d\n%s' % (n, '\n'.join(lines)))
    payload = {
        'systemInstruction': {'parts': [{'text': CLUSTER}]},
        'contents': [{'role': 'user', 'parts': [{'text': '\n\n'.join(text)}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': CLUSTER_SCHEMA, 'temperature': 0},
    }
    out = {}
    for x in answer(call(key, model, payload)):
        if not isinstance(x, dict):
            continue
        n = str(x.get('set', '')).replace('SET', '').strip()
        groups = [[names.get((n, str(r).strip().upper())) for r in g] for g in x.get('groups') or [] if isinstance(g, list)]
        flat = [r for g in groups for r in g]
        want = clusters[int(n) - 1] if n.isdigit() and 0 < int(n) <= len(clusters) else None
        if want and None not in flat and sorted(flat) == sorted(want):
            out[int(n) - 1] = groups
    return out


def judge_clusters(clusters, cache, by_id, expert=True):
    """Settle contradicting verdicts: each set of reports (cases.CLUSTERS) is sorted into incidents in one look, and every
    pair in the set gets that answer as final ('same' within a group, 'diff' across groups). Consistent by construction,
    unlike pair-by-pair answers. The expert sorts when it may (expert: no report is waiting for its reading) and has
    allowance left; otherwise a reader."""
    S = Session()
    if not S.key or not clusters:
        return 0
    # A set is sorted once: its answer covers every pair in it, so it can only come back changed (a new report).
    done = S.state.setdefault('clusters_done', [])
    todo = [c for c in clusters if all(x in by_id for x in c) and ','.join(c) not in done]
    asked, k = 0, 0
    while k < len(todo) and asked < CFG['per_run'].get('clusters', 2) and S.time_left():
        role, model = 'experts', S.pick('experts') if expert else None
        if not model:
            role, model = 'readers', S.pick('readers')
        if not model:
            break
        chunk = todo[k:k + 3]
        res = S.ask(role, model, lambda: sort_clusters(S.key, model, chunk, by_id))
        asked += 1
        if res is None and S.retry:
            continue
        k += 3
        for n, groups in (res or {}).items():
            where = {rid: g for g, members in enumerate(groups) for rid in members}
            ids = chunk[n]
            for i, a in enumerate(ids):
                for b in ids[i + 1:]:
                    cache['|'.join(sorted((a, b)))] = 'same' if where[a] == where[b] else 'diff'
            done.append(','.join(ids))
        del done[:-300]
    S.state['clustered'] = S.state.get('clustered', 0) + asked
    _save(S.state)
    return asked


def judge(key, model, pairs):
    """One request: up to pair_batch pairs of reports -> {pair key: same incident?}."""
    text = '\n\n'.join('PAIR %s\nA: %s\nB: %s%s' % (k, _side(a), _side(b), _apart(a, b)) for k, a, b in pairs)
    payload = {
        'systemInstruction': {'parts': [{'text': JUDGE}]},
        'contents': [{'role': 'user', 'parts': [{'text': text}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': PAIR, 'temperature': 0},
    }
    return {x.get('pair'): bool(x.get('same')) for x in answer(call(key, model, payload)) if isinstance(x, dict)}


# Pacing (26 Nov 2026): the free allowance resets at midnight Pacific (13:30 IST). Runs used to spend all they could, so
# the day's requests were gone ~6 h after the reset and new news waited unread ("being checked") until the next
# afternoon. Now each run may use only its share of what is left, spread over the hours to the reset. The real daily
# limit of each model is learned the first time Google refuses it ("caps"; Google's limits are below the nominal rpd).
RUN = {}            # requests this process (one run) has made, per role
SHARE = 0.7         # this program's share of an hour's pace; situations.py, run four times an hour, takes 0.075 a run


def hours_to_reset():
    now = datetime.now(ZoneInfo('America/Los_Angeles'))
    return max(0.5, 24 - now.hour - now.minute / 60)


class Session:
    """Model choice, daily allowance and pacing for one run."""

    def __init__(self):
        self.key = os.environ.get('GEMINI_API_KEY', '').strip()
        try:
            self.state = json.loads((DATA / 'llmstate.json').read_text('utf-8'))
        except (OSError, ValueError):
            self.state = {}
        today = pacific_day()
        if self.state.get('day') != today:
            # A new day clears only the day's counts. Everything else is kept: 26-28 Nov 2026 the new day dropped the
            # one-time markers below, so they ran again every day and wiped the learned limits; the pacing then planned
            # on 500 a model (27 Nov: allowance spent by 03:54 IST) or 20 (28 Nov: 4 requests a run).
            self.state = dict(self.state, day=today, used={}, rested={}, errors=[])
        self.state.setdefault('caps', {})
        if not self.state.get('rest_fix'):          # once (26 Nov 2026): models rested by a per-minute 429 are tried again;
            self.state['rested'] = {}               # one truly at its daily limit is rested again by its first answer
            self.state['rest_fix'] = 1
        if not self.state.get('caps_fix'):          # once: caps learned before the full reply was read may be per-minute stops
            self.state['caps'] = {}
            self.state['rested'] = {}               # (the rests then were judged on a cut reply too)
            self.state['caps_fix'] = 1
        if not self.state.get('caps_seed'):         # once (28 Nov 2026): the limits seen on 27 Nov, wiped by the bug above
            for m, n in {'gemini-3.5-flash-lite': 415, 'gemini-3.1-flash-lite': 336, 'gemini-3.1-flash-lite-preview': 84,
                         'gemini-flash-lite-latest': 10, 'gemini-3.5-flash': 3, 'gemini-3.7-flash': 2, 'gemini-3.8-flash': 1,
                         'gemini-3.6-flash': 20, 'gemini-3-flash-preview': 19, 'gemini-flash-latest': 0}.items():
                self.state['caps'].setdefault(m, n)
            self.state['caps_seed'] = 1
        self.busy = {}          # "busy" answers per model this run
        self.cool = {}          # a busy model rests until this time, then is tried again (it is not out for the run)
        self.stop = None        # why reading stopped early, kept in llmstate so a slow run explains itself
        self.started = time.time()
        self.models = self.state.get('models') or {'readers': CFG['readers'], 'experts': CFG['experts']}
        if self.key:
            try:
                self.models = resolve_models(self.key)
                self.state['models'] = self.models
            except Exception as e:
                self.error('model list: %s' % e)
        self.gap = {'readers': 60.0 / CFG['rpm']['readers'] + 0.5, 'experts': 60.0 / CFG['rpm']['experts'] + 0.5}

    def error(self, msg):
        self.state['errors'] = (self.state.get('errors', []) + [str(msg)[:160]])[-12:]

    def limit(self, model, role):
        # A model whose daily limit is not learned yet counts for little in the pacing (rpd_new), never the nominal
        # rpd: 27 Nov 2026 four added models were counted at 500 a day each, gave 1-10, and the pacing, planning on
        # ~3,500 requests for ~900, spent the day's allowance by 03:54 IST; news then waited until the 13:30 reset.
        return min(CFG['rpd'][role], self.state['caps'].get(model, CFG.get('rpd_new', {}).get(role, 20)))

    def pace(self, role):
        """How many requests of this role this run may make: its share of what is left today, per hour to the reset."""
        left = sum(max(0, self.limit(m, role) - self.state['used'].get(m, 0))
                   for m in self.models.get(role, []) if not self.state['rested'].get(m))
        return max(CFG.get('pace_min', {}).get(role, 4), int(left / hours_to_reset() * SHARE + 0.5))

    def paced_out(self, role):
        return RUN.get(role, 0) >= self.pace(role)

    def has(self, model, role):
        # (learned caps only guide the pacing; they never block a model: Google's own answer decides when it is out)
        return self.state['used'].get(model, 0) < CFG['rpd'][role] and not self.state['rested'].get(model) \
            and self.cool.get(model, 0) <= time.time() and not self.paced_out(role)

    def take(self, role, avoid=None):
        return next((m for m in self.models.get(role, []) if m != avoid and self.has(m, role)), None)

    def pick(self, role, avoid=None):
        """A model with allowance left. If the only ones left are resting after "busy" answers, wait for the first to
        come back (within the run's time) instead of ending the run: Google's free tier is often briefly busy."""
        while True:
            m = self.take(role, avoid)
            if m:
                return m
            resting = [self.cool[x] for x in self.models.get(role, []) if x != avoid and self.cool.get(x, 0) > time.time()
                       and self.state['used'].get(x, 0) < CFG['rpd'][role] and not self.state['rested'].get(x)]
            if not resting or not self.time_left():
                self.stop = self.stop or ("this run's share of the day's allowance used" if self.paced_out(role) else
                                          'out of time' if resting else 'no model left today (allowance used or retired)')
                return None
            time.sleep(min(60, max(1, min(resting) - time.time())))

    def time_left(self):
        return time.time() - self.started < CFG['run_seconds'] and time.time() < DEADLINE

    def ask(self, role, model, fn):
        """Run one request with the usual handling. Returns its result, or None (and the reason is recorded).
        self.retry is True when the failure was the model's (limit, overload, retired), not the articles'."""
        self.retry = False
        RUN[role] = RUN.get(role, 0) + 1
        try:
            out = fn()
            self.state['used'][model] = self.state['used'].get(model, 0) + 1
            return out
        except (Limit, Gone) as e:
            self.state['rested'][model] = True
            self.retry = True
            if isinstance(e, Gone):
                self.error('%s: not available, rested for today' % model)
            else:                                   # learned: this model's real daily limit, however small (a limit
                self.state['caps'][model] = self.state['used'].get(model, 0)    # under 20 was never kept before)
                self.error('%s: daily limit after %d requests' % (model, self.state['used'].get(model, 0)))
        except Busy:
            n = self.busy[model] = self.busy.get(model, 0) + 1
            self.cool[model] = time.time() + min(300, 30 * n)     # rest 30 s, 60 s, ... up to 5 min, then try again
            self.retry = True
        except Exception as e:
            self.state['used'][model] = self.state['used'].get(model, 0) + 1
            self.error('%s: %s' % (model, e))
        finally:
            time.sleep(self.gap[role])
        return None


def _texts(batch_recs, texts, get):
    out = []
    for r in batch_recs:
        text = texts.get(r['id'])
        if text is None:
            try:
                text = E.page_text(get(r['u']))
            except Exception:
                text = ''
            texts[r['id']] = text
        out.append((r, text or ''))
    return out


def _read_pass(S, role, field, todo, budget, texts, get, avoid_own=False):
    """Read the reports in todo into rec[field], a batch per request. Failing articles are retried alone, then left."""
    i, used = 0, 0
    size = CFG['batch'] if role == 'readers' else 4
    while i < len(todo) and used < budget and S.time_left():
        first = todo[i]
        avoid = (first.get('L') or {}).get('m') if avoid_own else None
        model = S.pick(role, avoid)
        if not model:
            break
        batch = []
        while i < len(todo) and len(batch) < size:
            r = todo[i]
            if avoid_own and (r.get('L') or {}).get('m') == model:
                break                               # a second reading must come from another model
            batch.append(r)
            i += 1
        if not batch:
            i += 1
            continue
        pairs = _texts(batch, texts, get)
        forms = S.ask(role, model, lambda: read(S.key, model, pairs))
        used += 1
        if forms is None:
            if S.retry:
                i -= len(batch)                     # the model's failure: the same articles go to the next model
                continue
            # An unusable answer (often a safety block on ONE article): read each article on its own, so the others are
            # not held back; only an article that fails on its own is counted against it.
            for r, t in (pairs if len(pairs) > 1 else []):
                if used >= budget or not S.time_left() or not S.has(model, role):
                    break
                one = S.ask(role, model, lambda: read(S.key, model, [(r, t)]))
                used += 1
                if field == 'X' and not S.retry:
                    r['Xx'] = r.get('Xx', 0) + 1
                if one and one.get(r['id']):
                    r[field] = compact(one[r['id']], model)
                    r.pop('Lx', None)
                elif not S.retry:
                    r['Lx'] = r.get('Lx', 0) + 1
            if len(pairs) == 1:
                if field == 'X':
                    first['Xx'] = first.get('Xx', 0) + 1
                batch[0]['Lx'] = batch[0].get('Lx', 0) + 1
            continue
        for r in batch:
            if field == 'X':
                r['Xx'] = r.get('Xx', 0) + 1
            f = forms.get(r['id'])
            if f:
                r[field] = compact(f, model)
                r.pop('Lx', None)
            else:
                r['Lx'] = r.get('Lx', 0) + 1
    return used


def reopen_second_readings(items, state):
    """Give stalled disagreements one more attempt per Pacific quota day."""
    day = state.get('day')
    if not day or state.get('second_retry_day') == day:
        return
    for row in items:
        if row.get('Lx', 0) >= 3 and E.verdict(row) == 'second':
            row['Lx'] = 2
    state['second_retry_day'] = day


def run(items, texts, get):
    """Bring every report's readings up to date (changes items in place). Returns the status."""
    S = Session()
    if not S.key:
        S.state['note'] = 'no GEMINI_API_KEY secret: the LLM layer is off'
        return finish(S, items)
    left = CFG['per_run']['readers']
    if not S.state.get('lx_reset'):                     # failures counted while a retired model was in use: forgive
        for r in items:
            r.pop('Lx', None)
        S.state['lx_reset'] = 1
    # Each new day (Pacific, as the allowance) the expert may try again the reports it failed on twice: they waited as
    # "being checked" for ever before (26 Nov 2026), whatever the reason for the failures (busy, a blocked page).
    if S.state.get('xx_day') != S.state.get('day'):
        for r in items:
            r.pop('Xx', None)
        S.state['xx_day'] = S.state.get('day')
    reopen_second_readings(items, S.state)
    fresh = lambda r: r.get('Lx', 0) < 3
    newest = lambda xs: sorted(xs, key=lambda r: r['d'], reverse=True)
    # A reading that ruled a report out only because its page came back empty (a blocked site) is dropped, so the report is
    # read again from its headline (26 Nov 2026: "Three engineering students killed..." at Bopdev Ghat was ruled out so).
    for r in items:
        for f in ('L', 'L2', 'X'):
            L = r.get(f)
            if isinstance(L, dict) and not L.get('ok') and EMPTY_TEXT.search('%s %s' % (L.get('s', ''), L.get('cl', ''))):
                r.pop(f, None)
    # The judge's share of this run is kept back from the reading: its waiting pairs (counted by the last run) are what
    # keep repeats of one story apart ("being checked"). 27 Nov 2026: after an outage the reading of 110 waiting reports
    # used the whole share and the judge got none, so the Kondhwa lodge case showed 5 times. Up to half the share.
    pace = S.pace('readers')
    keep = min(CFG['per_run']['judges'], -(-S.state.get('waiting', 0) // CFG['pair_batch']), pace // 2)
    room = lambda: max(0, min(left, pace - RUN.get('readers', 0) - keep))
    # 1. Reports nobody has read yet (they are kept out of the counts until read).
    left -= _read_pass(S, 'readers', 'L', newest([r for r in items if not r.get('L') and fresh(r)]), room(), texts, get)
    # 2. Second readings: the first reading and the rules disagree.
    second = newest([r for r in items if E.verdict(r) == 'second' and fresh(r)])
    left -= _read_pass(S, 'readers', 'L2', second, room(), texts, get, avoid_own=True)
    # 3. Readings from an older form: read again (newest first), so every report has the case facts.
    # (capped, so the newest news, second readings and the judge keep their share of the day's free requests)
    # (and only from what this run's share leaves after keeping 10 requests for the judge, who keeps today's news from
    # being counted twice)
    spare = max(0, S.pace('readers') - RUN.get('readers', 0) - max(10, keep))
    left -= _read_pass(S, 'readers', 'L', newest([r for r in items if r.get('L') and r['L'].get('v') != VERSION and fresh(r)]),
                       min(left, CFG['per_run'].get('reread', left), spare), texts, get)
    # 4. Three-way splits: the expert reads.
    split = [r for r in items if E.verdict(r) == 'expert' and r.get('Xx', 0) < 2]
    _read_pass(S, 'experts', 'X', split, CFG['per_run']['experts'], texts, get)
    return finish(S, items)


def run_judges(pairs, cache):
    """Ask whether close pairs are the same incident. pairs: [(key, rec_a, rec_b)]; answers go into cache {key: bool}."""
    S = Session()
    if not S.key or not pairs:
        return 0
    asked, n, k, tries = 0, CFG['pair_batch'], 0, 0
    while k < len(pairs):
        if asked >= CFG['per_run']['judges'] or not S.time_left():
            break
        model = S.pick('readers')
        if not model:
            break
        chunk = pairs[k:k + n]
        res = S.ask('readers', model, lambda: judge(S.key, model, chunk))
        asked += 1
        if res is None and S.retry and tries < 2:
            tries += 1                          # busy or at its limit: the same pairs go to the next model, not skipped
            continue
        k, tries = k + n, 0
        for key, _, _ in chunk:
            if res and key in res and cache.get(key) not in ('same', 'diff'):
                cache[key] = res[key]
    S.state['judged'] = S.state.get('judged', 0) + asked
    S.state['waiting'] = max(0, len(pairs) - k)           # the next run keeps this many back from its reading (run)
    _save(S.state)
    return asked


def note_waiting(n):
    """Record how many pairs wait for the judge when it is not called (none waiting), so no share is kept for it."""
    try:
        state = json.loads((DATA / 'llmstate.json').read_text('utf-8'))
    except (OSError, ValueError):
        return
    if state.get('waiting') != n:
        state['waiting'] = n
        _save(state)


def audit_judges(cache, by_id, first=()):
    """A stronger model re-judges the fast judge's riskiest verdicts, both ways: a "same" across different days, areas
    or types, and a "different" between reports that look alike (same area, same type, published within two days), since
    a "different" keeps two reports apart for good. Riskiest first, then the newest. Its answer is final ('same' or
    'diff'), never asked again."""
    S = Session()
    if not S.key:
        return 0
    def risk(k):
        a, b = (by_id.get(x) for x in k.split('|'))
        if not a or not b:
            return None
        da = E.day_of(a['d']) if not a.get('i') else (E.date.fromisoformat(a['i']) - E.date(1970, 1, 1)).days
        db = E.day_of(b['d']) if not b.get('i') else (E.date.fromisoformat(b['i']) - E.date(1970, 1, 1)).days
        if cache[k] is True:
            score = (abs(da - db) > 1) + (a.get('a') != b.get('a')) + (a.get('c') != b.get('c'))
            va, vb = (E.best_reading(a) or {}).get('vn') or [], (E.best_reading(b) or {}).get('vn') or []
            if va and vb and not E.names_meet(va, vb, set()):
                score += 5                       # a "same" between reports whose victim names differ: it now joins them
                                                 # over the name check (cases.join), so the expert re-checks it early
        else:
            score = (a.get('a') == b.get('a')) + (a.get('c') == b.get('c')) + (abs(E.day_of(a['d']) - E.day_of(b['d'])) <= 2)
            va, vb = (E.best_reading(a) or {}).get('vn') or [], (E.best_reading(b) or {}).get('vn') or []
            if va and vb and E.names_meet(va, vb, set()):
                score += 10                      # a "different" against a victim named in both: re-checked first
        return score, max(a['d'], b['d'])
    todo = sorted((k for k, v in cache.items() if v in (True, False) and risk(k)), key=risk, reverse=True)
    # Conflicting verdicts (judged "same" yet kept apart by a "different" across the same two cases) are settled first.
    lead = [k for k in dict.fromkeys(first) if cache.get(k) in (True, False) and k.split('|')[0] in by_id and k.split('|')[1] in by_id]
    todo = lead + [k for k in todo if k not in set(lead)]
    asked, n = 0, CFG['pair_batch']
    for k in range(0, len(todo), n):
        if asked >= CFG['per_run'].get('audit', 1):
            break
        model = S.pick('experts')
        if not model:
            break
        chunk = [(key, by_id[key.split('|')[0]], by_id[key.split('|')[1]]) for key in todo[k:k + n]]
        res = S.ask('experts', model, lambda: judge(S.key, model, chunk))
        asked += 1
        for key, _, _ in chunk:
            if res and key in res:
                cache[key] = 'same' if res[key] else 'diff'
    S.state['audited'] = sum(1 for v in cache.values() if v in ('same', 'diff'))
    S.state['overturned'] = sum(1 for v in cache.values() if v == 'diff')
    _save(S.state)
    return asked


def _save(state):
    (DATA / 'llmstate.json').write_text(json.dumps(state, ensure_ascii=False, indent=1), 'utf-8')


def finish(S, items):
    st = S.state
    cur = [r for r in items if (r.get('L') or {}).get('v') == VERSION]
    v = [E.verdict(r) for r in items]
    st['last_run'] = dict(busy=sum(S.busy.values()), stop=S.stop or ('out of time' if not S.time_left() else "nothing left to read, or this run's share used"))
    st.update(read=len(cur), older=sum(1 for r in items if r.get('L') and r['L'].get('v') != VERSION),
              unread=sum(1 for r in items if not r.get('L')), second=v.count('second'), expert=v.count('expert'),
              not_incident=sum(1 for x in v if isinstance(x, dict) and not x.get('ok')),
              updated=E.iso(datetime.now(timezone.utc)))
    _save(st)
    print('llm: %s' % json.dumps({k: st.get(k) for k in ('used', 'read', 'older', 'unread', 'second', 'expert', 'not_incident', 'note')}, ensure_ascii=False))
    return st


# English for Marathi headlines that no reader reads in full (situations, organised-crime searches): one plain sentence
# each, from the headline alone, kept with the report ('en') so it is asked once.
ENGLISH = """Each line is a news headline from Pune district, most in Marathi: an id, a tab, then the headline. For each, write
one plain, neutral English sentence (at most 20 words) saying what the headline reports. Keep place names; leave out the
names of victims and of minors. Do not add anything the headline does not say."""
EN_SCHEMA = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {'id': {'type': 'STRING'}, 'en': {'type': 'STRING'}},
                                        'required': ['id', 'en']}}


def english(rows, limit=4, size=25):
    """Give rows with a Marathi headline and no English ('en') one sentence of English. Changes rows in place."""
    todo = [r for r in rows if re.search('[ऀ-ॿ]', r.get('t', '')) and not r.get('en')]
    if not todo:
        return 0
    S = Session()
    if not S.key:
        return 0
    asked, k, tries = 0, 0, 0
    # As the judge: wait for a model that is briefly busy (pick), and give a busy batch to the next model instead of
    # dropping it (26 Nov 2026: one "busy" answer used to end the translations for the whole run).
    while k < len(todo):
        if asked >= limit + 2 or not S.time_left():
            break
        model = S.pick('readers')
        if not model:
            break
        chunk = todo[k:k + size]
        text = '\n'.join('%s\t%s' % (r['id'], r['t']) for r in chunk)
        payload = {'systemInstruction': {'parts': [{'text': ENGLISH}]}, 'contents': [{'role': 'user', 'parts': [{'text': text}]}],
                   'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': EN_SCHEMA, 'temperature': 0}}
        res = S.ask('readers', model, lambda: answer(call(S.key, model, payload)))
        asked += 1
        if res is None and S.retry and tries < 2:
            tries += 1
            continue
        k, tries = k + size, 0
        got = {x.get('id'): (x.get('en') or '').strip() for x in (res or []) if isinstance(x, dict)}
        for r in chunk:
            if got.get(r['id']):
                r['en'] = got[r['id']][:200]
        if asked >= limit + 2:                 # up to two extra requests only for retries after "busy"
            break
    _save(S.state)
    return asked


# Situations (public order): the reader reads each report and says what, when and where. Its reading decides, as for
# incidents: whether it is a public-order situation in Pune district, its kind, planned or under way, the day it happens,
# the venue and the area of ours that contains it (the reader knows Pune's landmarks: "Pune RTO" is in Sangamwadi),
# and one English sentence.
SIT_VERSION = 2
SIT_AREAS = {a['name']: a['id'] for a in E.AREAS}
SITUATION = """You read Indian news reports (Marathi or English) about public-order situations in Pune district, Maharashtra:
protests, morchas, dharnas, sit-ins, bandhs, road blockades (rasta roko), strikes, hunger strikes, prohibitory orders,
unrest and clashes; disruptions of transport or public services; and emergencies. For each article, fill the form from the headline and the text (when the text is empty, decide
from the headline alone: an empty text is never a reason to say false):
- is_situation: true only for such a situation in Pune district (Pune city, Pimpri-Chinchwad, Pune rural talukas). False
  for ordinary crimes, politics without a public action, court cases, events elsewhere, and features.
- kind: unrest (clashes, stone pelting, lathi charge), order (prohibitory orders), bandh, block (road blockade), fast
  (hunger strike), strike (work stoppage), protest (any other protest, morcha, dharna, sit-in, march),
  emergency (bomb threat or hoax, evacuation, building, wall or hoarding collapse, gas leak, flooding, major fire),
  disruption (metro, train or bus breakdown or suspension, stranded commuters, road closure or traffic diversion, long
  traffic jam, water or power cut).
- status: planned if it is announced for a later day; ongoing if it is happening or continues; over if it took place.
- starts: the day it happens or starts (YYYY-MM-DD); resolve "tomorrow", "from Monday", "November 23" against the
  publication date given. Empty if not stated.
- venue: where it happens, in English letters, as specific as the article says (e.g. "outside Pune RTO").
- area: the one area from the list that contains the venue, using your knowledge of Pune's landmarks and roads (e.g.
  Pune RTO and Sangamwadi: Pune Station / Bund Garden; Collector office: Pune Station / Bund Garden; PMC headquarters:
  Shivajinagar; Alka Talkies chowk: Old city peths). "none" if no place in Pune district is named or implied.
- summary: one neutral English sentence, at most 25 words: who, what, why, when, where."""
SIT_SCHEMA = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
    'id': {'type': 'STRING'}, 'is_situation': {'type': 'BOOLEAN'},
    'kind': {'type': 'STRING', 'enum': [k for k, _, _ in E.SITU_KINDS]},
    'status': {'type': 'STRING', 'enum': ['planned', 'ongoing', 'over']}, 'starts': {'type': 'STRING'},
    'venue': {'type': 'STRING'}, 'area': {'type': 'STRING', 'enum': sorted(SIT_AREAS) + ['none']},
    'summary': {'type': 'STRING'}},
    'required': ['id', 'is_situation', 'kind', 'status', 'starts', 'venue', 'area', 'summary']}}


SITUATION += (' Record fire and power-cut details only if explicitly stated. Omit unknown answers. '
              'A reported fire alone does not establish any issue with premises authorisation.') + HOAX_INSTRUCTION
for field in FIRE_SITUATION_FIELDS:
    SIT_SCHEMA['items']['properties'][field] = ITEM['properties'][field]


def read_situations(rows, get, limit=4, size=6):
    """Give the newest unread situation reports a reading ('S'); changes rows in place. Returns requests made."""
    todo = sorted((r for r in rows if (r.get('S') or {}).get('v') != SIT_VERSION and r.get('Sx', 0) < 3),
                  key=lambda r: r['d'], reverse=True)
    if not todo:
        return 0
    S = Session()
    if not S.key:
        return 0
    asked = 0
    for k in range(0, len(todo), size):
        if asked >= limit:
            break
        model = S.take('readers')
        if not model:
            break
        chunk, parts = todo[k:k + size], []
        for r in chunk:
            text = ''
            if 'news.google.com' not in r['u']:            # Google News links lead to a redirect page, not the article
                try:
                    text = E.page_text(get(r['u']))[:1800]
                except Exception:
                    text = ''
            parts.append('ARTICLE id=%s\nPublished: %s\nHeadline: %s\nText: %s' % (r['id'], E.day_str(E.day_of(r['d'])), r['t'], text))
        payload = {'systemInstruction': {'parts': [{'text': SITUATION}]},
                   'contents': [{'role': 'user', 'parts': [{'text': '\n\n-----\n\n'.join(parts)}]}],
                   'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': SIT_SCHEMA, 'temperature': 0}}
        res = S.ask('readers', model, lambda: answer(call(S.key, model, payload)))
        asked += 1
        got = {x.get('id'): x for x in (res or []) if isinstance(x, dict)}
        for r in chunk:
            f = got.get(r['id'])
            if not f:
                if not S.retry:
                    r['Sx'] = r.get('Sx', 0) + 1
                continue
            r.pop('Sx', None)
            r['S'] = {k: v for k, v in dict(v=SIT_VERSION, m=model, ok=bool(f.get('is_situation')), k=f.get('kind'),
                                            st=f.get('status'), w=E.valid_day(f.get('starts')), vn=(f.get('venue') or '')[:120],
                                            a=SIT_AREAS.get(f.get('area')), s=(f.get('summary') or '')[:220]).items()
                      if v not in ('', None) or k in ('ok', 'v')}
            if f.get('is_situation') is True:
                facts = {key: f[key] for key, spec in FIRE_SITUATION_FIELDS.items()
                         if f.get(key) in (['yes', 'no'] if spec == 'yes_no' else spec)}
                if facts:
                    r['S']['facts'] = facts
            if r['S'].get('s') and re.search('[ऀ-ॿ]', r['t']) and not r.get('en'):
                r['en'] = r['S']['s']
    _save(S.state)
    return asked


# ---- The AI gate. The word rules find most incidents, but a headline they have no word for ("held for hacking senior to
# death"), or one with a word that usually means "not an incident" ("bail"), was turned away for good and the AI never saw
# it. Now every Pune report the rules turn away on wording alone is shown to the AI, headline and opening lines, in
# batches. Its answer only opens the door: an incident let in this way is then read in full like any report, and because
# the rules said no, a second reader of another model must agree before it is counted (engine.verdict, 'tg').
TRIAGE = """You sort news items (Marathi or English, from Pune news sources and their accounts on X) for a crime and
public-safety desk covering Pune district (Pune city, Pimpri-Chinchwad, Pune rural talukas). For each item:
- incident: true if it reports a specific crime, road crash, fire or another supported accident in Pune district,
  or a later development of one (arrest, raid, seizure, charge sheet, court step in a Pune case). False for policy, civic
  works, schedules, awareness drives, statistics and trends, features, politics, sports, and anything outside Pune district.
- A reported suicide linked to dowry or marital harassment is a crime report (type women). An unrelated suicide or a
  natural death is not an incident. Use accident for accidental drowning or electrocution, well or excavation collapse,
  landslide, explicitly accidental fall, or accidental firearm discharge. Leave falls with unclear cause out.
- type: the incident's type (none if not an incident). Use cyber when a digital method is central to the deception.
  Use fraud for offline cheating, property or document fraud and embezzlement. A bank transfer alone does not decide.
  Use intoxicants for narcotics enforcement, illicit liquor or hooch, and reported banned tobacco or illegal vaping products.
- situation: true if it reports a live or announced public situation in Pune district: a protest, bandh, strike, road
  blockade, unrest or prohibitory order; a disruption of transport or services (metro, train or bus breakdown, stranded
  commuters, road closure or diversion, long traffic jam, water or power cut); or an emergency (bomb threat, evacuation,
  building or wall collapse, gas leak, flooding, major fire).
- kind: the situation's kind (none if not a situation)."""


def triage(cands, limit=6, size=30):
    """cands: [{id, t, x, d}] -> {id: {'i': type or '', 's': kind or ''}} for the items answered (at most limit requests)."""
    S = Session()
    if not S.key or not cands:
        return {}
    kinds = [k for k, _, _ in E.SITU_KINDS]
    incident_types = [c for c in TYPES if c != 'missing_person']
    schema = {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
        'id': {'type': 'STRING'}, 'incident': {'type': 'BOOLEAN'},
        'type': {'type': 'STRING', 'enum': incident_types + ['none']},
        'situation': {'type': 'BOOLEAN'}, 'kind': {'type': 'STRING', 'enum': kinds + ['none']}},
        'required': ['id', 'incident', 'type', 'situation', 'kind']}}
    out, asked, k, tries = {}, 0, 0, 0
    while k < len(cands):
        if asked >= limit or not S.time_left():
            break
        model = S.pick('readers')
        if not model:
            break
        chunk = cands[k:k + size]
        parts = ['ITEM id=%s\nPublished: %s\nHeadline: %s\nOpening: %s' % (c['id'], E.day_str(E.day_of(c['d'])), c['t'], (c.get('x') or '')[:400])
                 for c in chunk]
        payload = {'systemInstruction': {'parts': [{'text': TRIAGE}]},
                   'contents': [{'role': 'user', 'parts': [{'text': '\n\n-----\n\n'.join(parts)}]}],
                   'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': schema, 'temperature': 0}}
        res = S.ask('readers', model, lambda: answer(call(S.key, model, payload)))
        asked += 1
        if res is None and S.retry and tries < 2:
            tries += 1                          # busy: the same items go to the next model, not skipped
            continue
        k, tries = k + size, 0
        for f in res or []:
            if isinstance(f, dict) and f.get('id') in {c['id'] for c in chunk}:
                category = E.category_id(f.get('type'))
                t = category if f.get('incident') and category in incident_types else ''
                s = f.get('kind') if f.get('situation') and f.get('kind') in kinds else ''
                out[f['id']] = {'i': t, 's': s}
    S.state['triaged'] = S.state.get('triaged', 0) + len(out)
    _save(S.state)
    return out
