"""Provider/config regression checks; all requests are mocked, no credentials needed."""
import io
import json
from contextlib import ExitStack, contextmanager
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
import pytest
from backend.source.service.ai import provider
from backend.source.service.ai.embeddings import Embedder
from backend.source.service.ai.errors import ProviderError
from backend.source.service.memory.ingestion import _extract
from backend.source.utils import config, metrics


@contextmanager
def settings(**overrides):
    values = dict(BASE_URL='https://api.groq.com/openai/v1', API_KEY='gsk_synthetic_test',
                  MODEL='openai/gpt-oss-20b', LLM_PROVIDER='', LLM_REASONING_EFFORT='low',
                  LLM_DISABLE_REASONING=False, EMBEDDINGS='on', GEMINI_API_KEY='test-embedding-key')
    values.update(overrides)
    with ExitStack() as stack:
        for name, value in values.items():
            stack.enter_context(patch.object(config, name, value))
        yield


def test_actual_mismatch_is_blocked_before_request():
    with settings(BASE_URL='https://openrouter.ai/api/v1'), patch('urllib.request.urlopen') as send:
        with pytest.raises(ProviderError) as error:
            provider.complete([{'role':'user','content':'synthetic'}])
        assert error.value.code == 'configuration_error'
        assert 'groq' in str(error.value) and 'openrouter' in str(error.value)
        assert 'gsk_synthetic_test' not in str(error.value)
        send.assert_not_called()


def test_groq_gpt_oss_json_payload_and_budget():
    raw = {'choices': [{'message': {'content': '{"facts":[]}'}, 'finish_reason': 'stop'}]}
    with settings(), patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(raw).encode())) as send:
        assert json.loads(provider.complete([], max_tokens=900, json_mode=True)) == {'facts': []}
        request = send.call_args.args[0]
        assert request.full_url == 'https://api.groq.com/openai/v1/chat/completions'
        assert request.get_header('Authorization') == 'Bearer gsk_synthetic_test'
        body = json.loads(request.data)
        assert body['model'] == 'openai/gpt-oss-20b'
        assert body['reasoning_effort'] == 'low'
        assert body['include_reasoning'] is False
        assert body['max_completion_tokens'] > 900 and 'max_tokens' not in body
        assert body['response_format'] == {'type': 'json_object'}
        assert 'reasoning' not in body


@pytest.mark.parametrize('status,code', [(401,'authentication_failed'), (402,'billing_required'),
                                        (403,'access_denied'), (404,'not_found'), (429,'rate_limited'), (503,'provider_unavailable')])
def test_safe_http_errors(status, code):
    err = HTTPError('https://api.groq.com/openai/v1/chat/completions', status,
                    'private-error-description', {}, io.BytesIO(b'private-response-body'))
    with settings(), patch('urllib.request.urlopen', side_effect=err) as send:
        with pytest.raises(ProviderError) as error:
            provider.complete([])
        assert error.value.code == code and error.value.status == status
        assert 'private-' not in str(error.value) and 'gsk_synthetic_test' not in str(error.value)
        assert send.call_count == 1  # never repeat authentication failures


@pytest.mark.parametrize('raw,code', [
    (b'{"choices":[{"message":{"content":null}}]}','empty_response'),
    (b'{"choices":[{"message":{"content":"{}"},"finish_reason":"length"}]}','output_truncated'),
    (b'{"error":{"message":"private"}}','invalid_response'),
    (b'not JSON','invalid_response'),
])
def test_invalid_completion_never_looks_successful(raw, code):
    with settings(), patch('urllib.request.urlopen', return_value=io.BytesIO(raw)):
        with pytest.raises(ProviderError) as error:
            provider.complete([])
        assert error.value.code == code


def test_network_error_does_not_expose_details():
    with settings(), patch('urllib.request.urlopen', side_effect=URLError('private-details')):
        with pytest.raises(ProviderError) as error:
            provider.complete([])
        assert error.value.code == 'network_error'
        assert 'private-details' not in str(error.value)


def test_legacy_aliases_used_if_new_keys_are_blank(tmp_path):
    env = tmp_path / '.env'
    env.write_text('LLM_BASE_URL=\nOPENAI_BASE_URL=https://api.groq.com/openai/v1/\n'
                   'LLM_API_KEY=\nGROQ_API_KEY=gsk_test\nLLM_MODEL=\nMODEL=openai/gpt-oss-20b\n'
                   'GEMINI_API_KEY=\nGOOGLE_API_KEY=test-google\n')
    actual = config.load_settings(env, {})
    assert actual['BASE_URL'] == 'https://api.groq.com/openai/v1'
    assert actual['API_KEY'] == 'gsk_test'
    assert actual['MODEL'] == 'openai/gpt-oss-20b'
    assert actual['GEMINI_API_KEY'] == 'test-google'
    assert actual['CONFIG_SOURCES']['LLM_API_KEY'] == 'GROQ_API_KEY (.env)'


