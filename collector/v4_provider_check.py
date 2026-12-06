"""Check metadata endpoints without starting inference or logging response bodies."""
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check(url, secret):
    if not secret:
        return 'credential missing'
    request = Request(url, headers={'Authorization': f'Bearer {secret}'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=15) as response:
            return f'HTTP {response.status}'
    except HTTPError as error:
        return f'HTTP {error.code}'
    except (OSError, URLError, ValueError):
        return 'request failed'


if __name__ == '__main__':
    account = os.environ.get('CLOUDFARE_ACCOUNT_ID', '')
    cloudflare = 'account ID missing or invalid'
    if re.fullmatch(r'[0-9a-fA-F]{32}', account):
        url = f'https://api.cloudflare.com/client/v4/accounts/{account}/ai/models/search'
        cloudflare = check(url, os.environ.get('CLOUDFARE_API_KEY'))
    groq = check('https://api.groq.com/openai/v1/models', os.environ.get('GROQ_API_KEY'))
    router = check('https://openrouter.ai/api/v1/key', os.environ.get('OPENROUTER_API_KEY'))
    results = {'Cloudflare Workers AI': cloudflare, 'Groq': groq, 'OpenRouter': router}
    lines = ['## Provider metadata checks', '', '| Provider | Metadata response |', '| --- | --- |']
    lines.extend(f'| {provider} | {status} |' for provider, status in results.items())
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(summary).open('a', encoding='utf-8') as file:
            file.write('\n'.join(lines) + '\n')
        for provider, status in results.items():
            print(f'::notice title={provider} metadata check::{status}')
    else:
        print('\n'.join(lines))
