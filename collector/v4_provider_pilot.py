"""A one-request pilot using de-identified facts from hand-checked real reports."""
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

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
)
LABELS = sorted({label for _, _, label in REPORTS} | {'none'})


def openrouter(key):
    if not key:
        return 'credential missing'
    prompt = (
        'Classify each Pune news report by the reported conduct. Use fraud for offline deception, cyber for '
        'a digital deception, bribery for a bribe involving an entrusted role, and extortion for a demand '
        'backed by a threat. Use intoxicants for seizures of drugs, illicit liquor or banned tobacco. '
        'Use none for no incident. Return category labels in the order given.\n\n'
        + '\n'.join(f'{n}. {report}' for n, (_, report, _) in enumerate(REPORTS, 1))
    )
    payload = {
        'model': 'openrouter/free',
        'messages': [{'role': 'user', 'content': prompt}],
        'provider': {'max_price': {'prompt': 0, 'completion': 0}, 'require_parameters': True},
        'response_format': {
            'type': 'json_schema',
            'json_schema': {
                'name': 'report_categories',
                'strict': True,
                'schema': {
                    'type': 'object',
                    'properties': {'categories': {'type': 'array', 'items': {'type': 'string', 'enum': LABELS}}},
                    'required': ['categories'],
                    'additionalProperties': False,
                },
            },
        },
        'max_completion_tokens': 768,
        'temperature': 0,
    }
    request = Request('https://openrouter.ai/api/v1/chat/completions', data=json.dumps(payload).encode(),
                      headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=60) as response:
            result = json.load(response)
    except HTTPError as error:
        return f'HTTP {error.code}'
    except (OSError, URLError, ValueError):
        return 'no usable API response'
    if not isinstance(result, dict) or result.get('error'):
        return 'endpoint returned an API error'
    model = result.get('model')
    model = model if isinstance(model, str) and re.fullmatch(r'[a-zA-Z0-9._:/-]{1,90}', model) else 'unreported model'
    try:
        labels = json.loads(result['choices'][0]['message']['content'])['categories']
        if not isinstance(labels, list) or len(labels) != len(REPORTS) or any(label not in LABELS for label in labels):
            return f'{model}, invalid category response'
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return f'{model}, invalid category response'
    correct = sum(label == answer for label, (_, _, answer) in zip(labels, REPORTS))
    return f'{model}, {correct}/{len(REPORTS)} matched hand-checked categories, one request'


if __name__ == '__main__':
    outcome = openrouter(os.environ.get('OPENROUTER_API_KEY'))
    print(f'::notice title=OpenRouter real-report category pilot::{outcome}')
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(summary).open('a', encoding='utf-8') as stream:
            stream.write(f'\n## OpenRouter real-report category pilot\n\n{outcome}\n')
