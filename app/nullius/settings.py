"""The application's settings: every environment variable it reads, in one
table, and the one file it writes them to.

The user configuration ``settings.json`` is loaded at startup (``load``) — a variable already in the process environment wins over the
file — and read again (``refresh``) whenever the file has changed on disk
(``sync``, which the application calls before each request), so a file
edited by hand while the application runs counts from the next request,
without a restart; the Settings page edits
the same file (``save``) and names the keys in it that nothing reads (``unread``). What the page
shows for each variable is its *state*, never a secret's value: ``set`` from
the environment or from the file, or ``not set``, with a fixed mask and nothing else. Values are validated per variable before a byte is written; a
variable the process environment holds is shown read-only, because the file
could not override it anyway.

A model provider's record (``nullius.providers``) is one JSON-valued setting of the
``provider`` kind, without its key. There the environment does not replace the file:
its value is a partial JSON object merged over the file's (``merge_patch``), and the
page holds read-only only the fields the environment sets (``state``, ``locked``).

``example`` renders ``app/.env.example`` from the same table, so the two
cannot drift (a test compares them).
"""
from __future__ import annotations

import io
import os
import json
import re
import urllib.parse
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from nullius import ondisk

_PATH_OK = re.compile(r"^[^\x00-\x1f]{1,400}$")
_URL_OK = re.compile(r"^https?://[^\s/?#]+(?:[/?#]\S*)?$")
_REPO_OK = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_NAME_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SECRET_OK = re.compile(r"^[!-~]+$")   # printable ASCII, no spaces
_LOCAL_KEY_OK = re.compile(r"^[!-~]+$")   # the same, any length: a local server's key is often a word ("ollama", "EMPTY")
_TEXT_OK = re.compile(r"^[^\x00-\x1f]{1,400}$")
_MODEL_OK = re.compile(r"^~?[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$")     # an OpenRouter model id: [~]vendor/model[:variant]
# a provider choice each judge can use: a preset that serves its protocols, or custom (`local` alias);
# Decision's custom provider is a named one, the only kind whose record lists a decision protocol
_ID = r"[A-Z0-9]+(_[A-Z0-9]+)*"
_DECISION_PROVIDER_OK = re.compile(rf"^(typesafe|openrouter|openai|(custom|local):{_ID})$")
_LLM_JUDGE_OK = re.compile(rf"^(openrouter|openai|anthropic|(custom|local)(:{_ID})?)$")
# the protocols each judge speaks (``judge.client``: LLM_PROTOCOLS, DECISION_PROTOCOLS)
_LLM_PROTOCOL_OK = re.compile(r"^(chat|messages)$")
_DECISION_PROTOCOL_OK = re.compile(r"^(systemone|decisions|openai-decisions)$")
_ENVNAME_OK = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_BOOL = {"0", "1", "true", "false", "yes", "no"}


def _check(pattern: re.Pattern, what: str) -> Callable[[str], Optional[str]]:
    return lambda v: None if pattern.match(v) else what


def _paths(v: str) -> Optional[str]:
    return None if v and all(_PATH_OK.match(p) for p in v.split(os.pathsep)) else \
        f"one or more paths separated by {os.pathsep!r}, without control characters"


# Names an agent key may not take: the run's own, the shell's, and the ones that steer a process
_NOT_AGENT_KEYS = {"API_TOKEN", "OPENAI_API_KEY", "LLM_API_KEY", "API_URL", "OPENAI_BASE_URL", "LLM_BASE_URL", "API_MODEL_NAME",
                   "PATH", "HOME", "USER", "SHELL", "PWD", "LANG", "TERM", "TMPDIR", "PYTHONPATH", "PYTHONHOME",
                   "LD_PRELOAD", "LD_LIBRARY_PATH", "SSH_AUTH_SOCK"}


def reserved_name(n: str, records: bool = True) -> bool:
    """A name that is already something else's: a setting, a start-up option,
    another spelling of one, the run's own or the shell's. An agent key or a
    benchmark's secret may not take it. ``records``: a provider record's name
    too (a preset's, ``MODEL_<ID>``), which an agent key beside it in the
    settings file may not take; a benchmark's licence, kept apart and never in
    this environment (``secrets``), may."""
    if bool(_PROVIDER_VAR.match(n)) or getattr(BY_NAME.get(n), "kind", "") == "provider":
        return records
    return (n in BY_NAME or n in STARTUP or n in INSTEAD or n in _NOT_AGENT_KEYS or n.startswith("NULLIUS_")
            or bool(_ENDPOINT_VAR.match(n)))


def _agent_key_names(v: str) -> Optional[str]:
    names = [n.strip() for n in v.split(",") if n.strip()]
    for n in names:
        if not _ENVNAME_OK.match(n):
            return f"names in capitals, digits and underscores ({n!r} is not)"
        if reserved_name(n):
            return f"names of their own ({n} is already the name of something else)"
    if len(set(names)) != len(names):
        return "names, each once"
    return None


# Query parameters that carry a credential, whatever the service calls them
_CREDENTIAL_PARAM = re.compile(r"^(key|api[_-]?key|token|access[_-]?token|secret|password|auth|authorization|sig|signature)$", re.I)
_PUT_KEY = "put the key in the Key field"


