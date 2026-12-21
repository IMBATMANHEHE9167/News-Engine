"""A bounded comparison using de-identified facts from hand-checked real reports."""
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

from v4_provider_check import NoRedirect


# Dates, locations, names and links are omitted because the pilot scores category only.
REPORTS = (
    ('106po6z', 'A five-truck pile-up killed a cleaner and injured six people.', 'accident'),
    ('10i1xed', 'Police booked 22 people over forged documents used to register property sale deeds.', 'fraud'),
    ('10ok8ly', 'A bank was deceived using fake gold jewellery. Thirteen people were booked.', 'fraud'),
    ('qbhrg1', 'The Anti-Corruption Bureau arrested an official accused of accepting a bribe.', 'bribery'),
    ('1gbsykr', 'The Anti-Corruption Bureau reported catching an official accepting a bribe.', 'bribery'),
    ('19v9a9x', 'Police arrested a suspect and seized a supply of mephedrone.', 'intoxicants'),
    ('1i0fiks', 'Police registered cases after a series of illicit liquor seizures.', 'intoxicants'),
    ('wuz4w3', 'Police seized banned gutkha and tobacco during an enforcement operation.', 'intoxicants'),
    ('1639gkz', 'Impostors posing as police used a digital arrest scam and took money from the victim.', 'cyber'),
    ('17lnsvw', 'A person lost money after police impersonators subjected them to a digital arrest scam.', 'cyber'),
    ('mlvir4', 'Police arrested people accused of threatening a businessman to extort money.', 'extortion'),
    ('ndps-court-notice', 'A special court was set up to hear cases under the narcotics law.', 'none'),
)
LABELS = sorted({label for _, _, label in REPORTS} | {'none'})
FOLLOWUPS = (
    ('hlzab0', 'A court heard an appeal in a killing that took place on 12 June 2018.', 'court_or_bail', '2018-06-12'),
    ('1v5dy2l', 'A court acquitted the accused in a case about a killing on 18 August 2019.', 'verdict', '2019-08-18'),
    ('1djlcxl', 'A court convicted the accused in a case about a killing on 30 July 2020.', 'verdict', '2020-07-30'),
    ('1j97hd0', 'Police reported an arrest over gold stolen on 14 June 2026.', 'arrest', '2026-06-14'),
    ('w8cqky', 'A court rejected bail in an assault case. This excerpt does not give the incident date.', 'court_or_bail', 'unknown'),
    ('ndps-court-notice', 'A special court was set up to hear cases under the narcotics law.', 'none', 'unknown'),
)
STAGES = ['new_incident', 'arrest', 'arrest_multiple', 'court_or_bail', 'verdict', 'round_up',
          'other_development', 'none']
