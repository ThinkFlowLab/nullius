"""Settings' provider Test: GETs that cost nothing, pinned per provider, mapped to one line, kept without a key."""
import io
import json
import os
import socket
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from nullius import providers

KEY = "sk-synthetic-provider-key-0123456789"
MODELS = json.dumps({"data": [{"id": "m1"}, {"id": "m2"}]}).encode()


class Fake:
    """An opener that records every request and answers by URL: bytes, an HTTP status, or an exception."""

    def __init__(self, answers, wrong=200):
        self.answers, self.wrong, self.seen = answers, wrong, []

    def __call__(self, req, timeout):
        auth = req.get_header("Authorization") or ""
        self.seen.append((req.get_method(), req.full_url, auth or req.get_header("X-api-key") or req.get_header("X-goog-api-key"), req.data))
        got = self.answers[req.full_url]
        if "nullius-wrong-" in auth:
            got = self.wrong
        if isinstance(got, BaseException):
            raise got
        if isinstance(got, int) and got != 200:
            raise urllib.error.HTTPError(req.full_url, got, "no", {}, io.BytesIO(KEY.encode()))
        return io.BytesIO(MODELS if got == 200 else got)


NOT_VALID = "API key not valid. Please pass a valid API key."     # Google's words for a key it refuses


def google_400(url, message):
    """Google's error reply: a 400 whose message says why."""
    body = json.dumps({"error": {"code": 400, "message": message, "status": "INVALID_ARGUMENT"}}).encode()
    return urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(body))


class Requests(unittest.TestCase):
    def test_each_provider_sends_only_its_free_gets(self):
        env = {"OPENROUTER_API_KEY": KEY, "OPENAI_API_KEY": KEY, "ANTHROPIC_API_KEY": KEY, "TYPESAFE_API_KEY": KEY, "GOOGLE_API_KEY": KEY,
               "MODEL_GPU_API_URL": "http://gpu:8000/v1", "MODEL_GPU_API_KEY": KEY}
        expected = {
            "openrouter": [("GET", "https://openrouter.ai/api/v1/models", None, None),
                           ("GET", "https://openrouter.ai/api/v1/key", "Bearer " + KEY, None)],
            "typesafe": [("GET", "https://api.typesafe.ai/v1/models", "Bearer " + KEY, None)],
            "openai": [("GET", "https://api.openai.com/v1/models", "Bearer " + KEY, None)],
            "anthropic": [("GET", "https://api.anthropic.com/v1/models?limit=1000", KEY, None)],
            "google": [("GET", "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000", KEY, None)],
            "custom:GPU": [("GET", "http://gpu:8000/v1/models", "Bearer " + KEY, None), ("GET", "http://gpu:8000/v1/models", "wrong", None)],
        }
        for choice, sent in expected.items():
            fake = Fake({url: 200 if url.endswith(("models", "1000")) else b'{"data": {}}' for _, url, _, _ in sent}, wrong=401)
            if choice == "typesafe":
                fake.answers[sent[0][1]] = b'{"models": [{"name": "jev-latest"}, {"name": "jev-1.14"}]}'
            got = providers.test(choice, env, opener=fake)
            seen = [(m, u, "wrong" if a and "nullius-wrong-" in a else a, d) for m, u, a, d in fake.seen]
            self.assertEqual(seen, sent, choice)
            self.assertEqual((got["ok"], got["reached"], got["key"], got["models"]), (True, True, "accepted", 2), choice)
        seen = []
        def fetch(req, timeout):
            seen.append(dict(req.header_items()))
            return io.BytesIO(MODELS)
        providers.test("anthropic", {"ANTHROPIC_API_KEY": KEY}, opener=fetch)
        self.assertEqual((seen[0]["X-api-key"], seen[0]["Anthropic-version"]), (KEY, "2023-06-01"))
        self.assertNotIn("Authorization", seen[0])

    def test_custom_openrouter_checks_the_key_not_its_public_list(self):
        fake = Fake({"https://openrouter.ai/api/v1/models": MODELS,
                     "https://openrouter.ai/api/v1/key": b'{"data": {}}'})
        env = {"MODEL_OR_API_URL": "https://openrouter.ai/api/v1", "MODEL_OR_API_KEY": KEY}
        got = providers.test("custom:OR", env, opener=fake)
        self.assertEqual(got["key"], "accepted")
        self.assertEqual([x[2] for x in fake.seen], [None, "Bearer " + KEY])
        fake.answers["https://openrouter.ai/api/v1/key"] = 401
        self.assertEqual(providers.test("custom:OR", env, opener=fake)["key"], "refused")

    def test_incomplete_settings_send_nothing(self):
        def forbidden(*a, **kw):
            self.fail("must not fetch")
        for choice, env in [("typesafe", {}), ("openai", {}), ("anthropic", {}), ("openrouter", {}),
                            ("custom", {}), ("custom", {"MODEL_API_URL": "https://u:p@example.org/v1"})]:
            with self.assertRaises(ValueError, msg=choice):
                providers.test(choice, env, opener=forbidden)


