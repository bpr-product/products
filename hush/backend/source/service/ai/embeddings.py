"""Gemini embeddings, 768 dimensions, with explicit lexical-only fallback."""
import json
import math
import urllib.request
import urllib.error
from backend.source.service.ai.errors import ProviderError, http_failure, network_failure
from backend.source.utils import metrics
from backend.source.utils import config


class Embedder:
    def __init__(self):
        self.error = ''
        self.verified = False

    @property
    def available(self):
        issues = config.embedding_issues()
        if issues:
            self.error = ' '.join(issues)
            return False
        return True  # configured, not a remote health check

    def _batch(self, texts, task):
        model = config.EMBED_MODEL.removeprefix('models/')
        if not model or not all(c.isalnum() or c in '-_.' for c in model):
            raise ValueError('Invalid embedding model name')
        payload = {'requests': [{'model': f'models/{model}', 'content': {'parts': [{'text': t[:1500]}]},
                                 'taskType': task, 'outputDimensionality': config.EMBED_DIM} for t in texts]}
        req = urllib.request.Request(f'https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents',
                                     data=json.dumps(payload).encode(), method='POST',
                                     headers={'Content-Type': 'application/json', 'x-goog-api-key': config.GEMINI_API_KEY})
        try:
            with urllib.request.urlopen(req, timeout=config.EMBED_TIMEOUT) as response:
                result = json.load(response)['embeddings']
        except urllib.error.HTTPError as exc:
            raise http_failure('gemini', exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise network_failure('gemini', exc) from None
        if len(result) != len(texts):
            raise ValueError('Embedding result count mismatch')
        output = []
        for item in result:
            v = [float(x) for x in item['values']]
            if len(v) != config.EMBED_DIM or not all(math.isfinite(x) for x in v):
                raise ValueError('Embedding dimension or value mismatch')
            norm = math.sqrt(sum(x*x for x in v))
            if not norm:
                raise ValueError('Zero embedding vector')
            output.append([x / norm for x in v])
        return output

    def _embed(self, texts, task):
        if not texts or not self.available:
            return None
        try:
            output = []
            for i in range(0, len(texts), 32):
                output.extend(self._batch(texts[i:i+32], task))
            self.error = ''
            self.verified = True
            return output
        except Exception as e:
            # Never expose provider response bodies, credentials or source contents in errors.
            detail = str(e) if isinstance(e, ProviderError) else f'Embedding request failed ({type(e).__name__}).'
            self.error = f'{detail} Keyword retrieval remains available.'
            metrics.report_issue('embedding', {'code': e.code if isinstance(e, ProviderError) else 'embedding_failed', 'message': self.error})
            self.verified = False
            return None

    def embed(self, texts):
        return self._embed(texts, 'RETRIEVAL_DOCUMENT')

    def embed_one(self, text):
        result = self._embed([text], 'RETRIEVAL_QUERY')
        return result[0] if result else None