def endpoint_url_problem(v: str) -> Optional[str]:
    """Why ``v`` cannot be an endpoint's URL, or None: an http(s) URL with a host, and no
    credential in it - no user or password, no query parameter named like a key - since
    the page shows it."""
    try:
        p = urllib.parse.urlsplit(v)
        p.port
    except ValueError:
        return "an http(s) URL with a host"
    if p.scheme not in ("http", "https") or not p.hostname or any(c.isspace() or ord(c) < 32 for c in v):
        return "an http(s) URL with a host"
    if "@" in p.netloc:
        return f"a URL without a user or password in it: {_PUT_KEY}"
    if any(_CREDENTIAL_PARAM.match(k) for k, _ in urllib.parse.parse_qsl(p.query, keep_blank_values=True)):
        return f"a URL without a key in its query: {_PUT_KEY}"
    return None


def endpoint_url_shown(v: str) -> str:
    """An endpoint's URL as the page shows it: as it is, or, when it holds a credential,
    with the user, the password and each key-like query value hidden."""
    if not endpoint_url_problem(v):
        return v
    try:
        p = urllib.parse.urlsplit(v)
    except ValueError:
        return SECRET_SHOWN
    netloc = ("[REDACTED]@" if "@" in p.netloc else "") + p.netloc.rpartition("@")[2]
    query = "&".join(f"{k}=[REDACTED]" if _CREDENTIAL_PARAM.match(k) else f"{k}={w}"
                     for k, w in urllib.parse.parse_qsl(p.query, keep_blank_values=True))
    return urllib.parse.urlunsplit((p.scheme, netloc, p.path, query, p.fragment))


def _hosts(v: str) -> Optional[str]:
    from nullius import hosts
    return hosts.validate_list(v)


def _constraints(v: str) -> Optional[str]:
    from nullius import constraints
    return constraints.validate_setting(v)


def _bool(v: str) -> Optional[str]:
    return None if v.lower() in _BOOL else "0, 1, true, false, yes or no"


@dataclass(frozen=True)
class Variable:
    name: str
    group: str
    purpose: str
    kind: str            # secret | localkey | endpoint | mirror | provider | path | paths | url | repo | name | bool | text | envname | hosts | constraints | model | llmprovider | decisionprovider | llmprotocol | decisionprotocol | envnames
    example: str = ""    # shown as a placeholder, written to .env.example as a comment

    @property
    def secret(self) -> bool:
        return self.kind in ("secret", "localkey")

    def validate(self, value: str) -> Optional[str]:
        """None when acceptable, else what the value should have been."""
        if "\n" in value or "\r" in value:
            return "a single line"
        if value != value.strip():
            return "no leading or trailing whitespace"
        if self.kind == "provider":
            from nullius import providers
            return providers.record_problem(self.name, value)
        return {
            "secret": _check(_SECRET_OK, "a nonempty single-line value without spaces"),
            "localkey": _check(_LOCAL_KEY_OK, "a nonempty single-line value without spaces"),
            "path": _check(_PATH_OK, "a path without control characters"),
            "paths": _paths,
            "url": _check(_URL_OK, "an http(s) URL"),
            "endpoint": endpoint_url_problem,
            "mirror": endpoint_url_problem,
            "repo": _check(_REPO_OK, "owner/name"),
            "name": _check(_NAME_OK, "letters, digits, dots, dashes or underscores (64 at most)"),
            "bool": _bool,
            "text": _check(_TEXT_OK, "a single line without control characters"),
            "envname": _check(_ENVNAME_OK, "an environment variable name (capitals, digits, underscores)"),
            "hosts": _hosts,
            "constraints": _constraints,
            "model": _check(_MODEL_OK, "a model id as OpenRouter lists it, vendor/model"),
            "llmprovider": _check(_LLM_JUDGE_OK, "a provider: openrouter, openai, anthropic, custom or custom:<endpoint id>"),
            "decisionprovider": _check(_DECISION_PROVIDER_OK, "a provider: typesafe, openrouter, openai or custom:<endpoint id>"),
            "llmprotocol": _check(_LLM_PROTOCOL_OK, "a protocol: chat or messages"),
            "decisionprotocol": _check(_DECISION_PROTOCOL_OK, "a protocol: systemone, decisions or openai-decisions"),
            "envnames": _agent_key_names,
        }[self.kind](value)


GROUPS = ["Model credentials", "Run hosts", "Custom keys", "Data providers"]
# The key a run on an OpenAI-compatible endpoint is sent with when the
# endpoint has no key: many such servers check none, but an
# OpenAI-compatible client refuses to start without one.
MODEL_KEY_PLACEHOLDER = "local"
# The OpenAI-compatible endpoint MODEL_API_URL and MODEL_API_KEY hold, by this name.
DEFAULT_ENDPOINT_NAME = "OpenAI-compatible"
# More OpenAI-compatible endpoints, each by an id: MODEL_<ID>_NAME, MODEL_<ID>_API_URL and
# MODEL_<ID>_API_KEY. A recipe records the id, not the name, so a rename keeps its recipes.
ENDPOINT_ID = re.compile(r"^(?=.{1,32}$)[A-Z0-9]+(?:_[A-Z0-9]+)*$")
_ENDPOINT_VAR = re.compile(r"^MODEL_([A-Z0-9]+(?:_[A-Z0-9]+)*)_(NAME|API_URL|API_KEY)$")
ENDPOINT_PARTS = ("NAME", "API_URL", "API_KEY")
# A custom provider's record, MODEL_<ID>: the id may not end like one of the old settings above
_PROVIDER_VAR = re.compile(r"^MODEL_(?!(?:.*_)?(?:NAME|API_URL|API_KEY)$)([A-Z0-9]+(?:_[A-Z0-9]+)*)$")

