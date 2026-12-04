"""Test the configured LLM and optionally select a verified Gemini alternative.

Only synthetic prompts are sent. No database access. The .env is changed only
when a replacement passes the test and the user explicitly allows that provider.
"""
import argparse
import os
import re
import tempfile
from pathlib import Path

from backend.source.service.ai.errors import ProviderError
from backend.source.service.ai.provider import complete, probe_completion
from backend.source.utils import config
from backend.source.utils.text import parse_json


def verified(text):
    try:
        return parse_json(text).get('ok') is True
    except (ValueError, TypeError, AttributeError, KeyError):
        return False


def update_env(path: Path, settings):
    """Replace only named keys, preserving other settings and comments."""
    original = path.read_text(encoding='utf-8-sig') if path.exists() else ''
    key_pattern = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=')
    lines = []
    for line in original.splitlines():
        match = key_pattern.match(line)
        if not match or match.group(1) not in settings:
            lines.append(line)
    lines.extend(['', '# Verified LLM configuration'])
    lines.extend(f'{key}={value}' for key, value in settings.items())
    fd, name = tempfile.mkstemp(prefix='.hush-env-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            file.write('\n'.join(lines) + '\n')
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-gemini', action='store_true',
                        help='If current provider fails, test Gemini and switch .env on success. Future chat context will then be sent to Gemini.')
    args = parser.parse_args(argv)
    name = config.provider_name(config.BASE_URL)
    print(f'Testing configured LLM: {name} / {config.MODEL}')
    try:
        result = complete([{'role': 'user', 'content': 'Return only JSON: {"ok": true}'}],
                          max_tokens=200, temperature=0, timeout=20, json_mode=True)
        if verified(result):
            print('LLM: OK. Existing .env retained. Start HUSH.')
            return 0
        print('LLM ERROR: JSON verification failed.')
    except ProviderError as exc:
        print(f'LLM ERROR [{exc.code}]: {exc}')
    if not args.allow_gemini or name == 'gemini':
        print('No configuration changed. Check provider permissions, or use --allow-gemini to test an alternative.')
        return 1
    # Do not write a configuration that would immediately be overridden by the shell.
    changed_keys = ('LLM_PROVIDER', 'LLM_BASE_URL', 'LLM_MODEL', 'LLM_API_KEY',
                    'LLM_REASONING_EFFORT', 'LLM_DISABLE_REASONING')
    overrides = [key for key in changed_keys if os.environ.get(key, '').strip()]
    if overrides:
        print('Remove these stale process-environment overrides, then rerun:', ', '.join(overrides))
        return 1
    if config.is_placeholder(config.GEMINI_API_KEY):
        print('No Gemini API key configured. No changes made.')
        return 1
    print('Testing Gemini with synthetic data only. On success, future LLM requests will use Gemini.')
    for model in ('gemini-3.5-flash-lite', 'gemini-3.8-flash'):
        try:
            if not verified(probe_completion('gemini', model, config.GEMINI_API_KEY)):
                print(f'Gemini {model}: JSON verification failed.')
                continue
        except ProviderError as exc:
            print(f'Gemini {model} ERROR [{exc.code}]: {exc}')
            if exc.code in ('authentication_failed', 'permission_denied', 'billing_required', 'network_error', 'configuration_error'):
                break
            continue
        # Reuse the configured Gemini key without copying or printing it.
        updates = {'LLM_PROVIDER': 'gemini',
                   'LLM_BASE_URL': 'https://generativelanguage.googleapis.com/v1beta/openai',
                   'LLM_MODEL': model, 'LLM_API_KEY': '',
                   'LLM_REASONING_EFFORT': 'low', 'LLM_DISABLE_REASONING': 'false'}
        # An old OPENAI_API_KEY alias is lower precedence than GEMINI_API_KEY.
        update_env(config.ENV_PATH, updates)
        print(f'LLM: OK; .env updated to Gemini / {model}. Start HUSH in a new process.')
        return 0
    print('No generation provider passed. The .env and database were not modified.')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