def test_shell_override_and_conflict_report_never_contains_keys(tmp_path):
    env = tmp_path / '.env'
    env.write_text('LLM_API_KEY=gsk_file\nOPENAI_API_KEY=gsk_legacy\nLLM_BASE_URL=https://api.groq.com/openai/v1\n')
    actual = config.load_settings(env, {'LLM_API_KEY': 'gsk_shell'})
    assert actual['API_KEY'] == 'gsk_shell'
    assert 'overrides .env' in str(actual['CONFIG_WARNINGS'])
    assert 'conflicting aliases' in str(actual['CONFIG_WARNINGS'])
    assert not any(value in str(actual['CONFIG_WARNINGS']) for value in ('gsk_file','gsk_legacy','gsk_shell'))
    with settings():
        assert 'gsk_synthetic_test' not in str(config.safe_config())


def test_explicit_provider_defaults_to_its_endpoint(tmp_path):
    env = tmp_path / '.env'
    env.write_text('LLM_PROVIDER=groq\nGROQ_API_KEY=gsk_test\n')
    actual = config.load_settings(env, {})
    assert actual['BASE_URL'] == 'https://api.groq.com/openai/v1'
    assert actual['API_KEY'] == 'gsk_test' and actual['MODEL'] == 'openai/gpt-oss-20b'


def test_full_completion_path_is_normalized(tmp_path):
    env = tmp_path / '.env'
    env.write_text('LLM_BASE_URL=https://api.groq.com/openai/v1/chat/completions/\n')
    assert config.load_settings(env, {})['BASE_URL'] == 'https://api.groq.com/openai/v1'


def test_invalid_known_provider_url_is_rejected():
    with settings(BASE_URL='https://api.groq.com/wrong'), patch('urllib.request.urlopen') as send:
        with pytest.raises(ProviderError, match='Incorrect LLM_BASE_URL'):
            provider.complete([])
        send.assert_not_called()


def test_embedding_auth_failure_preserves_lexical_fallback_and_safe_details():
    err = HTTPError('https://generativelanguage.googleapis.com/v1beta', 401, 'private', {}, io.BytesIO(b'private'))
    with settings(), metrics.metering() as meter, patch('urllib.request.urlopen', side_effect=err):
        emb = Embedder()
        assert emb.embed_one('synthetic') is None
        assert not emb.verified
        assert 'HTTP 401' in emb.error and 'Keyword retrieval remains available' in emb.error
        assert 'private' not in emb.error
        assert meter.issues[0]['code'] == 'authentication_failed'


def test_extraction_marks_failed_without_writing_fact_or_logging_secret(caplog):
    repo, search = MagicMock(), MagicMock()
    failure = ProviderError('groq', 'authentication_failed', 'groq HTTP 401: rejected the API key.', 401)
    with metrics.metering() as meter, patch('backend.source.service.memory.ingestion.related_previous_facts', return_value=([], 'none')), patch('backend.source.service.memory.ingestion.propose_facts', side_effect=failure):
        _extract(repo, search, MagicMock(), None, 'synthetic-id', '2026-12-01', 'chat', 'My editor is VS Code.', 'My editor is VS Code.', 'My editor is VS Code.', False)
        repo.set_extraction.assert_called_once_with('synthetic-id', 'failed')
        repo.add_fact.assert_not_called()
        assert meter.issues[0]['stage'] == 'extraction' and meter.issues[0]['http_status'] == 401
        assert 'HTTP 401' in caplog.text


def test_identified_client_and_llama_json_mode():
    raw = b'{"choices":[{"message":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}]}'
    with settings(MODEL='llama-3.3-70b-versatile'), patch('urllib.request.urlopen', return_value=io.BytesIO(raw)) as send:
        assert json.loads(provider.complete([], json_mode=True)) == {'ok': True}
        request = send.call_args.args[0]
        assert request.get_header('User-agent').startswith('HUSH/')
        assert request.get_header('Accept') == 'application/json'
        body = json.loads(request.data)
        assert body['response_format'] == {'type': 'json_object'}
        assert 'reasoning_effort' not in body


@pytest.mark.parametrize('body,expected', [
    (b'error code: 1010', 'client_rejected'),
    (b'{"error":{"code":"model_permission_blocked_org","message":"secret"}}', 'model_permission_blocked_org'),
    (b'{"error":{"code":"model_permission_blocked_project","message":"secret"}}', 'model_permission_blocked_project'),
    (b'{"error":{"code":"secret-arbitrary-code","message":"secret"}}', 'access_denied'),
])
def test_safe_specific_403_details(body, expected):
    err = HTTPError('https://api.groq.com/openai/v1/chat/completions', 403, 'private', {}, io.BytesIO(body))
    with settings(), patch('urllib.request.urlopen', side_effect=err):
        with pytest.raises(ProviderError) as exc:
            provider.complete([])
        assert exc.value.code == expected
        assert 'secret' not in str(exc.value)


