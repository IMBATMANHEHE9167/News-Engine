"""One free inference request to establish connectivity and basic format handling."""
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from v4_provider_check import NoRedirect


EXPECTED = ['new_incident', 'court_or_bail', 'arrest_multiple']
PROMPT = """Classify each fictional headline, in order. Return only a JSON array of three strings.
Choose from new_incident, court_or_bail, arrest_multiple.
1. A driver was injured in a crash on Monday.
2. A court rejected bail in a fraud case filed in 2019.
3. Police said an arrest solved six separate theft cases."""


def smoke(key):
    if not key:
        return 'credential missing'
    payload = {
        'model': 'openrouter/free',
        'messages': [{'role': 'user', 'content': PROMPT}],
        'provider': {'max_price': {'prompt': 0, 'completion': 0}},
        'max_completion_tokens': 128,
        'temperature': 0,
    }
    request = Request('https://openrouter.ai/api/v1/chat/completions', data=json.dumps(payload).encode(),
                      headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=45) as response:
            result = json.load(response)
    except HTTPError as error:
        return f'HTTP {error.code}'
    except (OSError, URLError, ValueError):
        return 'no usable API response'
    try:
        labels = json.loads(result['choices'][0]['message']['content'])
        if not isinstance(labels, list) or len(labels) != len(EXPECTED):
            return 'response did not match the requested format'
    except (IndexError, KeyError, TypeError, ValueError):
        return 'response did not match the requested format'
    model = result.get('model')
    model = model if isinstance(model, str) and re.fullmatch(r'[a-zA-Z0-9._:/-]{1,90}', model) else 'unreported'
    score = sum(actual == expected for actual, expected in zip(labels, EXPECTED))
    return f'{model}, {score}/{len(EXPECTED)} fictional labels matched'


if __name__ == '__main__':
    print(f'::notice title=OpenRouter free smoke test::{smoke(os.environ.get("OPENROUTER_API_KEY"))}')
