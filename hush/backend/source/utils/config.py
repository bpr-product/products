"""HUSH configuration; root .env plus non-empty process environment overrides."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[3]
ENV_PATH = ROOT / '.env'

PROVIDERS = {
    'groq': ('api.groq.com', '/openai/v1'),
    'openrouter': ('openrouter.ai', '/api/v1'),
    'openai': ('api.openai.com', '/v1'),
    'gemini': ('generativelanguage.googleapis.com', '/v1beta/openai'),
}


def normalize_base(value):
    base = (value or '').strip().rstrip('/')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')].rstrip('/')
    return base


def provider_name(base):
    try:
        host = urlsplit(base).hostname
    except ValueError:
        return 'custom'
    return next((name for name, (h, _) in PROVIDERS.items() if h == host), 'custom')


def key_provider(key):
    # Recognise unambiguous provider prefixes only. Unknown formats are allowed;
    # a prefix cannot prove that a credential is active or authorised.
    for prefixes, provider in [
        (('gsk_',), 'groq'), (('sk-or-',), 'openrouter'),
        (('sk-proj-', 'sk-svcacct-'), 'openai'), (('AIza', 'AQ.'), 'gemini'),
        (('sk-ant-',), 'anthropic'), (('nvapi-',), 'nvidia'),
    ]:
        if key.startswith(prefixes):
            return provider
    return None


def is_placeholder(value):
    return not value or value.lower().startswith(('your_', 'your-', 'replace_me', 'replace-with', '<'))


def load_settings(path, environ):
    """Select settings without printing credentials or mutating os.environ.

    Non-empty shell values override the same .env variable. An empty canonical
    setting cannot hide a usable legacy alias. Conflicts are reported by name.
    """
    file_values = dotenv_values(path, interpolate=False) if path.is_file() else {}
    warnings, sources = [], {}
    def pick(*names, default=''):
        candidates = []
        for name in names:
            shell = (environ.get(name) or '').strip()
            local = (file_values.get(name) or '').strip()
            if shell and local and shell != local:
                warnings.append(f'{name}: process environment overrides .env. Check for stale shell settings.')
            if shell or local:
                candidates.append((name, shell or local, 'process environment' if shell else '.env'))
        if not candidates:
            return default
        name, value, source = candidates[0]
        sources[names[0]] = f'{name} ({source})'
        if any(other != value for _, other, _ in candidates[1:]):
            warnings.append(f'{names[0]}: conflicting aliases; using {name}. Remove outdated aliases.')
        return value

    requested_provider = pick('LLM_PROVIDER').lower()
    if requested_provider in PROVIDERS:
        host, path_suffix = PROVIDERS[requested_provider]
        default_url = f'https://{host}{path_suffix}'
    else:
        default_url = 'https://openrouter.ai/api/v1'  # existing installations
    base = normalize_base(pick('LLM_BASE_URL', 'OPENAI_BASE_URL', default=default_url))
    name = provider_name(base)
    aliases = {'groq': ('GROQ_API_KEY',), 'openrouter': ('OPENROUTER_API_KEY',),
               'gemini': ('GEMINI_API_KEY', 'GOOGLE_API_KEY'), 'openai': ()}
    key = pick('LLM_API_KEY', *aliases.get(name, ()), 'OPENAI_API_KEY')
    return {
        'DATABASE_URL': pick('DATABASE_URL'),
        'CHECKPOINT_DATABASE_URL': pick('CHECKPOINT_DATABASE_URL'),
        'DB_NAMESPACE': pick('HUSH_DB_NAMESPACE', default='hush_v2'),
        'BASE_URL': base, 'API_KEY': key,
        'MODEL': pick('LLM_MODEL', 'MODEL', default='openai/gpt-oss-20b' if name == 'groq' else ''),
        'LLM_PROVIDER': requested_provider,
        'LLM_DISABLE_REASONING': pick('LLM_DISABLE_REASONING', default='false').lower() == 'true',
        'LLM_REASONING_EFFORT': pick('LLM_REASONING_EFFORT', default='low').lower(),
        'EMBEDDINGS': pick('MEMORY_EMBEDDINGS', default='on').lower(),
        'GEMINI_API_KEY': pick('GEMINI_API_KEY', 'GOOGLE_API_KEY'),
        'SEMANTIC_MIN': float(pick('SEMANTIC_MIN', default='0.5')),
        'EMBED_TIMEOUT': float(pick('EMBED_TIMEOUT_SECONDS', default='12')),
        'REQUEST_TIMEOUT': float(pick('HUSH_REQUEST_TIMEOUT_SECONDS', default='45')),
        'APP_URL': pick('APP_URL', default='http://localhost:5173').rstrip('/'),
        'CREDENTIAL_KEYS': pick('CREDENTIAL_KEYS'),
        'GOOGLE_CLIENT_ID': pick('GOOGLE_CLIENT_ID'),
        'GOOGLE_CLIENT_SECRET': pick('GOOGLE_CLIENT_SECRET'),
        'SMTP_HOST': pick('SMTP_HOST'),
        'SMTP_PORT': int(pick('SMTP_PORT', default='587')),
        'SMTP_SECURITY': pick('SMTP_SECURITY', default='starttls'),
        'SMTP_USERNAME': pick('SMTP_USERNAME'),
        'SMTP_PASSWORD': pick('SMTP_PASSWORD'),
        'MAIL_FROM': pick('MAIL_FROM'),
        'PASSWORD_BREACH_CHECK': pick('PASSWORD_BREACH_CHECK', default='on') == 'on',
        'SESSION_HOURS': int(pick('SESSION_HOURS', default='12')),
        'SESSION_IDLE_MINUTES': int(pick('SESSION_IDLE_MINUTES', default='60')),
        'REAUTH_MINUTES': int(pick('REAUTH_MINUTES', default='10')),
        'AUTH_RATE_WINDOW_SECONDS': int(pick('AUTH_RATE_WINDOW_SECONDS', default='900')),

        'GMAIL_CLIENT_ID': pick('GMAIL_CLIENT_ID'),
        'GMAIL_CLIENT_SECRET': pick('GMAIL_CLIENT_SECRET'),
        'CALENDAR_CLIENT_ID': pick('CALENDAR_CLIENT_ID'),
        'CALENDAR_CLIENT_SECRET': pick('CALENDAR_CLIENT_SECRET'),
        'GITHUB_CLIENT_ID': pick('GITHUB_CLIENT_ID'),
        'GITHUB_CLIENT_SECRET': pick('GITHUB_CLIENT_SECRET'),
        'GITHUB_APP_SLUG': pick('GITHUB_APP_SLUG'),
        # Legacy flags kept for compatibility with existing installations; normal Ask no longer uses them.
        'AGENTIC_ASK': pick('HUSH_AGENTIC_ASK', default='on').lower() == 'on',
        'TOOL_ENGINE': pick('HUSH_TOOL_ENGINE', default='auto').lower(),
        'CONFIG_WARNINGS': list(dict.fromkeys(warnings)), 'CONFIG_SOURCES': sources,
    }


globals().update(load_settings(ENV_PATH, os.environ))
EMBED_MODEL = 'gemini-embedding-001'
EMBED_DIM = 768


def llm_issues():
    """Safe configuration diagnostics, evaluated against the effective settings."""
    issues = []
    name = provider_name(BASE_URL)
    try:
        parsed = urlsplit(BASE_URL)
        host = parsed.hostname
        _ = parsed.port
        if not host or parsed.scheme not in ('http', 'https') or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError
        if parsed.scheme != 'https' and host not in ('localhost', '127.0.0.1', '::1'):
            raise ValueError
        if name in PROVIDERS and (parsed.scheme != 'https' or parsed.path != PROVIDERS[name][1] or parsed.port not in (None, 443)):
            issues.append(f'Incorrect LLM_BASE_URL for {name}. Use https://{PROVIDERS[name][0]}{PROVIDERS[name][1]}.')
    except (ValueError, TypeError):
        issues.append('LLM_BASE_URL must be a valid HTTPS API base URL without embedded credentials, query parameters or fragments (local HTTP is allowed).')
    if LLM_PROVIDER and (LLM_PROVIDER not in (*PROVIDERS, 'custom') or LLM_PROVIDER != name):
        issues.append('LLM_PROVIDER does not match LLM_BASE_URL. Set both to the same provider or remove LLM_PROVIDER.')
    if is_placeholder(API_KEY):
        issues.append('Set a valid LLM_API_KEY in the project root .env.')
    elif any(c.isspace() for c in API_KEY):
        issues.append('LLM_API_KEY contains whitespace. Check the key in .env.')
    else:
        key_kind = key_provider(API_KEY)
        if key_kind and name != 'custom' and key_kind != name:
            issues.append(f'LLM API key appears to be for {key_kind}, but LLM_BASE_URL points to {name}. Use a matching provider and key.')
    if is_placeholder(MODEL):
        issues.append('Set LLM_MODEL to a model available from the selected provider.')
    if name == 'groq' and MODEL.startswith('openai/gpt-oss-') and LLM_REASONING_EFFORT not in ('low', 'medium', 'high'):
        issues.append('Groq GPT-OSS requires LLM_REASONING_EFFORT=low, medium or high.')
    return issues


def embedding_issues():
    if EMBEDDINGS == 'off':
        return ['Semantic search disabled by configuration.']
    if EMBEDDINGS != 'on':
        return ['MEMORY_EMBEDDINGS must be on or off.']
    if is_placeholder(GEMINI_API_KEY):
        return ['Set GEMINI_API_KEY to enable semantic retrieval.']
    if any(c.isspace() for c in GEMINI_API_KEY):
        return ['GEMINI_API_KEY contains whitespace.']
    kind = key_provider(GEMINI_API_KEY)
    if kind and kind != 'gemini':
        return ['GEMINI_API_KEY appears to belong to another provider. Use a Google Gemini API key.']
    return []


def safe_config():
    # No URLs containing credentials, key values, file contents or database URLs.
    return {'provider': provider_name(BASE_URL), 'model': MODEL,
            'configured': not llm_issues(), 'issues': llm_issues(),
            'warnings': CONFIG_WARNINGS, 'sources': CONFIG_SOURCES,
            'embedding_configured': not embedding_issues(), 'embedding_issues': embedding_issues()}


def namespace(value: str) -> str:
    if not re.fullmatch(r'hush_[a-z0-9_]{1,32}', value):
        raise ValueError('HUSH_DB_NAMESPACE must start with hush_ and contain only lowercase letters, digits and underscores (max 37 characters).')
    return value
