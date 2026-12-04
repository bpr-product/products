"""OpenAI-compatible chat completions, with provider-aware GPT-OSS settings."""
import json
import urllib.error
import urllib.request
from backend.source.service.ai.errors import ProviderError, http_failure, network_failure
from backend.source.utils import config, metrics


def complete(messages, max_tokens=500, temperature=0.2, timeout=25, json_mode=False):
    name = config.provider_name(config.BASE_URL)
    issues = config.llm_issues()
    if issues:
        raise ProviderError(name, 'configuration_error', ' '.join(issues))
    return _request_completion(name, config.BASE_URL, config.API_KEY, config.MODEL,
                               messages, max_tokens, temperature, timeout, json_mode,
                               config.LLM_REASONING_EFFORT, config.LLM_DISABLE_REASONING)


def probe_completion(provider, model, api_key, timeout=20):
    """Test a known provider using synthetic data only, without changing settings."""
    if provider not in ('groq', 'gemini') or config.is_placeholder(api_key):
        raise ProviderError(provider, 'configuration_error', 'Missing or unsupported provider configuration.')
    kind = config.key_provider(api_key)
    if kind and kind != provider:
        raise ProviderError(provider, 'configuration_error', 'API key does not match provider.')
    host, path = config.PROVIDERS[provider]
    return _request_completion(provider, f'https://{host}{path}', api_key, model,
                               [{'role': 'user', 'content': 'Return only JSON: {"ok": true}'}],
                               200, 0, timeout, True, 'low', False)


def _request_completion(name, base_url, api_key, model, messages, max_tokens,
                        temperature, timeout, json_mode, reasoning_effort, disable_reasoning):
    payload = {'model': model, 'messages': messages, 'temperature': temperature}
    if name == 'groq':
        payload['max_completion_tokens'] = max_tokens
        if model.startswith('openai/gpt-oss-'):
            payload.update(max_completion_tokens=max_tokens + 1024,
                           reasoning_effort=reasoning_effort, include_reasoning=False)
    elif name == 'gemini':
        payload['max_tokens'] = max_tokens + 2048
        if model.startswith(('gemini-3', 'gemini-2.5')):
            payload['reasoning_effort'] = 'low'
    else:
        payload['max_tokens'] = max_tokens
        if name == 'openrouter' and disable_reasoning:
            payload['reasoning'] = {'effort': 'none'}
    if json_mode and name in ('groq', 'gemini', 'openai', 'openrouter'):
        payload['response_format'] = {'type': 'json_object'}
    # Identify the actual application rather than inheriting Python-urllib's default.
    # This is not a browser impersonation or a bypass of provider permissions.
    req = urllib.request.Request(f'{base_url}/chat/completions', data=json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'User-Agent': 'HUSH/2.0 (Python API client)',
                                          'Authorization': f'Bearer {api_key}'}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise http_failure(name, exc) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise network_failure(name, exc) from None
    except (ValueError, UnicodeError):
        raise ProviderError(name, 'invalid_response', f'{name} returned a non-JSON API response.') from None
    if not isinstance(data, dict):
        raise ProviderError(name, 'invalid_response', f'{name} returned an invalid API response.')
    if metrics.current():
        metrics.current().report(data.get('usage'))
    try:
        choice = data['choices'][0]
        content = choice['message']['content']
        if choice.get('finish_reason') == 'length':
            raise ProviderError(name, 'output_truncated', f'{name} reached the completion token limit. Try a shorter input or increase the output budget.')
        if not isinstance(content, str) or not content.strip():
            raise ProviderError(name, 'empty_response', f'{name} returned no usable answer. Check model compatibility and token limits.')
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError(name, 'invalid_response', f'{name} returned no usable chat completion.') from None
    return content