SCHEMA = {
    'type': 'object',
    'properties': {
        'categories': {'type': 'array', 'items': {'type': 'string', 'enum': LABELS}},
        'stages': {'type': 'array', 'items': {'type': 'string', 'enum': STAGES}},
        'incident_dates': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['categories', 'stages', 'incident_dates'],
    'additionalProperties': False,
}
FOLLOWUP_SCHEMA = {**SCHEMA, 'properties': {key: SCHEMA['properties'][key] for key in ('stages', 'incident_dates')},
                   'required': ['stages', 'incident_dates']}
PROMPT = (
    f'For group A, classify exactly {len(REPORTS)} Pune news reports by the reported conduct. '
    'Use fraud for offline deception, cyber for '
    'a digital deception, bribery for a bribe involving an entrusted role, and extortion for a demand '
    'backed by a threat. Use intoxicants for seizures of drugs, illicit liquor or banned tobacco. '
    'Use none when the report describes no incident. Return the labels in the categories array.\n\n'
    'Group A\n'
    + '\n'.join(f'{n}. {report}' for n, (_, report, _) in enumerate(REPORTS, 1))
    + '\n\nGroup B\n'
    + '\n'.join(f'{n}. {report}' for n, (_, report, _, _) in enumerate(FOLLOWUPS, 1))
    + f'\n\nFor group B, return exactly {len(FOLLOWUPS)} entries each in the stages and incident_dates arrays, in order. Stage choices: '
    + ', '.join(STAGES)
    + '. Use none for material unrelated to an incident. Give the day the underlying incident happened in '
    'YYYY-MM-DD, or unknown if it is absent. Do not substitute a court, arrest, or publication date. '
    'Respond with one JSON object containing categories, stages, and incident_dates.'
)
GEMINI_MODEL = 'gemini-3.5-flash-lite'
FOLLOWUP_PROMPT = (
    'For each Pune news report, identify the story stage and the day of the underlying incident. '
    'Reply with a JSON object containing two arrays, stages and incident_dates, each with exactly six entries in order. '
    'Use one of these stages: ' + ', '.join(STAGES)
    + '. For dates use YYYY-MM-DD or unknown. Use unknown if no incident date is given or the report describes no incident.'
    + '\n\n' + '\n'.join(f'{n}. {report}' for n, (_, report, _, _) in enumerate(FOLLOWUPS, 1))
)


def gemini_headroom(state, now, *, additional_used, live_pending):
    """Remaining requests after live demand, off-ledger calls and the 20% reserve."""
    try:
        if now.tzinfo is None or not isinstance(state, dict):
            return 0
        update = datetime.fromisoformat(state['updated'].replace('Z', '+00:00'))
        if not timedelta(0) <= now - update <= timedelta(minutes=90):
            return 0
        if state['day'] != now.astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat():
            return 0
        pending = [state[key] for key in ('unread', 'second', 'expert', 'waiting')] + [live_pending]
        if any(type(n) is not int or n != 0 for n in pending):
            return 0
        if state['rested'].get(GEMINI_MODEL):
            return 0
        cap = state['caps'][GEMINI_MODEL]
        used = state['used'].get(GEMINI_MODEL, 0)
        if any(type(n) is not int or n < 0 for n in (cap, used, additional_used)):
            return 0
        return max(0, cap * 4 // 5 - used - additional_used)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return 0


def collector_idle():
    """An unsaved live collection takes priority even if main has not advanced."""
    try:
        raw = subprocess.check_output(
            ['gh', 'api', 'repos/{owner}/{repo}/actions/workflows/collect.yml/runs?branch=main&per_page=10',
             '--jq', '[.workflow_runs[] | {status, conclusion}]'],
            text=True, timeout=15, stderr=subprocess.DEVNULL)
        runs = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return (isinstance(runs, list) and bool(runs)
            and all(isinstance(run, dict) and run.get('status') == 'completed' for run in runs)
            and runs[0].get('conclusion') == 'success')


def current_inventory(snapshot):
    """Verify the remote live revision without updating the checkout or downloading data."""
    if not isinstance(snapshot, str) or not re.fullmatch('[0-9a-f]{40}', snapshot):
        return False
    try:
        head = subprocess.check_output(
            ['gh', 'api', 'repos/{owner}/{repo}/git/ref/heads/main', '--jq', '.object.sha'],
            text=True, timeout=15, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return head.strip() == snapshot


def held_second_room(state, rows, now, waiting):
    """Observation only. Reserve an extra request for a single retry already closed today."""
    import engine
    if (type(state.get('second')) is not int or state['second'] != 1
            or not state.get('day') or state.get('second_retry_day') != state['day']
            or not isinstance(rows, list) or not rows or waiting != []):
        return 0
    capacity = gemini_headroom(dict(state, second=0), now, additional_used=6, live_pending=0)
    if not capacity or (now + timedelta(minutes=5)).astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat() != state['day']:
        return 0
    pending = []
    for row in rows:
        if not isinstance(row, dict) or not row.get('L'):
            return 0
        decision = engine.verdict(row)
        if decision == 'second':
            pending.append(row)
        elif not isinstance(decision, dict):
            return 0
    if len(pending) != 1 or type(pending[0].get('Lx')) is not int or pending[0]['Lx'] < 3:
        return 0
    return capacity


def verified_retry_hold(state, now, waiting):
    """A held second reading is safe only under the verified live retry policy."""
    if state.get('second') != 1 or waiting != []:
        return False
    ref = 'refs/remotes/origin/main:'
    expected = {
        'collector/llm.py': '6ea20aff53ef0033226bb48131aeb16198e6f2da',
        'collector/engine.py': 'dc7b212e13a2aea13e3526fe3c537483244fca2e',
        'collector/rules.json': '89cb51e41055aa156b7ad04a401003714a3d51fe',
    }
    hashes = subprocess.check_output(['git', 'rev-parse', *(ref + path for path in expected)],
                                     text=True, stderr=subprocess.DEVNULL).splitlines()
    # The second tested reader differs only in the unavailable-model log.
    corrected = dict(expected, **{'collector/llm.py': '24b99bcf83e44433de1185ca30a254252a57ae1c'})
    unique_ids = dict(expected, **{'collector/llm.py': '2cbfacdf2f856da899ac65f8de3953701b1d2c8a'})
    combined = dict(expected, **{'collector/llm.py': 'b4c417f988306deaadaaffb7086843de51bbad5e'})
    if hashes not in (list(expected.values()), list(corrected.values()), list(unique_ids.values()), list(combined.values())):
        return False
    rows = json.loads(subprocess.check_output(['git', 'show', ref + 'data/incidents.json'],
                                              stderr=subprocess.DEVNULL))
    return held_second_room(state, rows, now, waiting) > 0


def gemini_deferral(state, now):
    """Explain an already denied request. Never authorize a dispatch here."""
    try:
        updated = datetime.fromisoformat(state['updated'].replace('Z', '+00:00'))
        if not timedelta(0) <= now - updated <= timedelta(minutes=90):
            return 'stale or future snapshot'
        if state['day'] != now.astimezone(ZoneInfo('America/Los_Angeles')).date().isoformat():
            return 'snapshot from another quota day'
        queues = ('unread', 'second', 'expert', 'waiting')
        if any(type(state[k]) is not int or state[k] < 0 for k in queues):
            return 'invalid live counters'
        reasons = ['pending ' + key for key in queues if state[key]]
        if state['rested'].get(GEMINI_MODEL):
            reasons.append('model resting')
        cap = state['caps'][GEMINI_MODEL]
        used = state['used'].get(GEMINI_MODEL, 0)
        if any(type(n) is not int or n < 0 for n in (cap, used)):
            reasons.append('invalid quota counters')
        elif cap * 4 // 5 - used <= 5:
            reasons.append('reserve reached')
        return ', '.join(reasons) or 'retry policy unverified'
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return 'unverified snapshot'


def gemini_gate():
    """Keep live processing first and use at most one spare request in a healthy window."""
    try:
        raw = subprocess.check_output(['git', 'show', 'refs/remotes/origin/main:data/llmstate.json'], stderr=subprocess.DEVNULL)
        state = json.loads(raw)
        now = datetime.now(timezone.utc)
        triage = json.loads(subprocess.check_output(
            ['git', 'show', 'refs/remotes/origin/main:data/triage.json'], stderr=subprocess.DEVNULL))
        if not isinstance(triage['wait'], list):
            return 'invalid live queue'
        if triage['wait']:
            return 'pending triage'
        # At most six four-hour observations per Pacific day. Reserve the other
        # five even if their Gemini requests were deferred.
        if (gemini_headroom(state, now, additional_used=5, live_pending=len(triage['wait'])) <= 0
                and not verified_retry_hold(state, now, triage['wait'])):
            return gemini_deferral(state, now)
        snapshot = subprocess.check_output(['git', 'rev-parse', 'refs/remotes/origin/main'], text=True).strip()
        if not collector_idle():
            return 'collector busy or status unavailable'
        if not current_inventory(snapshot):
            return 'live revision changed or unavailable'
        return 'ready'
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return 'unverified snapshot'


def gemini_spare():
    return gemini_gate() == 'ready'


def groq_extra_allowed(previous):
    """Require both reported limits before extending a successful observation."""
    if 'structurally valid' not in previous:
        return False
    values = re.findall(r'\b((?:limit|remaining)-(?:requests|tokens))=([0-9]{1,12})(?=,|;|$)', previous)
    limits = {name: int(value) for name, value in values}
    if len(values) != 4 or len(limits) != 4:
        return False
    # Allow 1,024 estimated input tokens and the full 1,024 output limit.
    for unit, cost in [('requests', 1), ('tokens', 2048)]:
        cap = limits['limit-' + unit]
        left = limits['remaining-' + unit]
        if left > cap or left - cost < (cap + 4) // 5:
            return False
    return limits['remaining-tokens'] >= 3200


def valid_pilot_day(value):
    from datetime import date
    if value == 'unknown':
        return True
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


FREE_STAGE_MODELS = ('nvidia/nemotron-3.5-super-vl:free', 'z-ai/glm-5.3:free')


def request_test(provider, model, url, key, *, followup_only=False, batch=None):
    pinned = provider == 'OpenRouter' and model != 'openrouter/free'
    if pinned and (model not in FREE_STAGE_MODELS or not followup_only
                   or url != 'https://openrouter.ai/api/v1/chat/completions'):
        return 'unapproved route, no request sent'
    if not key:
        return 'credential missing'
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json',
               'User-Agent': 'VIDRAKSH-provider-check/1.0'}
    schema = FOLLOWUP_SCHEMA if followup_only else SCHEMA
    prompt = FOLLOWUP_PROMPT if followup_only else PROMPT
    if batch is not None:
        prompt = FOLLOWUP_PROMPT.split('\n\n', 1)[0] + '\n\n' + '\n'.join(
            f'{i}. {summary}' for i, (_, summary) in enumerate(batch, 1))
    completion_limit = 1024 if followup_only else 2048
    if provider == 'OpenRouter' and followup_only:
        completion_limit = 3072
    if provider == 'Cloudflare Workers AI':
        completion_limit = 3072
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        'response_format': {
            'type': 'json_schema',
            'json_schema': {'name': 'report_readings', 'strict': True, 'schema': schema},
        },
        'max_completion_tokens': completion_limit,
        'temperature': 0,
    }
    if provider == 'Gemini':
        headers['x-goog-api-key'] = key
        payload = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
                   'generationConfig': {'responseMimeType': 'application/json', 'responseJsonSchema': schema,
                                        'maxOutputTokens': completion_limit, 'temperature': 0}}
    else:
        headers['Authorization'] = f'Bearer {key}'
        if provider == 'OpenRouter':
            payload['provider'] = {'max_price': {'prompt': 0, 'completion': 0}, 'require_parameters': True}
        elif provider == 'Groq':
            payload['reasoning_effort'] = 'low'
        else:
            payload['response_format'] = {'type': 'json_object'}
    request = Request(url, data=json.dumps(payload).encode(), headers=headers)
    quota = {}
    try:
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            result = json.load(response)
            if provider == 'Groq':
                for name in ('limit-requests', 'remaining-requests', 'limit-tokens', 'remaining-tokens'):
                    value = response.headers.get(f'x-ratelimit-{name}', '')
                    if value.isascii() and value.isdecimal():
                        quota[name] = value
                for name in ('reset-requests', 'reset-tokens'):
                    value = response.headers.get(f'x-ratelimit-{name}', '')
                    if len(value) <= 40 and re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?(?:ms|s|m|h|d))+', value):
                        quota[name] = value
    except HTTPError as error:
        return f'HTTP {error.code}'
    except ValueError:
        return 'response was not valid JSON'
    except (OSError, URLError) as error:
        if isinstance(getattr(error, 'reason', error), TimeoutError):
            return 'request timed out (60s timeout)'
        return 'connection failed'
    if not isinstance(result, dict) or result.get('error'):
        return 'endpoint returned an API error'
    reported = result.get('modelVersion' if provider == 'Gemini' else 'model')
    if pinned and reported != model:
        return 'unverified free model response'
    if isinstance(reported, str) and re.fullmatch(r'[a-zA-Z0-9._:/@-]{1,120}', reported):
        model = reported
    usage = result.get('usageMetadata' if provider == 'Gemini' else 'usage')
    def with_usage(*details):
        stats = list(details)
        if isinstance(usage, dict):
            names = ('promptTokenCount', 'candidatesTokenCount') if provider == 'Gemini' else ('prompt_tokens', 'completion_tokens')
            incoming, outgoing = (usage.get(name) for name in names)
            if all(type(n) is int and 0 <= n < 10**9 for n in (incoming, outgoing)):
                stats.append(f'{incoming} input, {outgoing} output tokens')
                if provider == 'OpenRouter':
                    breakdown = usage.get('completion_tokens_details')
                    count = breakdown.get('reasoning_tokens') if isinstance(breakdown, dict) else None
                    if type(count) is int and 0 <= count <= outgoing:
                        stats.append(f'{count} reasoning tokens included in output')
                if provider == 'Cloudflare Workers AI' and model.endswith('gemma-4-26b-a4b-it'):
                    neurons = (incoming * 9091 + outgoing * 27273) / 1_000_000
                    stats.append(f'{neurons:.2f} estimated neurons at published uncached rates')
        if quota:
            stats.append(', '.join(f'{k}={v}' for k, v in quota.items()))
        return '; '.join(stats)

    reason = None
    try:
        if provider == 'Gemini':
            answer = result['candidates'][0]
            reason = answer.get('finishReason')
            outputs = ''.join(part.get('text', '') for part in answer['content']['parts'] if not part.get('thought'))
        else:
            answer = result['choices'][0]
            reason = answer.get('finish_reason')
            outputs = answer['message']['content']
        if pinned and reason != 'stop':
            raise ValueError('Incomplete free model response')
        reading = json.loads(outputs)
        labels = [] if followup_only else reading['categories']
        stages = reading['stages']
        days = reading['incident_dates']
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        status = reason if reason in ('stop', 'length', 'STOP', 'MAX_TOKENS', 'SAFETY', 'content_filter') else 'unreported'
        return with_usage(f'{model}, unusable JSON response (finish: {status})')
    if (not followup_only and (not isinstance(labels, list) or len(labels) != len(REPORTS) or any(label not in LABELS for label in labels))
            or not isinstance(stages, list) or len(stages) != len(FOLLOWUPS) or any(stage not in STAGES for stage in stages)
            or not isinstance(days, list) or len(days) != len(FOLLOWUPS)
            or any(not valid_pilot_day(day) for day in days)):
        sizes = ', '.join(str(len(field)) if isinstance(field, list) else 'invalid' for field in (labels, stages, days))
        return with_usage(f'{model}, invalid pilot fields (categories, stages, dates: {sizes})')
    score = sum(label == answer for label, (_, _, answer) in zip(labels, REPORTS))
    stage_score = sum(stage == want for stage, (_, _, want, _) in zip(stages, FOLLOWUPS))
    known_dates = [(got, want) for got, (_, _, _, want) in zip(days, FOLLOWUPS) if want != 'unknown']
    unknown_dates = [got for got, (_, _, _, want) in zip(days, FOLLOWUPS) if want == 'unknown']
    date_score = sum(got == want for got, want in known_dates)
    withheld = sum(got == 'unknown' for got in unknown_dates)
    category_stat = '' if followup_only else f'{score}/{len(REPORTS)} categories, '
    stats = [f'{model}, {category_stat}{stage_score}/{len(FOLLOWUPS)} stages, '
             f'{date_score}/{len(known_dates)} stated dates, {withheld}/{len(unknown_dates)} unknown dates left unknown, one request']
    if batch is not None:
        from v4_capacity_sample import score_batch
        stats = [f'{model}, {len(batch)} structurally valid report readings in one request; '
                 + score_batch(batch, stages, days)]
        # Retain only validated outputs in cohort order for independent scoring.
        stats.append('stage/day=' + ','.join(f'{stage}/{day}' for stage, day in zip(stages, days)))
    return with_usage(*stats)