# What a person sets.
VARIABLES: List[Variable] = [
    Variable("MODEL_API_KEY", GROUPS[0], "The key of the OpenAI-compatible endpoint at MODEL_API_URL: a recipe on that endpoint is sent there with this key. Optional, for a server that checks none: without it the run is sent the word " + repr(MODEL_KEY_PLACEHOLDER) + " as its key. A run gets it as API_TOKEN, OPENAI_API_KEY and LLM_API_KEY in its environment - over stdin to a host - and never in a recipe or a log.", "localkey", "sk-…"),
    Variable("MODEL_API_URL", GROUPS[0], "The base URL of an OpenAI-compatible endpoint, API path included, required for a recipe on it: there is no default to fall back on, and the builder offers the endpoint only once it is set. It is shown on the page, so it holds no credential: no user or password, no key in its query. More custom providers, each with a name, are a record MODEL_<ID> and a key MODEL_<ID>_API_KEY. A run gets it as API_URL, OPENAI_BASE_URL and LLM_BASE_URL.", "endpoint", "https://…/v1"),
    Variable("OPENAI_API_KEY", GROUPS[0], "An OpenAI key, for a recipe whose provider is OpenAI: that run is sent to OpenAI's own base with this key, never with the model API key or its endpoint. It reaches the run as the model key does, and never a recipe or a log.", "secret"),
    Variable("OPENROUTER_API_KEY", GROUPS[0], "An OpenRouter key, for a recipe whose provider is OpenRouter: that run is sent to OpenRouter's own base with this key, never with the model API key or its endpoint. It reaches the run as the model key does, and never a recipe or a log.", "secret"),
    Variable("ANTHROPIC_API_KEY", GROUPS[0], "An Anthropic key, for a run of the Nullius standard whose agent speaks Anthropic's Messages, and for the LLM judge: the calls go to Anthropic's own base with this key. Only the relay and the judge hold it, never an agent, a recipe or a log.", "secret"),
    Variable("GOOGLE_API_KEY", GROUPS[0], "A Google AI Studio key, for a run of the Nullius standard whose agent speaks Gemini's own API: the calls go to Google's own base with this key. Only the relay holds it, never an agent, a recipe or a log.", "secret"),
    Variable("TYPESAFE_API_KEY", GROUPS[0], "A TypeSafe key, for the Decision judgement on TypeSafe's own base: sent as a bearer header there and nowhere else.", "secret", "ts-…"),
    Variable("DECISION_PROVIDER", GROUPS[0], "The provider the Decision judgement is asked on: one that serves a decision protocol, such as typesafe or openrouter, with that provider's own key. Unset: TypeSafe when its key is set, else OpenRouter when its key is.", "decisionprovider"),
    Variable("DECISION_PROTOCOL", GROUPS[0], "The decision protocol Decision is asked in, on a provider that serves more than one: systemone, decisions or openai-decisions. Unset, or one the provider does not serve: on OpenRouter systemone for TypeSafe's models and decisions for another maker's, else the first the provider serves.", "decisionprotocol"),
    Variable("DECISION_MODEL", GROUPS[0], "The Decision model, as the provider names it: on TypeSafe jev-latest, on OpenRouter ~typesafe/jev-latest or typesafe/jev-1.14. Unset: the provider's default.", "model"),
    Variable("LLM_JUDGE_PROVIDER", GROUPS[0], "The provider of the LLM judgement, the second judgement beside Decision: openrouter, openai, anthropic, custom (the endpoint at MODEL_API_URL) or custom:<ID> (a custom provider), asked with that provider's own key and base from the model providers above. local and local:<ID> are read as custom. Unset: the first of them that is set, Anthropic last.", "llmprovider"),
    Variable("LLM_JUDGE_PROTOCOL", GROUPS[0], "The protocol the LLM judge is asked in, on a provider that serves both: chat (OpenAI Chat Completions) or messages (Anthropic Messages). Unset, or one the provider does not serve: the first the provider serves, chat before messages.", "llmprotocol"),
    Variable("LLM_JUDGE_MODEL", GROUPS[0], "The model of the LLM judgement, as its provider names it (on OpenRouter, vendor/model). It is asked the same questions as Decision and answers them as JSON; its numbers are what it states, so a choice or a score carries no confidence.", "model"),
    *(Variable(name, GROUPS[0], f"Unsupported overrides for {title}. Use a Custom provider to configure endpoints.", "provider")
      for name, title in (("OPENROUTER", "OpenRouter"), ("OPENAI", "OpenAI"), ("ANTHROPIC", "Anthropic"), ("GOOGLE", "Google"), ("TYPESAFE", "TypeSafe"))),
    Variable("AGENT_KEYS", GROUPS[2], "The names of the agent keys this file holds, comma-separated: the keys an agent needs of its own vendor, beside the model's (Cursor's CLI agent a CURSOR_API_KEY, Copilot's a GH_TOKEN). Each is a line of its own in this file. A Harbor run gets every one of them in its environment - over stdin to a host - and a Nullius standard run's never; none is ever written into a recipe or a log.", "envnames"),
    Variable("HOSTS", GROUPS[1], "Machines a recipe can run on, over ssh: an alias from ~/.ssh/config, or user@host[:port][:/path/to/key]. Only the name is stored; keys stay where they are.", "hosts", "user@host[:port][:/path/to/key]"),
    Variable("HF_ENDPOINT", GROUPS[3], "Where Hugging Face downloads go: https://huggingface.co when unset, or a mirror's address. A run's dataset downloads, installs and drivers get it as HF_ENDPOINT before they load huggingface_hub; the environment wins over this file, a run on a host is sent it.", "mirror", "https://hf-mirror.com"),
    Variable("HOST_CONSTRAINTS", GROUPS[1], "What Nullius may use on a machine: a JSON object from local (this machine) or a host's entry to its constraints (cpus, memory_mb, processes, concurrency, cpu_set, gpu_ids). A constraint not set is no constraint.", "constraints", '{"local": {"cpus": 4, "memory_mb": 8192}}'),
]
# Read by the application but not offered on the page: each has a
# command-line form, a test-only use, or a default nobody changes. The
# server's address and port are read once, at start: the running server's
# own page could not change them.
STARTUP: Dict[str, str] = {
    "NULLIUS_HOME": "a separate profile with config/, data/ and cache/ directories",
    "NULLIUS_CATALOGUE": "the user catalogue directory (default catalogue/ in the user data directory)",
    "NULLIUS_PRICES": "the model price list file (default prices.json in the user configuration directory); set for a run on a host",
    "NULLIUS_ALLOW_DIRECT_EGRESS": "direct web access for eligible agents on isolated runners (1 to enable; off by default)",
    "APP_HOST": "the address the server binds (default 127.0.0.1, or --host)",
    "APP_PORT": "the port the server listens on (default 5057, or --port)",
    "JOB_ROOTS": "job roots to open at start (or the command-line argument)",
    "WORKSPACES_DIR": "where workspaces are kept (default workspaces/ in the user data directory)",
    "WORKSPACE": "the name the start-up roots open as (or the picker's name field)",
    "DATASET_ROOTS": "local dataset checkouts to look in for task files",
    "DEBUG": "the Werkzeug debugger (or --no-debug)",
    "LEADERBOARD_UNCHECKED_LABELS": "whether the Leaderboard counts task labels not checked at a run's benchmark version: omit (default) or include",
    "RUNS_DIR": "where runs started from the builder keep their script, log and job (default runs/ in the user data directory)",
    "HARBOR_PINS": "where the Harbor a recipe pins is built and kept on this machine (default harbor-pins/ beside the runs)",
    "STANDARD_DIR": "where the Nullius standard installs agents, Modules and benchmark upstreams (default standard/ in the user data directory)",
    "STANDARD_DATA_DIR": "where the Nullius standard keeps the datasets it downloads, which can be gigabytes (default datasets/ in STANDARD_DIR)",
    "SECRETS_DIR": "where each benchmark's licences (Settings → Custom keys) and the Hugging Face token (Settings → Data providers) are kept (default secrets/ in the user configuration directory)",
}
BY_NAME: Dict[str, Variable] = {v.name: v for v in VARIABLES}
LOADED_KEYS: set = set()   # variables ``load`` set from the file (so: not held by the process environment)
# A provider record both the process environment and the file hold: the environment's own partial value,
# merged over the file's into the process environment (``merge_patch``)
ENV_PART: Dict[str, str] = {}
_FROM: Dict[str, str] = {}  # which file each of them came from, so a refresh of one file never drops another's
# Names other tools give the model settings, and names this application
# used before: a file written with one is read by nobody here, and the page
# says which of its own names was meant - for HOST and PORT, a start-up
# option, read at start. OPENAI_API_KEY and OPENROUTER_API_KEY are its own:
# the keys a recipe on OpenAI or on OpenRouter is sent with.
# The Decision judge's settings before it had that name: still read (``judge.client``), and taken out of
# the file when the page saves the new one, so a saved choice survives the rename.
RENAMED: Dict[str, str] = {"SYSTEM_ONE_PROVIDER": "DECISION_PROVIDER", "SYSTEM_ONE_PROTOCOL": "DECISION_PROTOCOL",
                           "SYSTEM_ONE_MODEL": "DECISION_MODEL"}
