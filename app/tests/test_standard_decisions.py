"""Native decisions calls preserve their wire format and relay accounting."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from nullius.standard.calls import preflight, relay
from nullius.standard.runner.run import Refused, provider_endpoint


class Decisions(unittest.TestCase):
    def test_native_wire_routing_and_call_limit(self):
        seen = []
        response = {'answers': {'earlier': {'choice': 'new', 'probabilities': {'new': 1.0}}},
                    'usage': {'prompt_tokens': 10, 'completion_tokens': 2, 'cost': 0.0001}}

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                seen.append((self.path, self.headers['Authorization'],
                             json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                body = json.dumps(response).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        gateway = relay.Relay(f'http://127.0.0.1:{server.server_port}/api/alpha', 'provider-secret',
                              folder.name, model='selected-model', max_calls=1).start()
        self.addCleanup(gateway.stop)
        body = {'model': 'strategy-model', 'state': {'objective': 'Which conversation?', 'password': 'private note'},
                'questions': {'earlier': {'criteria': {'new': 'New work'}}}}
        request = urllib.request.Request(gateway.url('unit') + '/decisions', data=json.dumps(body).encode(),
                                         headers={'Authorization': 'Bearer nullius-relay'})
        with urllib.request.urlopen(request) as reply:
            self.assertEqual(json.load(reply), response)
        self.assertEqual(seen, [('/api/alpha/decisions', 'Bearer provider-secret', {**body, 'model': 'selected-model'})])
        call, = gateway.calls('unit')
        self.assertEqual(call['model_asked'], 'strategy-model')
        self.assertEqual(call['cost_usd'], 0.0001)
        self.assertIn('Which conversation?', call['request']['last'][0]['content'])
        self.assertEqual(json.loads(call['reply']['text']), response['answers'])
        self.assertNotIn('provider-secret', json.dumps(call))
        self.assertNotIn('private note', json.dumps(call))
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request)
        self.addCleanup(raised.exception.close)
        self.assertEqual(raised.exception.code, 402)
        self.assertEqual(len(seen), 1)

        base = f'http://127.0.0.1:{server.server_port}/v1'
        env = {'MODEL_TEAM': json.dumps({'base': base, 'endpoints': {'decisions': '/evaluate'}})}
        paths = {}
        url, key = provider_endpoint('custom:TEAM', env, ['decisions'], route_paths=paths)
        custom = relay.Relay(url, key, folder.name, route_paths=paths).start()
        self.addCleanup(custom.stop)
        with urllib.request.urlopen(custom.url('custom') + '/decisions', json.dumps(body).encode()) as reply:
            self.assertEqual(json.load(reply), response)
        self.assertEqual(seen[-1][0], '/v1/evaluate')
        self.assertEqual(custom.calls('custom')[0]['path'], '/decisions')

    def test_provider_uses_decisions_endpoint_only_for_decisions(self):
        with self.assertRaisesRegex(Refused, 'MODEL_API_URL is not set'):
            provider_endpoint('custom', {}, ['decisions'])
        env = {'OPENROUTER_API_KEY': 'placeholder'}
        self.assertEqual(provider_endpoint('openrouter', env, ['decisions'])[0],
                         'https://openrouter.ai/api/alpha')
        self.assertEqual(provider_endpoint('openrouter', env, ['chat'])[0],
                         'https://openrouter.ai/api/v1')

    def test_mixed_apis_require_a_shared_participant_base_in_either_order(self):
        base = 'http://127.0.0.1:8080/v1'
        endpoints = {'chat': '/chat/completions', 'decisions': 'http://127.0.0.1:8080/alpha/decisions'}
        split = {'MODEL_TEAM': json.dumps({'base': base, 'endpoints': endpoints})}
        for apis in (['chat', 'decisions'], ['decisions', 'chat']):
            with self.assertRaisesRegex(Refused, 'one base URL'):
                provider_endpoint('custom:TEAM', split, apis)
            with self.assertRaisesRegex(Refused, 'one base URL'):
                provider_endpoint('openrouter', {'OPENROUTER_API_KEY': 'placeholder'}, apis)
            for url in (base, base + '/'):
                with self.subTest(apis=apis, url=url):
                    self.assertEqual(provider_endpoint('custom', {'MODEL_API_URL': url}, apis)[0], base)

    def test_mixed_apis_follow_each_configured_endpoint(self):
        v1 = 'http://127.0.0.1:8080/v1'
        alpha = 'http://127.0.0.1:8080/alpha'

        def custom(base, **endpoints):
            return {'MODEL_TEAM': json.dumps({'base': base, 'endpoints': endpoints})}

        for api, path in [('chat', '/chat/completions'), ('responses', '/responses'),
                          ('messages', '/messages'), ('gemini', '/models')]:
            shared = custom(v1, decisions=alpha + '/decisions', **{api: alpha + path})
            split = custom(alpha, decisions='/decisions', **{api: v1 + path})
            remapped = custom(alpha, decisions='/decisions', **{api: '/alternate' + path})
            for apis in ([api, 'decisions'], ['decisions', api]):
                with self.subTest(apis=apis):
                    if api in ('messages', 'gemini'):
                        with self.assertRaisesRegex(Refused, 'one authentication scheme'):
                            provider_endpoint('custom:TEAM', shared, apis)
                    else:
                        self.assertEqual(provider_endpoint('custom:TEAM', shared, apis)[0], alpha)
                    for env in (split, remapped):
                        with self.assertRaises(Refused):
                            provider_endpoint('custom:TEAM', env, apis)

    def test_preflight_requires_native_answers(self):
        self.assertIn('/v1/decisions', preflight.ROUTES)
        self.assertTrue(preflight.response_matches('/v1/decisions', b'{"answers":{"q":{"choice":"a"}}}', False))
        self.assertFalse(preflight.response_matches('/v1/decisions', b'{"choices":[{}]}', False))
        self.assertFalse(preflight.response_matches('/v1/decisions', b'{"answers":{}}', False))
        for invalid in (None, {}, {'choice': ''}, {'score': False}, {'refusal': None}):
            body = json.dumps({'answers': {'q': invalid}}).encode()
            self.assertFalse(preflight.response_matches('/v1/decisions', body, False))
        # A recorded call can carry an answer type the preflight probe doesn't ask for.
        extraction = {'answers': {'q': {'type': 'text', 'text': 'example'}}}
        body = json.dumps(extraction).encode()
        self.assertEqual(json.loads(relay.read_reply('/decisions', body, False)['text']), extraction['answers'])
        self.assertFalse(relay._hollow('/decisions', body))
        self.assertFalse(preflight.response_matches('/v1/decisions', body, False))
        self.assertFalse(relay.read_reply('/decisions', b'{"answers":{}}', False))
        for valid in ({'score': 0}, {'noul': 0.1}, {'type': 'refusal'}, {'refusal': 'declined'}):
            body = json.dumps({'answers': {'q': valid}}).encode()
            self.assertTrue(preflight.response_matches('/v1/decisions', body, False))
