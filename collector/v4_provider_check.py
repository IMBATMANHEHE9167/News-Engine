"""Check metadata endpoints without running inference or disclosing credentials."""
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


GROQ_MODELS = 'https://api.groq.com/openai/v1/models'
GROQ_ERROR_CODES = {
    'invalid_api_key': 'invalid API key',
    'permissions_error': 'permission denied',
    'model_permission_blocked_org': 'model blocked by organization',
    'model_permission_blocked_project': 'model blocked by project',
    'model_terms_required': 'model terms require acceptance',
    'organization_restricted': 'organization restricted',
    'organization_not_active': 'organization inactive',
    'project_not_found': 'project unavailable',
    'ip_not_allowed': 'source IP is restricted',
    'unsupported_country_region_territory': 'region restricted',
    'authentication_error': 'authentication denied',
}


def groq_response(secret=None, *, accept=True, agent=True):
    """Return only recognized error categories and safe response metadata."""
    headers = {}
    if accept:
        headers['Accept'] = 'application/json'
    if agent:
        headers['User-Agent'] = 'VIDRAKSH-provider-check/1.0'
    if secret is not None:
        headers['Authorization'] = f'Bearer {secret}'
    try:
        with build_opener(NoRedirect()).open(Request(GROQ_MODELS, headers=headers), timeout=15) as response:
            return f'HTTP {response.status}'
    except HTTPError as error:
        status = f'HTTP {error.code}'
        if error.headers.get('cf-mitigated') == 'challenge':
            return f'{status}, upstream challenge'
        if error.headers.get_content_type() != 'application/json':
            return f'{status}, non-JSON response'
        try:
            payload = json.loads(error.read(8192))
        except (OSError, ValueError, UnicodeError):
            return f'{status}, unreadable error response'
        detail = payload.get('error') if isinstance(payload, dict) else None
        if isinstance(detail, dict):
            for value in (detail.get('code'), detail.get('type')):
                if isinstance(value, str) and value in GROQ_ERROR_CODES:
                    return f'{status}, {GROQ_ERROR_CODES[value]}'
        return f'{status}, unclassified API error'
    except (OSError, URLError, ValueError):
        return 'request failed'


def groq_diagnostic(secret, compare=False):
    if not secret:
        return 'credential missing'
    if not secret.startswith('gsk_') or not re.fullmatch(r'gsk_[A-Za-z0-9_-]+', secret):
        return 'credential format unexpected'
    result = groq_response(secret)
    if compare:
        original = groq_response(secret, accept=False, agent=False)
        if result.startswith('HTTP 200') and original.startswith('HTTP 403'):
            accept_only = groq_response(secret, agent=False)
            agent_only = groq_response(secret, accept=False)
            return f'{result}; original: {original}; Accept only: {accept_only}; User-Agent only: {agent_only}'
        return f'{result}; original: {original}; unauthenticated control: {groq_response()}'
    if not result.startswith(('HTTP 401', 'HTTP 403')):
        return result
    return f'{result}; unauthenticated control: {groq_response()}'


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
    groq = groq_diagnostic(os.environ.get('GROQ_API_KEY'), compare=os.environ.get('GROQ_COMPARE_HEADERS') == 'true')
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