INSTEAD: Dict[str, str] = {**RENAMED, "API_TOKEN": "MODEL_API_KEY", "API_URL": "MODEL_API_URL", "OPENAI_BASE_URL": "MODEL_API_URL",
                           "API_KEY_TYPESAFE": "TYPESAFE_API_KEY", "JUDGE_MODEL": "LLM_JUDGE_MODEL", "HOST": "APP_HOST", "PORT": "APP_PORT"}


def parse(path: str) -> List[Tuple[str, Optional[str], Optional[str]]]:
    """The file as a list of (line, key, value): key and value are None for
    a comment or blank line. Quotes around a value are dropped."""
    if not os.path.isfile(path):
        return []
    with open(path, "rb") as fh:
        return _entries(fh.read(), str(path).endswith(".json"))


def _entries(data: bytes, as_json: bool) -> List[Tuple[str, Optional[str], Optional[str]]]:
    """``parse`` of a file's bytes."""
    out = []
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") as fh:
        if as_json:
            try:
                values = json.load(fh)
            except (ValueError, UnicodeError) as e:
                raise ValueError("Settings file is not valid JSON; it has not been changed.") from e
            if not isinstance(values, dict) or any(
                not isinstance(k, str) or not _ENVNAME_OK.fullmatch(k) or
                not isinstance(v, str) or any(c in v for c in "\0\r\n")
                for k, v in values.items()
            ):
                raise ValueError("Settings must be an object of variable names and single-line strings.")
            return _renamed([(f"{key}={value}", key, value) for key, value in values.items()])
        for raw in fh:
            line = raw.rstrip("\n")
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                out.append((line, None, None))
                continue
            key, _, value = s.partition("=")
            out.append((line, key.strip(), value.strip().strip('"').strip("'")))
    return _renamed(out)


