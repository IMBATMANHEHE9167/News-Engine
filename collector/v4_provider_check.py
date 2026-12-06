"""Check metadata endpoints without starting inference or logging response bodies."""
import os
import re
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
    print('## Provider metadata checks')
    print()
    print('| Provider | Metadata response |')
    print('| --- | --- |')
    print(f'| Cloudflare Workers AI | {cloudflare} |')
    groq = check('https://api.groq.com/openai/v1/models', os.environ.get('GROQ_API_KEY'))
    print(f'| Groq | {groq} |')
    router = check('https://openrouter.ai/api/v1/key', os.environ.get('OPENROUTER_API_KEY'))
    print(f'| OpenRouter | {router} |')