if __name__ == '__main__':
    accounts = os.environ
    followups = accounts.get('PHASE_A_FOLLOWUPS_ONLY') == 'true'
    batch = None
    if accounts.get('PHASE_A_CAPACITY') == 'true':
        from v4_capacity_sample import select_batch
        batch = select_batch()
        followups = True
    route = 'openrouter/free'
    results = {'OpenRouter': request_test('OpenRouter', route,
                                          'https://openrouter.ai/api/v1/chat/completions', accounts.get('OPENROUTER_API_KEY'),
                                          followup_only=followups, batch=batch)}
    if accounts.get('PHASE_A_FREE_CONFIRMED') == 'true':
        results['Groq'] = request_test('Groq', 'openai/gpt-oss-20b', 'https://api.groq.com/openai/v1/chat/completions',
                                      accounts.get('GROQ_API_KEY'), followup_only=followups, batch=batch)
        if batch is not None:
            previous = results['Groq']
            for extra in range(1, 4):
                if not groq_extra_allowed(previous):
                    break
                previous = request_test('Groq', 'openai/gpt-oss-20b', 'https://api.groq.com/openai/v1/chat/completions',
                                        accounts.get('GROQ_API_KEY'), followup_only=True, batch=select_batch(extra))
                results[f'Groq batch {extra + 1}'] = previous
        # Check the pinned live revision before a possible 60-second Cloudflare wait.
        gate = gemini_gate()
        results['Gemini'] = f'deferred ({gate}); no request sent'
        if gate == 'ready':
            url = f'https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent'
            results['Gemini'] = request_test('Gemini', GEMINI_MODEL, url, accounts.get('GEMINI_API_KEY'),
                                             followup_only=followups, batch=batch)
        account = accounts.get('CLOUDFARE_ACCOUNT_ID', '')
        results['Cloudflare Workers AI'] = 'account ID missing or invalid'
        if re.fullmatch(r'[0-9a-fA-F]{32}', account):
            url = f'https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions'
            results['Cloudflare Workers AI'] = request_test('Cloudflare Workers AI', '@cf/google/gemma-4-26b-a4b-it', url,
                                                             accounts.get('CLOUDFARE_API_KEY'), followup_only=followups, batch=batch)
    # Four cohort notices leave six provider notices before GitHub's display limit.
    if 'Gemini' in results:
        print(f"::notice title=Cloudflare and Gemini::Cloudflare {results['Cloudflare Workers AI']} | Gemini {results['Gemini']}")
    for provider, outcome in results.items():
        if provider in ('Cloudflare Workers AI', 'Gemini'):
            continue
        print(f'::notice title={provider} real-report category pilot::{outcome}')
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(summary).open('a', encoding='utf-8') as stream:
            stream.write('\n## Real-report category pilot\n\n')
            stream.writelines(f'- {provider}: {outcome}\n' for provider, outcome in results.items())
