"""Check captured upstream requests through a run's relay before starting tasks.

Drivers may expose synthetic requests from their published clients. Unexposed
roles stay unchecked. Only successful checks are cached, for one hour, under
the exact request, source pins, options, credentials and provider route.
"""
import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request

from nullius import ondisk, paths
from . import relay

TTL = 3600
ROUTES = {"/v1/messages", "/v1/chat/completions", "/v1/responses", "/v1/decisions"}


class Rejected(ValueError):
    """The selected route did not accept the upstream's synthetic request."""


def response_matches(path, body, streamed, questions=None):
    """A response in the requested API, including its streamed form."""
    path = path.split("?", 1)[0]
    try:
        parts = [json.loads(line[5:].strip()) for line in relay.stream_lines(body)
                 if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]")] if streamed else [json.loads(body)]
    except (ValueError, UnicodeError):
        return False
    parts = [p for p in parts if isinstance(p, dict)]
    if path.endswith("/decisions"):
        return not streamed and any(relay.decision_answers(p.get("answers"), questions) for p in parts)
    if path.endswith("/messages"):
        return any(p.get("type") == ("message_stop" if streamed else "message") for p in parts)
    if path.endswith("/responses"):
        return any(p.get("type") in ("response.completed", "response.incomplete", "response.done") for p in parts) if streamed \
            else any(isinstance(p.get("output"), list) and p.get("status") != "failed" for p in parts)
    return any(isinstance(p.get("choices"), list) and p["choices"] for p in parts)


def check(requests, models, *, base, key, key_header, folder, identity, serving=None,
          reasoning=None, prices=None, ledger=None, timeout=60, upstreams=None, role_headers=None, route_paths=None):
    """Return each role's checked/cached status. Calls are recorded and budgeted;
    missing roles are reported by the caller, never inferred compatible. A role in
    ``upstreams`` ({role: (base, key)}, ``relay.Relay``'s) is asked on its own provider, its key sent
    as ``role_headers`` says."""
    if not isinstance(requests, list):
        raise Rejected("preflight requests must be a list")
    cache = os.path.join(paths.cache_dir(), "standard", "preflight")
    os.makedirs(cache, exist_ok=True)
    results = {}
    r = None
    try:
        for spec in requests:
            if not isinstance(spec, dict) or spec.get("role") not in models or str(spec.get("path")).split("?", 1)[0] not in ROUTES \
                    or not isinstance(spec.get("body"), dict) or not isinstance(spec["body"].get("model"), str) \
                    or not isinstance(spec.get("headers", {}), dict):
                raise Rejected("preflight request must name a selected role, an API path and its JSON body")
            role = spec["role"]
            model = models[role]
            headers = {k.lower(): v for k, v in (spec.get("headers") or {}).items()
                       if k.lower() in ("anthropic-beta", "anthropic-version")}
            on_base, on_key = (upstreams or {}).get(role, (base, key))
            fingerprint = json.dumps([identity, on_base, hashlib.sha256(on_key.encode()).hexdigest(),
                                      (role_headers or {}).get(role, key_header),
                                      serving, reasoning, model, spec["path"], spec["body"], headers], sort_keys=True)
            if route_paths and role in route_paths:
                fingerprint += route_paths[role]
            path = os.path.join(cache, hashlib.sha256(fingerprint.encode()).hexdigest() + ".json")
            try:
                with open(path) as f:
                    checked = json.load(f)
                valid = isinstance(checked, (int, float)) and 0 <= time.time() - checked < TTL
            except (OSError, ValueError):
                valid = False
            if valid:
                results[role] = "cached"
                continue
            if r is None:
                r = relay.Relay(base, key, folder, model=models.get("agent"), key_header=key_header, serving=serving,
                                reasoning=reasoning, prices=prices, ledger=ledger, unit_caps=False,
                                timeout=timeout, upstreams=upstreams or None, route_paths=route_paths, role_headers=role_headers).start()
            # the agent's route as the run's, unpinned: its key goes as key_header says, not as a bearer
            url = r.url("preflight-" + role, model=None if role == "agent" else model).removesuffix("/v1") + spec["path"]
            body = json.dumps(spec["body"]).encode()
            request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(request, timeout=timeout + 5) as response:
                    body = response.read()
                    streamed = "text/event-stream" in response.headers.get("Content-Type", "")
                    matches = response_matches(spec["path"], body, streamed, spec["body"].get("questions") or {})
            except (OSError, urllib.error.URLError, http.client.HTTPException) as e:
                status = e.code if isinstance(e, urllib.error.HTTPError) else "unreachable"
                advice = {401: "check the provider credentials", 403: "check the provider permissions",
                          402: "check provider credit and the run's spending cap", 429: "retry after the provider's rate limit clears"}.get(status)
                advice = advice or ("retry when the endpoint is reachable" if status == "unreachable" or status >= 500
                                    else "check the provider route and API/tool support")
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                raise Rejected(f"{role} ({model}): compatibility check failed (HTTP {status}); {advice}") from None
            calls = r.calls("preflight-" + role)
            if not matches or not calls or calls[-1].get("status") != 200 or (calls[-1].get("reply") or {}).get("end") == "failed":
                raise Rejected(f"{role} ({model}): compatibility check returned no successful model response")
            ondisk.write_whole(path, json.dumps(time.time()), mode=0o600)
            results[role] = "checked"
    finally:
        if r is not None:
            r.stop()
    return results
