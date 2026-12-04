"""Native chat-completions tool requests and an optional LangChain adapter.
The same configured provider is used for normal HUSH chat.
"""
import json
import time
import urllib.request
import urllib.error
from backend.source.service.ai.errors import ProviderError, http_failure, network_failure
from backend.source.utils import config, metrics


def _native_message(messages, schemas, final=False):
    provider = config.provider_name(config.BASE_URL)
    issues = config.llm_issues()
    if issues:
        raise ProviderError(provider, 'configuration_error', ' '.join(issues))
    payload = {'model': config.MODEL, 'messages': messages, 'temperature': 0,
               'tools': schemas, 'tool_choice': 'none' if final else 'auto'}
    if provider == 'groq':
        payload['max_completion_tokens'] = 2048
        payload['parallel_tool_calls'] = False
        if config.MODEL.startswith('openai/gpt-oss-'):
            payload.update(reasoning_effort=config.LLM_REASONING_EFFORT, include_reasoning=False)
    else:
        payload['max_tokens'] = 3000
        if provider == 'gemini' and config.MODEL.startswith(('gemini-2.5', 'gemini-3')):
            payload['reasoning_effort'] = 'low'
        if provider == 'openrouter' and config.LLM_DISABLE_REASONING:
            payload['reasoning'] = {'effort': 'none'}
    req = urllib.request.Request(config.BASE_URL + '/chat/completions', data=json.dumps(payload).encode(),
          headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                   'User-Agent': 'HUSH/2.0 (Python API client)', 'Authorization': 'Bearer ' + config.API_KEY}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=min(config.REQUEST_TIMEOUT, 35)) as response:
            raw = json.load(response)
    except urllib.error.HTTPError as exc:
        raise http_failure(provider, exc) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise network_failure(provider, exc) from None
    except (ValueError, UnicodeError):
        raise ProviderError(provider, 'invalid_response', 'The provider returned invalid JSON.') from None
    if metrics.current() and isinstance(raw, dict):
        metrics.current().report(raw.get('usage'))
    try:
        choice = raw['choices'][0]
        message = choice['message']
        if choice.get('finish_reason') == 'length' or not isinstance(message, dict):
            raise ValueError()
        # Keep provider-specific tool metadata intact when replaying the message,
        # e.g. Gemini thought signatures attached to tool calls. Do not log reasoning.
        return {k: message[k] for k in ('role', 'content', 'tool_calls', 'extra_content') if k in message}
    except (KeyError, IndexError, ValueError, TypeError):
        raise ProviderError(provider, 'invalid_response', 'The provider returned an incomplete tool-calling response.') from None


def native_message(messages, schemas, final=False):
    started = time.monotonic()
    try:
        result = _native_message(messages, schemas, final=final)
    except Exception:
        metrics.record_call(messages, '', time.monotonic() - started, ok=False, extra=json.dumps(schemas))
        raise
    metrics.record_call(messages, json.dumps(result, ensure_ascii=False), time.monotonic() - started, extra=json.dumps(schemas))
    return result


class LangChainSession:
    """Use the same configured OpenAI-compatible endpoint, with actual LangChain bindings.
    The tool-enabled Ask service can use this adapter without changing Remember.
    """
    def __init__(self, toolset):
        try:
            from langchain_openai import ChatOpenAI
            from langchain_core.tools import StructuredTool
            from langchain_core.messages import SystemMessage, HumanMessage, ToolMessage
            from langsmith import tracing_context
        except ImportError:
            raise RuntimeError('Install optional LangChain packages: python -m pip install -r requirements-agents.txt') from None
        issues = config.llm_issues()
        if issues:
            raise ProviderError(config.provider_name(config.BASE_URL), 'configuration_error', ' '.join(issues))
        provider = config.provider_name(config.BASE_URL)
        extra = {}
        if provider == 'groq' and config.MODEL.startswith('openai/gpt-oss-'):
            extra = {'reasoning_effort': config.LLM_REASONING_EFFORT, 'include_reasoning': False}
        elif provider == 'gemini' and config.MODEL.startswith(('gemini-2.5', 'gemini-3')):
            extra = {'reasoning_effort': 'low'}
        self.model = ChatOpenAI(model=config.MODEL, base_url=config.BASE_URL, api_key=config.API_KEY,
                                temperature=0, max_tokens=2048, timeout=min(config.REQUEST_TIMEOUT, 35),
                                max_retries=0, use_responses_api=False, extra_body=extra,
                                default_headers={'User-Agent': 'HUSH/2.0 (Python API client)'})
        self.tools = {name: StructuredTool.from_function(func=getattr(toolset, name), name=name,
                      description=desc, args_schema=schema) for name, (schema, desc) in toolset.definitions.items()}
        self.SystemMessage, self.HumanMessage, self.ToolMessage = SystemMessage, HumanMessage, ToolMessage
        self.tracing_context = tracing_context
        self.messages = []
        self.provider = provider

    def first(self, system, question):
        self.messages = [self.SystemMessage(content=system), self.HumanMessage(content=question)]
        opts = {'parallel_tool_calls': False} if self.provider == 'groq' else {}
        response = self._invoke('auto', **opts)
        self.messages.append(response)
        if response.invalid_tool_calls:
            raise RuntimeError('Model returned invalid tool calls.')
        return {'role': 'assistant', 'content': response.content, 'tool_calls': [
            {'id': c['id'], 'type': 'function', 'function': {'name': c['name'], 'arguments': json.dumps(c['args'])}} for c in response.tool_calls]}

    def execute(self, name, args):
        # Strict validation and allowlisting are still enforced in the Ask service before this call.
        with self.tracing_context(enabled=False):
            return self.tools[name].invoke(args)

    def feedback(self, text):
        self.messages.append(self.HumanMessage(content=text))

    def next(self, outputs, final=False):
        for msg in outputs:
            self.messages.append(self.ToolMessage(content=msg['content'], tool_call_id=msg['tool_call_id']))
        opts = {'parallel_tool_calls': False} if self.provider == 'groq' else {}
        response = self._invoke('none' if final else 'auto', **opts)
        self.messages.append(response)
        if response.invalid_tool_calls:
            raise RuntimeError('Model returned invalid tool calls.')
        return {'role': 'assistant', 'content': response.content, 'tool_calls': [
            {'id': c['id'], 'type': 'function', 'function': {'name': c['name'], 'arguments': json.dumps(c['args'])}} for c in response.tool_calls]}

    def _invoke(self, choice, **opts):
        started = time.monotonic()
        inputs = [{'role': m.type, 'content': m.content} for m in self.messages]
        schema = json.dumps([t.args_schema.model_json_schema() for t in self.tools.values()])
        try:
            with self.tracing_context(enabled=False):
                response = self.model.bind_tools(list(self.tools.values()), tool_choice=choice, **opts).invoke(self.messages)
        except Exception:
            metrics.record_call(inputs, '', time.monotonic() - started, ok=False, extra=schema)
            raise
        usage = response.usage_metadata or {}
        if metrics.current():
            metrics.current().report({'prompt_tokens': usage.get('input_tokens'), 'completion_tokens': usage.get('output_tokens')})
        metrics.record_call(inputs, json.dumps({'content': response.content, 'tools': response.tool_calls}, default=str), time.monotonic() - started, extra=schema)
        return response
