"""Model discovery uses the selected endpoint and never returns credentials."""
import io
import json
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock
from nullius import providers


class Models(unittest.TestCase):
    def test_openrouter_embedding_catalogue_is_opt_in_sorted_and_deduplicated(self):
        seen = []
        def fetch(req, timeout):
            seen.append((req.full_url, req.get_header('Authorization')))
            rows = [{'id': 'chat', 'name': 'Z chat'}]
            if req.full_url.endswith('/embeddings/models'):
                rows = [{'id': 'embed', 'name': 'A embedding'}, {'id': 'chat', 'name': 'Z chat'}]
            return io.BytesIO(json.dumps({'data': rows}).encode())
        result = providers.list_models('openrouter', {'OPENROUTER_API_KEY': 'synthetic-key'},
                                       opener=fetch, include_embeddings=True)
        self.assertEqual([r['id'] for r in result], ['embed', 'chat'])
        self.assertEqual(seen, [('https://openrouter.ai/api/v1/models', 'Bearer synthetic-key'),
                                ('https://openrouter.ai/api/v1/models?output_modalities=decisions', 'Bearer synthetic-key'),
                                ('https://openrouter.ai/api/v1/embeddings/models', 'Bearer synthetic-key')])
        seen.clear()
        providers.list_models('openai', {'OPENAI_API_KEY': 'synthetic-key'}, opener=fetch, include_embeddings=True)
        self.assertEqual(seen, [('https://api.openai.com/v1/models', 'Bearer synthetic-key')])

    def test_failed_embedding_catalogue_does_not_return_a_partial_list(self):
        for failure in (OSError('private details'), b'not JSON', b'{"data": {}}'):
            def fetch(req, timeout):
                if req.full_url.endswith('/embeddings/models'):
                    if isinstance(failure, Exception):
                        raise failure
                    return io.BytesIO(failure)
                return io.BytesIO(b'{"data": [{"id": "chat"}]}')
            with self.subTest(failure=type(failure)), self.assertRaisesRegex(
                    ValueError, '^Model list unavailable. Enter a model ID manually.$'):
                providers.list_models('openrouter', {}, opener=fetch, include_embeddings=True)

    def test_decision_models_are_listed_and_accepted_by_run_preflight(self):
        from nullius.standard.runner.run import Run, Refused
        def get(url, headers, opener=None):
            rows = [{'id': 'typesafe/jev-router'}]
            if url.endswith('?output_modalities=decisions'):
                rows = [{'id': 'typesafe/jev-1.14', 'name': 'Jev 1.14',
                         'architecture': {'output_modalities': ['decisions']}},
                        {'id': 'typesafe/jev-router'}]
            return json.dumps({'data': rows}).encode()
        r = SimpleNamespace(base='https://openrouter.ai/api/v1', provider='openrouter', provider_env={},
                            models_called=lambda: ['typesafe/jev-1.14'])
        with mock.patch.object(providers, '_get', side_effect=get):
            self.assertEqual(providers.list_models('openrouter', {}), [
                {'id': 'typesafe/jev-1.14', 'name': 'Jev 1.14'},
                {'id': 'typesafe/jev-router', 'name': 'typesafe/jev-router'}])
            Run.known_models(r)
            r.models_called = lambda: ['typesafe/jev-typo']
            with self.assertRaisesRegex(Refused, 'lists no model typesafe/jev-typo'):
                Run.known_models(r)

    def test_failed_decision_catalogue_does_not_return_a_partial_list(self):
        for failure in (OSError('private details'), b'not JSON', b'{"data": {}}'):
            def fetch(req, timeout):
                if req.full_url.endswith('?output_modalities=decisions'):
                    if isinstance(failure, Exception):
                        raise failure
                    return io.BytesIO(failure)
                return io.BytesIO(b'{"data": [{"id": "typesafe/jev-router"}]}')
            with self.subTest(failure=type(failure)), self.assertRaisesRegex(
                    ValueError, '^Model list unavailable. Enter a model ID manually.$'):
                providers.list_models('openrouter', {}, opener=fetch)

    def test_run_preflight_accepts_embeddings_but_still_refuses_unknown_models(self):
        from nullius.standard.runner.run import Run, Refused
        r = SimpleNamespace(base='https://openrouter.ai/api/v1', provider='openrouter', provider_env={},
                            embed_model='qwen/embedding', models_called=lambda: ['chat', 'qwen/embedding'])
        def get(url, headers, opener=None):
            model = 'qwen/embedding' if url.endswith('/embeddings/models') else 'chat'
            return json.dumps({'data': [{'id': model}]}).encode()
        with mock.patch.object(providers, '_get', side_effect=get):
            Run.known_models(r)
            r.models_called = lambda: ['chat', 'qwen/typo']
            with self.assertRaisesRegex(Refused, 'lists no model qwen/typo'):
                Run.known_models(r)

    def test_run_preflight_finds_side_models_among_openrouter_embeddings(self):
        from nullius.standard.runner.run import Run, Refused
        side = ['text-embedding-3-small', 'text-embedding-3-large']
        r = SimpleNamespace(base='https://openrouter.ai/api/v1', provider='openrouter', provider_env={},
                            other={'model': {'side_models': side}}, models_called=lambda: ['chat', *side])
        def get(url, headers, opener=None):
            ids = ['openai/' + m for m in side] if url.endswith('/embeddings/models') else ['chat']
            return json.dumps({'data': [{'id': m} for m in ids]}).encode()
        with mock.patch.object(providers, '_get', side_effect=get):
            Run.known_models(r)
            r.other = {'model': {'side_models': ['text-embedding-typo']}}
            r.models_called = lambda: ['chat', 'text-embedding-typo']
            with self.assertRaisesRegex(Refused, 'lists no model text-embedding-typo'):
                Run.known_models(r)

    def test_endpoint_key_and_exact_ids(self):
        for provider, base, key_name in [('openrouter', 'https://openrouter.ai/api/v1', 'OPENROUTER_API_KEY'),
                                        ('openai', 'https://api.openai.com/v1', 'OPENAI_API_KEY'),
                                        ('custom', 'http://localhost:8000/v1', 'MODEL_API_KEY')]:
            seen = []
            def fetch(req, timeout):
                seen.append((req.full_url, req.get_header('Authorization'), timeout))
                return io.BytesIO(json.dumps({'data': [{'id': 'openai/demo', 'name': 'Demo'}, {'id': 'invalid space'}, None]}).encode())
            result = providers.list_models(provider, {key_name: 'synthetic-key', 'MODEL_API_URL': base}, opener=fetch)
            self.assertEqual(result, [{'id': 'openai/demo', 'name': 'Demo'}])
            expected = [(base + '/models', 'Bearer synthetic-key', 12)]
            if provider == 'openrouter':
                expected.append((base + '/models?output_modalities=decisions', 'Bearer synthetic-key', 12))
            self.assertEqual(seen, expected)

    def test_googles_list_is_read_by_the_names_a_call_takes(self):
        seen = []
        def fetch(req, timeout):
            seen.append((req.full_url, req.get_header('X-goog-api-key'), req.get_header('Authorization')))
            return io.BytesIO(json.dumps({'models': [{'name': 'models/gemini-2.5-flash', 'displayName': 'Gemini 2.5 Flash'},
                                                     {'name': 'models/embedding-1'}]}).encode())
        self.assertEqual(providers.list_models('google', {'GOOGLE_API_KEY': 'synthetic-key'}, opener=fetch),
                         [{'id': 'embedding-1', 'name': 'embedding-1'}, {'id': 'gemini-2.5-flash', 'name': 'Gemini 2.5 Flash'}])
        self.assertEqual(seen, [('https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000', 'synthetic-key', None)])
        # a page with more to follow is no list: a run is never refused for a model on a later page
        paged = lambda req, timeout: io.BytesIO(json.dumps({'models': [{'name': 'models/gemini-a'}], 'nextPageToken': 'more'}).encode())
        with self.assertRaisesRegex(ValueError, 'Model list unavailable'):
            providers.list_models('google', {'GOOGLE_API_KEY': 'synthetic-key'}, opener=paged)

    def test_a_named_endpoint_is_asked_at_its_url_with_its_key(self):
        seen = []
        def fetch(req, timeout):
            seen.append((req.full_url, req.get_header('Authorization')))
            return io.BytesIO(json.dumps({'data': [{'id': 'qwen'}]}).encode())
        env = {'MODEL_API_URL': 'http://default/v1', 'MODEL_API_KEY': 'default-key',
               'MODEL_GPU_API_URL': 'http://gpu:8000/v1', 'MODEL_GPU_API_KEY': 'gpu-key'}
        self.assertEqual(providers.list_models('custom:GPU', env, opener=fetch), [{'id': 'qwen', 'name': 'qwen'}])
        self.assertEqual(seen, [('http://gpu:8000/v1/models', 'Bearer gpu-key')])
        with self.assertRaises(ValueError):
            providers.list_models('custom:GONE', env, opener=lambda *a, **kw: self.fail('must not fetch'))

    def test_failures_are_redacted_and_manual_entry_is_offered(self):
        def fail(*a, **kw):
            raise OSError('synthetic-private-key at private endpoint')
        with self.assertRaisesRegex(ValueError, '^Model list unavailable. Enter a model ID manually.$'):
            providers.list_models('openrouter', {}, opener=fail)
        for data in (b'no JSON', b'{"data": {}}'):
            with self.assertRaises(ValueError):
                providers.list_models('openrouter', {}, opener=lambda *a, **kw: io.BytesIO(data))
        # all a run's planning is told of why: whether the provider refused the key (run.known_models)
        self.assertFalse(self.refused(fail))
        for status, refused in ((401, True), (403, True), (404, False), (500, False)):
            def answer(req, timeout, status=status):
                raise urllib.error.HTTPError(req.full_url, status, 'synthetic-private-key refused', {}, io.BytesIO(b''))
            self.assertEqual(self.refused(answer), refused, status)
        # Google refuses a key under a 400, in its own words, and answers 400 to more (a region it does not serve)
        for said, refused in ((b'{"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}}', True),
                              (b'{"error": {"code": 400, "message": "User location is not supported for the API use."}}', False)):
            def google(req, timeout, said=said):
                raise urllib.error.HTTPError(req.full_url, 400, 'Bad Request', {}, io.BytesIO(said))
            with self.assertRaises(ValueError) as failed:
                providers.list_models('google', {'GOOGLE_API_KEY': 'synthetic-key'}, opener=google)
            self.assertEqual(failed.exception.key_refused, refused, said)
        # OpenRouter's lists answer any key: asked to check it, its key endpoint is asked too, once the lists are read
        for status, refused in ((401, True), (403, True), (429, False), (500, False), (None, False)):
            seen = []
            def keyed(req, timeout, status=status):
                seen.append(req.full_url.rpartition('/v1/')[2])
                if seen[-1] == 'key' and status:
                    raise urllib.error.HTTPError(req.full_url, status, 'synthetic-private-key refused', {}, io.BytesIO(b''))
                if seen[-1] == 'key':
                    raise OSError('synthetic-private-key at private endpoint')
                return io.BytesIO(b'{"data": [{"id": "chat"}]}')
            ask = lambda: providers.list_models('openrouter', {'OPENROUTER_API_KEY': 'synthetic-key'}, opener=keyed, check_key=True)
            with self.subTest(status=status):
                if refused:                      # the list it read is handed back: a refused key says nothing of a name
                    with self.assertRaisesRegex(ValueError, '^The provider refused the key.$') as failed:
                        ask()
                    self.assertEqual((failed.exception.key_refused, failed.exception.listed), (True, [{'id': 'chat', 'name': 'chat'}]))
                else:                            # its key endpoint failing says nothing of the key: the list stands
                    self.assertEqual(ask(), [{'id': 'chat', 'name': 'chat'}])
                self.assertEqual(seen, ['models', 'models?output_modalities=decisions', 'key'])

    def refused(self, opener) -> bool:
        with self.assertRaisesRegex(ValueError, '^Model list unavailable. Enter a model ID manually.$') as failed:
            providers.list_models('openai', {'OPENAI_API_KEY': 'synthetic-key'}, opener=opener)
        return failed.exception.key_refused

    def test_missing_settings_and_invalid_endpoints_do_not_fetch(self):
        def forbidden(*a, **kw):
            self.fail('must not fetch')
        for provider, env in [('other', {}), ('openai', {}), ('custom', {}),
                              ('custom', {'MODEL_API_URL': 'file:///etc/passwd'}),
                              ('custom', {'MODEL_API_URL': 'https://user:secret@example.org/v1'})]:
            with self.assertRaises(ValueError):
                providers.list_models(provider, env, opener=forbidden)