def _renamed(entries: List[Tuple[str, Optional[str], Optional[str]]]) -> List[Tuple[str, Optional[str], Optional[str]]]:
    """A setting written under its old name (``RENAMED``) read as its new one, its line too, so the page
    shows it set and the next save writes the new name. A file that holds both keeps the new name's
    value; the old line stays unread until a save of the new one takes it out."""
    present = {k for _, k, _ in entries if k}
    out = []
    for line, key, value in entries:
        new = RENAMED.get(key or "")
        if new and new not in present:
            line, key = line.replace(key, new, 1), new
        out.append((line, key, value))
    return out


def json_object(text: Optional[str]) -> Optional[dict]:
    """``text`` as a JSON object, or None when it is not one."""
    try:
        got = json.loads(text or "")
    except ValueError:
        return None
    return got if isinstance(got, dict) else None


def merge_patch(target, patch):
    """``patch`` applied to ``target`` as RFC 7396 says: objects merge key by
    key, ``null`` removes a key, anything else replaces."""
    if not isinstance(patch, dict):
        return patch
    out = dict(target) if isinstance(target, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merge_patch(out.get(k), v)
    return out


def compose(first: dict, then: dict) -> dict:
    """One patch that does ``first`` and then ``then``, its nulls kept, so a
    preset below them still loses a field either removes."""
    out = dict(first)
    for k, v in then.items():
        out[k] = compose(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def is_record(name: str) -> bool:
    """Whether ``name`` is a provider record: a preset's additions or a custom provider's ``MODEL_<ID>``."""
    var = BY_NAME.get(name)
    return var.kind == "provider" if var else bool(_PROVIDER_VAR.match(name)) and bool(ENDPOINT_ID.match(name[6:]))


def _merge_env(name: str, file_value: str) -> None:
    """The process environment's value of a record: the environment's own
    partial object (kept in ``ENV_PART``) merged over the file's. A value
    that is not an object wins whole, as any other setting does."""
    part = ENV_PART.setdefault(name, os.environ.get(name, ""))
    first, then = json_object(file_value) or {}, json_object(part)
    os.environ[name] = json.dumps(compose(first, then)) if then is not None else part


def locked(name: str) -> List[str]:
    """The fields of a record the process environment sets: ``base``, ``endpoints.chat``. The page holds only these read-only."""
    part = json_object(ENV_PART.get(name, os.environ.get(name) if name not in LOADED_KEYS else None))
    if part is None:
        return []
    return sorted(f"{k}.{p}" if isinstance(v, dict) else k
                  for k, v in part.items() for p in (v if isinstance(v, dict) else [None]))


def load(path: str) -> set:
    """Apply the file to the process environment: existing variables win.
    Returns the names the file supplied."""
    applied = set()
    for _, key, value in parse(path):
        if key and key not in os.environ:
            os.environ[key] = value or ""
            applied.add(key)
        elif key and key not in LOADED_KEYS and is_record(key):
            _merge_env(key, value or "")
            _FROM[key] = os.path.abspath(path)
    LOADED_KEYS.update(applied)
    _FROM.update((k, os.path.abspath(path)) for k in applied)
    return applied


def refresh(path: str) -> Dict[str, List[str]]:
    """The file as it is now, under ``load``'s rule, for a file written or
    edited while the application runs (``sync`` calls it when the file has
    changed): a key the process environment lacks is applied; a key the file
    supplied follows the file - a new value, or gone when its line is; a
    variable the process was started with still wins. A key taken out of
    the environment (a removal saved from the page, a test) is not put back.
    Returns what changed, by name and never by value: the keys ``loaded``,
    ``updated`` and ``removed``, each sorted."""
    here = os.path.abspath(path)
    values = in_file(path)
    done: Dict[str, List[str]] = {"loaded": [], "updated": [], "removed": []}
    for key in [k for k in LOADED_KEYS if _FROM.get(k) == here and k not in values]:
        if os.environ.pop(key, None) is not None:
            done["removed"].append(key)
        LOADED_KEYS.discard(key)
    for key in [k for k in ENV_PART if _FROM.get(k) == here]:
        before = os.environ.get(key)
        _merge_env(key, values.get(key, ""))
        if os.environ.get(key) != before:
            done["updated"].append(key)
    for key, value in values.items():
        if key in ENV_PART:
            continue
        if key in LOADED_KEYS:
            if key in os.environ and os.environ[key] != value:
                os.environ[key] = value
                done["updated"].append(key)
        elif key not in os.environ:
            os.environ[key] = value
            LOADED_KEYS.add(key)
            _FROM[key] = here
            done["loaded"].append(key)
        elif is_record(key):
            _merge_env(key, value)
            _FROM[key] = here
            done["updated"].append(key)
    return {k: sorted(v) for k, v in done.items()}


_SEEN: Dict[str, Optional[tuple]] = {}   # the file as last read by ``sync``: its stat, or None when it was absent


def sync(path: str) -> Dict[str, List[str]]:
    """``refresh`` when the file is not as it was last read - another
    size, time or inode, or come or gone - and nothing otherwise, so a
    request costs one stat. Returns what ``refresh`` returns, every list
    empty when the file was as read."""
    here = os.path.abspath(path)
    try:
        st = os.stat(here)
        now: Optional[tuple] = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        now = None
    if here in _SEEN and _SEEN[here] == now:
        return {"loaded": [], "updated": [], "removed": []}
    done = refresh(path)
    _SEEN[here] = now
    return done


HF_ENDPOINT_DEFAULT = "https://huggingface.co"


def hf_endpoint(env=None) -> str:
    """The Hugging Face endpoint a run's downloads use, without a final slash:
    HF_ENDPOINT from the environment (saved settings included, ``load``), or
    "" for the default - unset, the default itself, or not a usable URL."""
    v = ((os.environ if env is None else env).get("HF_ENDPOINT") or "").strip().rstrip("/")
    return "" if not v or v == HF_ENDPOINT_DEFAULT or endpoint_url_problem(v) else v


def in_file(path: str) -> Dict[str, str]:
    return {k: v or "" for _, k, v in parse(path) if k}


def values_of(data: bytes) -> Dict[str, str]:
    """``in_file`` of settings.json's bytes, read once by the caller."""
    return {k: v or "" for _, k, v in _entries(data, True) if k}


def agent_key_names(env=None) -> List[str]:
    """The agent keys' names, as AGENT_KEYS lists them, each once: a name that
    is not one, or is already something else's (``reserved_agent_keys``), is
    left out, never the whole list."""
    out: List[str] = []
    for n in (n.strip() for n in (os.environ if env is None else env).get("AGENT_KEYS", "").split(",")):
        if _ENVNAME_OK.match(n) and not reserved_name(n) and n not in out:
            out.append(n)
    return out


def reserved_agent_keys(env=None) -> List[str]:
    """The names AGENT_KEYS lists that are now something else's (a provider record's)."""
    return [n for n in dict.fromkeys(n.strip() for n in (os.environ if env is None else env).get("AGENT_KEYS", "").split(","))
            if _ENVNAME_OK.match(n) and reserved_name(n)]


def agent_key_values(env=None) -> Dict[str, str]:
    """Each agent key that holds a value: what a Harbor run is sent."""
    env = os.environ if env is None else env
    return {n: env[n] for n in agent_key_names(env) if env.get(n)}


def _custom_record(name: str, env) -> bool:
    """A custom provider's record that ``env`` holds: ``MODEL_<ID>`` whose value is a JSON object. Another
    value under such a name (a shell's MODEL_PATH) is not one."""
    return is_record(name) and name not in BY_NAME and json_object(env.get(name)) is not None


def endpoint_ids(env=None) -> List[str]:
    """The ids of the custom providers (the named OpenAI-compatible endpoints): every id whose record,
    ``MODEL_<ID>``, or one of whose old settings is set."""
    env = os.environ if env is None else env
    return sorted({m.group(1) for m in map(_ENDPOINT_VAR.match, env) if m and ENDPOINT_ID.match(m.group(1))}
                  | {n[6:] for n in env if _custom_record(n, env)})


def endpoint_settings(i: str) -> List[str]:
    """The settings of the custom provider ``i``: its record, then its old name and URL, and its key."""
    return [f"MODEL_{i}"] + [f"MODEL_{i}_{part}" for part in ENDPOINT_PARTS]


def endpoint_names(env=None) -> List[str]:
    """Every setting of a custom provider that ``env`` holds: what a run never inherits."""
    env = os.environ if env is None else env
    return sorted(n for n in env if _ENDPOINT_VAR.match(n) or _custom_record(n, env))


def endpoint_variable(name: str) -> Optional[Variable]:
    """A custom provider's setting as the page and ``save_many`` treat it, or None for another name."""
    if is_record(name) and name not in BY_NAME:
        return Variable(name, GROUPS[0], f"The record of the custom provider {name[6:]}, as a JSON object without the key.", "provider")
    m = _ENDPOINT_VAR.match(name)
    if not m or not ENDPOINT_ID.match(m.group(1)):
        return None
    what, kind = {"NAME": ("name", "text"), "API_URL": ("URL", "endpoint"), "API_KEY": ("key, optional", "localkey")}[m.group(2)]
    return Variable(name, GROUPS[0], f"The {what} of the OpenAI-compatible endpoint {m.group(1)}.", kind)


def new_endpoint_id(name: str, taken) -> str:
    """An id for a new endpoint, from its name: capitals, digits and underscores, not one of ``taken``."""
    base = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")[:28].strip("_") or "ENDPOINT"
    n, out = 1, base
    while out in taken or not _PROVIDER_VAR.match("MODEL_" + out):     # never an id whose record reads as an old setting
        n += 1
        out = f"{base}_{n}"
    return out


def agent_variable(name: str) -> Variable:
    """An agent key as the page and ``save_many`` treat it: a secret of its own."""
    return Variable(name, GROUPS[2], f"An agent key, {name}: sent to Harbor runs, to the agent that reads it.", "secret")


def changing(path: str):
    """One change of the file at a time, the page's and the command's: a lock beside it, owner-only like the file."""
    path = os.fspath(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    return ondisk.locked(path + ".lock")


def _write_lines(path: str, lines: List[str]) -> None:
    """Atomically replace one owner-only settings file; never print values."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    if str(path).endswith(".json"):
        values = {line.partition("=")[0]: line.partition("=")[2]
                  for line in lines if "=" in line and not line.lstrip().startswith("#")}
        text = json.dumps(values, indent=2, ensure_ascii=False) + "\n"
    else:
        text = "\n".join(lines) + ("\n" if lines else "")
    ondisk.write_whole(path, text, mode=0o600)


def take(path: str, name: str) -> Optional[str]:
    """Move a line out of the file: ``name``'s value, its line removed and,
    when the file put it there, its variable gone from the process
    environment; None when the file has no such line. Only for a name no
    setting reads (``unread``)."""
    if name in BY_NAME or name in STARTUP or name in set(agent_key_names()):
        raise ValueError(f"{name} is a setting of its own; it is not moved")
    path = os.fspath(path)
    if name not in in_file(path):
        return None                     # nothing to take: no lock, nothing created
    with changing(path):
        value = in_file(path).get(name)
        if value is None:
            return None
        lines = [line for line, key, _ in parse(path) if key != name]
        while lines and not lines[-1].strip():
            lines.pop()
        _write_lines(path, lines)
        if name in LOADED_KEYS:
            os.environ.pop(name, None)
            LOADED_KEYS.discard(name)
    return value


def unread(path: str) -> List[dict]:
    """Keys in the file that no setting or start-up option reads, each with
    the page's own name when it is a known other spelling (``API_TOKEN``):
    the file applies them to the environment, but nothing here reads them.
    """
    keys = set(agent_key_names()) | set(agent_key_names(in_file(path)))
    return [{"name": k, "instead": INSTEAD.get(k, "")} for k in in_file(path)
            if k not in BY_NAME and k not in STARTUP and k not in keys and not endpoint_variable(k)]


# What a page shows of a secret that is set: the same eight stars whatever it is, so not even its length
# says anything about it.
SECRET_SHOWN = "********"

# Said beside an endpoint set without a key.
LOCAL_KEY_ADVICE = "No key: the run is sent the word " + repr(MODEL_KEY_PLACEHOLDER) + ". Fine for a server that checks none, but a key is advised."


def state(var: Variable, file_values: Dict[str, str]) -> dict:
    """What the page shows: where the value comes from, never a secret."""
    value = os.environ.get(var.name)
    source = "unset" if value is None else ("file" if var.name in LOADED_KEYS else "environment")
    shown = "" if value is None else (SECRET_SHOWN if var.secret else endpoint_url_shown(value) if var.kind == "endpoint" else value)
    # an endpoint's URL saved or set before it was shown: said, and not saved again until fixed
    problem = endpoint_url_problem(value) if var.kind == "endpoint" and value else None
    # constraints set in the environment or the file by hand: said, and every run refused until fixed
    invalid = _constraints(value) if var.kind == "constraints" and value else None
    record = var.kind == "provider"
    if record and value:
        why = var.validate(value)
        problem = why and f"a provider record: {why}"
    return {"name": var.name, "group": var.group, "purpose": var.purpose, "kind": var.kind, "secret": var.secret,
            "example": var.example, "source": source, "shown": shown,
            # a record's environment fields are merged over the file's, never a whole value shadowing it
            "shadowed": not record and source == "environment" and var.name in file_values and file_values[var.name] != value,
            "locked": locked(var.name) if record else [],
            "advice": LOCAL_KEY_ADVICE if var.kind == "localkey" and value is None and (
                os.environ.get(var.name[:-3] + "URL") or (json_object(os.environ.get(var.name[:-8])) or {}).get("base")) else "",
            "problem": (f"This must be {problem}." if record else f"This URL must be {problem}.") if problem
                       else f"{var.name} must be {invalid}." if invalid else ""}


def states(path: str) -> List[dict]:
    """Every variable's state as the process environment holds it, the file
    read only to say which values it shadows: a key written by hand after
    start reads as before until ``refresh`` (``sync``, before a request) applies it."""
    fv = in_file(path)
    return ([state(v, fv) for v in VARIABLES] + [state(agent_variable(n), fv) for n in agent_key_names()]
            + [state(endpoint_variable(n), fv) for i in endpoint_ids() for n in endpoint_settings(i)])


def save(path: str, name: str, value: Optional[str]) -> None:
    """One variable: see ``save_many``."""
    save_many(path, {name: value})


def _valid(changes: Dict[str, Optional[str]]) -> None:
    """Every value valid, or ValueError naming each that is not."""
    problems = []
    listed = changes.get("AGENT_KEYS") if "AGENT_KEYS" in changes else os.environ.get("AGENT_KEYS", "")
    agents = set() if listed is None or _agent_key_names(listed) else {n.strip() for n in listed.split(",") if n.strip()}
    agents |= set(agent_key_names())                  # a key being removed with its name is still one this file may hold
    for name, value in changes.items():
        var = BY_NAME.get(name) or endpoint_variable(name) or (agent_variable(name) if name in agents else None)
        if var is None:
            problems.append(f"{name} is not a setting this application reads.")
        elif value is not None:
            why = var.validate(value)
            if why:
                problems.append(f"{name} must be {why}.")
    if problems:
        raise ValueError(" ".join(problems))


def _not_shadowed(path: str, changes: Dict[str, Optional[str]]) -> None:
    """ValueError when a custom provider's old name or URL is set while the file's record of it now holds
    that field: the edit would be saved and never read (``providers.record``)."""
    old = [(n, m.group(1), "name" if m.group(2) == "NAME" else "base") for n, v in changes.items()
           if v is not None and (m := _ENDPOINT_VAR.match(n)) and m.group(2) != "API_KEY" and f"MODEL_{m.group(1)}" not in changes]
    if not old:
        return
    held = in_file(path)
    for name, i, field in old:
        if field in (json_object(held.get(f"MODEL_{i}")) or {}):
            raise ValueError(f"{name} is now part of the provider record MODEL_{i}. Reload, then save again.")


def save_many(path: str, changes) -> Dict[str, Optional[str]]:
    """Set (or, with None, remove) variables in the file, keeping every
    other line as it was, and apply each change to the process environment
    unless the environment already held that variable. Every value is
    validated before any is written - one bad value and nothing changes;
    the file is read, changed and written whole under ``changing``'s lock,
    to a temporary name beside the target, then renamed, and the environment
    changed before the lock is let go. ``changes`` may be a function of the
    file's values, called under the lock, so it changes what is there now.
    Returns the changes made."""
    path = os.fspath(path)
    if not callable(changes):
        _valid(changes)
    with changing(path):
        if callable(changes):
            changes = changes(in_file(path))
            if not changes:
                return changes
            _valid(changes)
        _not_shadowed(path, changes)
        # a setting saved under its new name takes its old one out of the file
        old = {o for o, n in RENAMED.items() if n in changes and o not in changes}
        lines, done = [], set()
        for line, key, _ in parse(path):
            if key in old:
                if key in LOADED_KEYS:
                    os.environ.pop(key, None)
                    LOADED_KEYS.discard(key)
                continue
            if key in changes:
                value = changes[key]
                if value is not None and key not in done:
                    lines.append(f"{key}={value}")
                done.add(key)       # a duplicate line is dropped rather than kept
                continue
            lines.append(line)
        for name, value in changes.items():
            if value is not None and name not in done:
                lines.append(f"{name}={value}")
        while lines and not lines[-1].strip():
            lines.pop()
        _write_lines(path, lines)
        for name, value in changes.items():
            if is_record(name) and name in os.environ and name not in LOADED_KEYS:
                _merge_env(name, value or "")     # a record: the environment's fields stay over the file's
                _FROM[name] = os.path.abspath(path)
                continue
            if name in os.environ and name not in LOADED_KEYS:
                continue        # the process environment holds it; the file is for the next start
            if value is None:
                os.environ.pop(name, None)
                LOADED_KEYS.discard(name)
            else:
                os.environ[name] = value
                LOADED_KEYS.add(name)
                _FROM[name] = os.path.abspath(path)
    return changes


def example() -> str:
    """``app/.env.example``: every variable, its purpose and an example,
    none of them set."""
    out = ["# Environment variable reference. Configure Nullius through Settings,",
           "# which saves to your user settings.json, or export variables for automation.",
           "# Existing app/.env files can be imported with nullius migrate --from CHECKOUT.",
           "# Process environment variables win over saved settings. Never commit secrets.",
           ""]
    out.append("# Start-up options, not on the Settings page:")
    for name, what in STARTUP.items():
        out.append(f"#   {name}: {what}")
    out.append("")
    for g in GROUPS:
        if not any(v.group == g for v in VARIABLES):
            continue                 # a group of names read from elsewhere (the agent keys): none to list here
        out.append(f"# --- {g} ---")
        for v in VARIABLES:
            if v.group != g:
                continue
            out.append(f"# {v.purpose}")
            if v.example:
                out.append(f"#   e.g. {v.example}")
            out.append(f"{v.name}=")
        out.append("")
    return "\n".join(out)