class Results(unittest.TestCase):
    URL = "http://lab:8000/v1/models"

    def run_one(self, answer, env=None, wrong=401):
        return providers.test("custom", env or {"MODEL_API_URL": "http://lab:8000/v1", "MODEL_API_KEY": KEY}, opener=Fake({self.URL: answer}, wrong))

    def test_answers_map_to_one_state_each(self):
        cases = {
            200: (True, True, "accepted", ""),
            401: (False, True, "refused", ""),
            403: (False, True, "refused", ""),
            500: (False, True, "not tested", "HTTP 500"),
            b"not json": (False, True, "not tested", "no model list"),
            urllib.error.URLError(socket.timeout("timed out")): (False, False, "not tested", "timed out"),
            TimeoutError(): (False, False, "not tested", "timed out"),
            urllib.error.URLError(socket.gaierror(-2, "Name or service not known")): (False, False, "not tested", "name not resolved"),
            urllib.error.URLError(ConnectionRefusedError(111, "refused")): (False, False, "not tested", "connection refused"),
        }
        for answer, want in cases.items():
            got = self.run_one(answer)
            self.assertEqual((got["ok"], got["reached"], got["key"], got["error"]), want, answer)

    def test_missing_model_listing_is_inconclusive_not_a_bad_key(self):
        for status in (404, 405):
            got = self.run_one(status)
            self.assertEqual((got["reached"], got["key"], providers.mark(got)), (True, "not tested", "warn"))
            self.assertIn("key not verified", providers.said(got))

    def test_native_custom_auth_is_used_for_the_wrong_key_probe(self):
        env = {"MODEL_LAB": json.dumps({"base": "http://lab:8000/v1", "endpoints": {"chat": None, "messages": "/messages"}}),
               "MODEL_LAB_API_KEY": KEY}
        headers = []
        def fetch(req, timeout):
            headers.append(dict(req.header_items()))
            if "nullius-wrong-" in req.get_header("X-api-key", ""):
                raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO())
            return io.BytesIO(MODELS)
        got = providers.test("custom:LAB", env, opener=fetch)
        self.assertEqual(got["key"], "accepted")
        self.assertTrue(all("X-api-key" in h and "Authorization" not in h for h in headers))
        # one that speaks Gemini alone: the wrong key goes in Google's header, and Google's 400 for it is a refusal
        gem = {"MODEL_GEM": json.dumps({"base": "http://gem:8000/v1beta", "endpoints": {"chat": None, "gemini": "/models"}}),
               "MODEL_GEM_API_KEY": KEY}
        headers = []
        def fetch(req, timeout):
            headers.append(dict(req.header_items()))
            if "nullius-wrong-" in req.get_header("X-goog-api-key", ""):
                raise urllib.error.HTTPError(req.full_url, 400, "no", {}, io.BytesIO())
            return io.BytesIO(MODELS)
        got = providers.test("custom:GEM", gem, opener=fetch)
        self.assertEqual((got["key"], len(headers)), ("accepted", 2))
        self.assertTrue(all("X-goog-api-key" in h and "Authorization" not in h for h in headers))
        url = "http://gem:8000/v1beta/models?pageSize=1000"
        got = providers.test("custom:GEM", gem, opener=Fake({url: google_400(url, NOT_VALID)}))   # its own key refused
        self.assertEqual((got["ok"], got["key"], got["error"]), (False, "refused", ""))

    def test_a_400_from_google_is_a_refused_key_only_when_it_says_so(self):
        url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"
        got = providers.test("google", {"GOOGLE_API_KEY": KEY}, opener=Fake({url: google_400(url, NOT_VALID)}))
        self.assertEqual((got["ok"], got["key"], got["error"], providers.said(got)[:11]), (False, "refused", "", "Key refused"))
        # a valid key from a region Google does not serve: its own words
        where = "User location is not supported for the API use."
        got = providers.test("google", {"GOOGLE_API_KEY": KEY}, opener=Fake({url: google_400(url, where)}))
        self.assertEqual((got["ok"], got["key"], got["error"]), (False, "not tested", "HTTP 400: " + where))
        # never a key among them, even one no pattern knows
        gem = {"MODEL_GEM": json.dumps({"base": "http://gem:8000/v1beta", "endpoints": {"chat": None, "gemini": "/models"}}),
               "MODEL_GEM_API_KEY": "gem-plain-0123456789"}
        url = "http://gem:8000/v1beta/models?pageSize=1000"
        got = providers.test("custom:GEM", gem, opener=Fake({url: google_400(url, "Key gem-plain-0123456789 is not enabled here.")}))
        self.assertEqual(got["error"], "HTTP 400: Key [REDACTED] is not enabled here.")
        # quoted across the cut to 300 characters: cut out first
        got = providers.test("custom:GEM", gem, opener=Fake({url: google_400(url, "x" * 270 + "Key gem-plain-0123456789")}))
        self.assertNotIn("gem-plain", got["error"])

    def test_a_wrong_key_also_accepted_means_the_server_checks_none(self):
        got = self.run_one(200, wrong=200)
        self.assertEqual((got["ok"], got["key"]), (True, "not checked"))
        self.assertEqual(providers.mark(got), "warn")
        self.assertIn("does not check keys", providers.said(got))
        # no key at all: one request, and the answer already says it
        fake = Fake({self.URL: 200})
        got = providers.test("custom", {"MODEL_API_URL": "http://lab:8000/v1"}, opener=fake)
        self.assertEqual((len(fake.seen), got["key"]), (1, "not checked"))


class Kept(unittest.TestCase):
    def test_results_are_kept_by_choice_without_a_key_and_forgotten(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"NULLIUS_HOME": home}):
            boom = urllib.error.HTTPError(Results.URL, 401, KEY, {}, io.BytesIO(KEY.encode()))
            got = providers.test("custom", {"MODEL_API_URL": "http://lab:8000/v1", "MODEL_API_KEY": KEY}, opener=Fake({Results.URL: boom}))
            providers.remember({"custom": got, "openai": dict(got)})
            text = Path(home, "data", "provider-tests.json").read_text()
            self.assertNotIn(KEY, text)
            self.assertNotIn("synthetic", text)
            providers.remember({"openai": None})
            self.assertEqual(list(providers.tests()), ["custom"])


if __name__ == "__main__":
    unittest.main()
