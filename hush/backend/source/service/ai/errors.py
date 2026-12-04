"""Safe provider errors. Expose recognised error categories, never raw upstream content."""
import json
import socket
import urllib.error


class ProviderError(RuntimeError):
    def __init__(self, provider, code, message, status=None):
        self.provider, self.code, self.status = provider, code, status
        super().__init__(message)

    def public(self):
        return {'provider': self.provider, 'code': self.code,
                'http_status': self.status, 'message': str(self)}


def http_failure(provider, exc):
    status = exc.code
    messages = {
        400: ('invalid_request', 'rejected the request. Check model compatibility and request configuration.'),
        401: ('authentication_failed', 'rejected the API key. Check that the key is valid and belongs to the configured provider.'),
        402: ('billing_required', 'requires available credits or billing access.'),
        403: ('access_denied', 'denied access. Check key restrictions, project permissions and model access.'),
        404: ('not_found', 'could not find the endpoint or model. Check the base URL and model ID.'),
        429: ('rate_limited', 'rate limit or quota exceeded. Check usage limits and retry later.'),
    }
    code, message = messages.get(status, ('provider_unavailable', 'is temporarily unavailable. Retry later.') if status >= 500 else ('http_error', 'rejected the request. Check provider settings.'))
    # Inspect a bounded response only to classify known codes. Never expose a raw
    # provider message, arbitrary HTML, prompts, URLs or credentials in logs.
    try:
        raw = exc.read(8192)
        if status == 403 and provider == 'groq' and b'error code: 1010' in raw.lower():
            code, message = 'client_rejected', 'rejected the HTTP client at its network edge. Use a supported API client; contact Groq if it persists.'
        else:
            try:
                detail = json.loads(raw).get('error', {})
                upstream = detail.get('code') if isinstance(detail, dict) else None
                known = {
                    'model_permission_blocked_org': 'blocked this model at the organization level.',
                    'model_permission_blocked_project': 'blocked this model at the project level.',
                    'model_terms_required': 'requires acceptance of the model terms.',
                    'model_decommissioned': 'has retired this model; select a supported model.',
                    'model_not_found': 'could not find the requested model.',
                }
                if isinstance(upstream, str) and upstream in known:
                    code, message = upstream, known[upstream]
                elif provider == 'gemini' and isinstance(detail, dict) and detail.get('status') == 'PERMISSION_DENIED':
                    code, message = 'permission_denied', 'denied generation access. Check the Gemini API key and project permissions.'
            except (ValueError, TypeError, AttributeError):
                pass
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        exc.close()
    return ProviderError(provider, code, f'{provider} HTTP {status}: {message}', status)


def network_failure(provider, exc):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return ProviderError(provider, 'timeout', f'{provider} request timed out. Check connectivity or try again.')
    return ProviderError(provider, 'network_error', f'Could not connect to {provider}. Check internet access and the API endpoint.')


def public_failure(exc):
    if isinstance(exc, ProviderError):
        return exc.public()
    if isinstance(exc, TimeoutError):
        return {'code': 'timeout', 'message': 'The model operation timed out. Try again.'}
    return {'code': 'invalid_model_output', 'message': 'The model returned an unusable response or the operation failed. Try again and check provider configuration.'}
