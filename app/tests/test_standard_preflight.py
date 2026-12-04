"""Synthetic upstream requests use the real relay routes; only successes are cached."""
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from nullius.standard.calls import preflight, relay
from tests.test_standard_relay import Upstream


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, NULLIUS_HOME=self.tmp.name)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Upstream.seen = []
        self.kw = dict(base=f"http://127.0.0.1:{self.server.server_port}/v1", key="secret", key_header="authorization",
                       folder=os.path.join(self.tmp.name, "records"), identity=["source-pin", {"option": "value"}])
        self.request = {"role": "agent", "path": "/v1/chat/completions", "body": {
            "model": "upstream-name", "messages": [{"role": "user", "content": "OK"}], "max_tokens": 8,
            "tools": [{"type": "function", "function": {"name": "test", "parameters": {"type": "object"}}}]}}

    def check(self, **kw):
        return preflight.check([self.request], {"agent": "selected-model"}, **dict(self.kw, **kw))

    def test_exact_request_and_route_are_checked_once_and_changes_invalidate(self):
        self.assertEqual(self.check(serving={"selected-model": ["provider-a"]}), {"agent": "checked"})
        self.assertEqual(Upstream.seen[-1][2]["model"], "selected-model")
        self.assertEqual(Upstream.seen[-1][2]["tools"], self.request["body"]["tools"])
        self.assertEqual(self.check(serving={"selected-model": ["provider-a"]}), {"agent": "cached"})
        self.assertEqual(len(Upstream.seen), 1)
        for change in ({"serving": {"selected-model": ["provider-b"]}}, {"key": "changed"},
                       {"identity": ["new-pin"]}, {"reasoning": {"selected-model": "low"}}):
            self.assertEqual(self.check(**change), {"agent": "checked"})
        self.request["body"]["tools"][0]["function"]["name"] = "other"
        self.assertEqual(self.check(), {"agent": "checked"})
        self.assertEqual(len(Upstream.seen), 6)

    def test_rejection_is_recorded_and_never_cached(self):
        self.request["body"]["mode"] = "400"
        for _ in range(2):
            with self.assertRaisesRegex(preflight.Rejected, "agent.*HTTP 400"):
                self.check()
        self.assertEqual(len(Upstream.seen), 2)
        with open(os.path.join(self.kw["folder"], "preflight-agent.jsonl")) as f:
            self.assertEqual([json.loads(line)["status"] for line in f], [400, 400])

    def test_success_for_a_different_api_is_not_compatible(self):
        self.request["path"] = "/v1/messages?beta=true"
        with self.assertRaisesRegex(preflight.Rejected, "no successful model response"):
            self.check()                       # fake provider answers in Chat Completions format
        self.assertEqual(len(Upstream.seen), 1)

    def test_decisions_checks_each_requested_answer_before_caching(self):
        self.request = {"role": "agent", "path": "/v1/decisions", "body": {"model": "m", "questions": {
            "first": {"type": "choice"}, "second": {"type": "score"}}}}
        first = {"first": {"choice": "yes"}}
        for answers in (first, {**first, "other": {"score": 1}}, {**first, "second": {"choice": "yes"}},
                        {**first, "second": {}}):
            with patch("tests.test_standard_relay.CHAT", {"answers": answers}), self.assertRaises(preflight.Rejected):
                self.check()
        with patch("tests.test_standard_relay.CHAT", {"answers": {**first, "second": {"type": "refusal"}}}):
            self.assertEqual(self.check(), {"agent": "checked"})
            self.assertEqual(self.check(), {"agent": "cached"})
        self.assertEqual(len(Upstream.seen), 5)

    def test_streamed_request_and_judge_route_are_supported(self):
        self.request["body"]["stream"] = True
        judge = dict(self.request, role="judge")
        result = preflight.check([self.request, judge], {"agent": "a", "judge": "j"}, **self.kw)
        self.assertEqual(result, {"agent": "checked", "judge": "checked"})
        self.assertEqual([body["model"] for _, _, body in Upstream.seen], ["a", "j"])

    def test_the_agent_sends_its_key_as_the_run_does_and_a_judge_a_bearer(self):
        judge = dict(self.request, role="judge")
        result = preflight.check([self.request, judge], {"agent": "a", "judge": "j"}, **dict(self.kw, key_header="x-api-key"))
        self.assertEqual(result, {"agent": "checked", "judge": "checked"})
        self.assertEqual([(auth, body["model"]) for _, auth, body in Upstream.seen], [(None, "a"), ("Bearer secret", "j")])

    def test_a_role_on_its_own_provider_is_checked_there_with_its_key(self):
        judge = dict(self.request, role="judge")
        own = {"judge": (self.kw["base"].replace("/v1", "/judge/v1"), "judge-secret")}
        result = preflight.check([self.request, judge], {"agent": "a", "judge": "j"}, **self.kw, upstreams=own)
        self.assertEqual(result, {"agent": "checked", "judge": "checked"})
        self.assertEqual([(path, auth) for path, auth, _ in Upstream.seen],
                         [("/v1/chat/completions", "Bearer secret"), ("/judge/v1/chat/completions", "Bearer judge-secret")])
        # its pass is its provider's: the judge on another is checked again
        again = preflight.check([judge], {"judge": "j"}, **self.kw)
        self.assertEqual((again, Upstream.seen[-1][1]), ({"judge": "checked"}, "Bearer secret"))

    def test_missing_capture_is_not_a_pass_and_wrong_paths_are_not_sent(self):
        self.assertEqual(preflight.check([], {"agent": "m"}, **self.kw), {})
        for path in ("https://elsewhere/v1/messages", "/v1/models", "/v1/messages/../models"):
            self.request["path"] = path
            with self.assertRaises(preflight.Rejected):
                self.check()
        self.assertEqual(Upstream.seen, [])

    def test_permanent_failures_exclude_recoverable_request_and_server_errors(self):
        for status, error, expected in (
            (400, "Unknown server-tool shorthand", True), (422, "computer use is not supported", True),
            (400, "unknown model", True), (401, "bad key", True), (402, "credit spent", True),
            (429, "too fast", False), (500, "unknown model", False),
            (400, "tool_result must follow tool_use", False), (400, "context window exceeded", False)):
            with self.subTest(status=status, error=error):
                self.assertEqual(relay.permanent({"status": status, "error": error}), expected)
        self.assertFalse(relay.permanent({"status": 402, "refused": "calls"}))
        self.assertTrue(relay.permanent({"status": 429, "error_code": "insufficient_quota"}))