def test_gemini_probe_uses_gemini_key_and_json_configuration():
    raw = b'{"choices":[{"message":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}]}'
    with settings(), patch('urllib.request.urlopen', return_value=io.BytesIO(raw)) as send:
        assert json.loads(provider.probe_completion('gemini', 'gemini-3.5-flash-lite', 'AQ.synthetic')) == {'ok': True}
        request = send.call_args.args[0]
        assert request.full_url == 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'
        assert request.get_header('Authorization') == 'Bearer AQ.synthetic'
        body = json.loads(request.data)
        assert body['response_format'] == {'type': 'json_object'}
        assert body['max_tokens'] > 200 and body['reasoning_effort'] == 'low'
        assert 'max_completion_tokens' not in body


def test_repair_does_not_switch_without_explicit_permission(tmp_path):
    from scripts import repair_llm
    path = tmp_path / '.env'
    original = 'DATABASE_URL=test-db\nGEMINI_API_KEY=AQ.synthetic\nLLM_API_KEY=gsk_synthetic\n'
    path.write_text(original)
    err = ProviderError('groq', 'access_denied', 'groq denied access', 403)
    with settings(), patch.object(config, 'ENV_PATH', path), patch.object(repair_llm, 'complete', side_effect=err), patch.object(repair_llm, 'probe_completion') as probe:
        assert repair_llm.main([]) == 1
        probe.assert_not_called()
        assert path.read_text() == original


def test_repair_changes_only_llm_settings_after_success(tmp_path, capsys):
    from scripts import repair_llm
    path = tmp_path / '.env'
    path.write_text('DATABASE_URL=test-db\nHUSH_DB_NAMESPACE=hush_test\nGEMINI_API_KEY=AQ.synthetic\nLLM_API_KEY=gsk_synthetic\nLLM_MODEL=old\nLLM_MODEL=duplicate\nMEMORY_EMBEDDINGS=on\n')
    err = ProviderError('groq', 'access_denied', 'groq denied access', 403)
    with settings(GEMINI_API_KEY='AQ.synthetic'), patch.object(config, 'ENV_PATH', path), patch.dict('os.environ', {}, clear=True), patch.object(repair_llm, 'complete', side_effect=err), patch.object(repair_llm, 'probe_completion', return_value='{"ok":true}') as probe:
        assert repair_llm.main(['--allow-gemini']) == 0
        probe.assert_called_once_with('gemini', 'gemini-3.5-flash-lite', 'AQ.synthetic')
    actual = config.load_settings(path, {})
    assert actual['MODEL'] == 'gemini-3.5-flash-lite'
    assert actual['API_KEY'] == 'AQ.synthetic'
    assert actual['DATABASE_URL'] == 'test-db'
    assert actual['DB_NAMESPACE'] == 'hush_test'
    assert actual['EMBEDDINGS'] == 'on'
    assert path.read_text().count('LLM_MODEL=') == 1
    assert 'AQ.synthetic' not in capsys.readouterr().out


def test_repair_keeps_original_file_if_both_providers_fail(tmp_path):
    from scripts import repair_llm
    path = tmp_path / '.env'
    original = 'DATABASE_URL=test-db\nGEMINI_API_KEY=AQ.synthetic\nLLM_API_KEY=gsk_synthetic\n'
    path.write_text(original)
    err = ProviderError('groq', 'access_denied', 'groq denied access', 403)
    failure = ProviderError('gemini', 'permission_denied', 'gemini denied access', 403)
    with settings(GEMINI_API_KEY='AQ.synthetic'), patch.object(config, 'ENV_PATH', path), patch.dict('os.environ', {}, clear=True), patch.object(repair_llm, 'complete', side_effect=err), patch.object(repair_llm, 'probe_completion', side_effect=failure):
        assert repair_llm.main(['--allow-gemini']) == 1
    assert path.read_text() == original


def test_repair_does_not_modify_working_configuration(tmp_path):
    from scripts import repair_llm
    path = tmp_path / '.env'
    original = 'LLM_MODEL=original\n'
    path.write_text(original)
    with settings(), patch.object(config, 'ENV_PATH', path), patch.object(repair_llm, 'complete', return_value='{"ok":true}'), patch.object(repair_llm, 'probe_completion') as probe:
        assert repair_llm.main(['--allow-gemini']) == 0
        probe.assert_not_called()
    assert path.read_text() == original
