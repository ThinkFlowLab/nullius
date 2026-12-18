# Model providers

Where model calls go, and with which key.

| Provider | Key | Base | Protocols |
| --- | --- | --- | --- |
| OpenRouter | `OPENROUTER_API_KEY` | `https://openrouter.ai/api/v1` | `chat`, `responses`, `messages`, `systemone`, `decisions` |
| OpenAI | `OPENAI_API_KEY` | `https://api.openai.com/v1` | `chat`, `responses`, `openai-decisions` |
| Anthropic | `ANTHROPIC_API_KEY` | `https://api.anthropic.com/v1` | `messages` |
| Google | `GOOGLE_API_KEY` | `https://generativelanguage.googleapis.com/v1beta` | `gemini` |
| TypeSafe | `TYPESAFE_API_KEY` | `https://api.typesafe.ai/v1` | `systemone` |
| Custom | A name, a base URL, an optional key | Ollama, vLLM, LM Studio, a gateway or a hosted service | Any; the endpoints you list come first |

The first five are presets: their name, base, key setting and listed
endpoints are fixed. To configure other endpoints, add a Custom provider.
Existing preset overrides are ignored; move them to a Custom provider.

## Protocols

A protocol is a wire format: the request and reply shapes, the default path
and how the key is sent.

| Protocol | Format | Default path | Key sent as |
| --- | --- | --- | --- |
| `chat` | OpenAI Chat Completions | `/chat/completions` | Bearer |
| `responses` | OpenAI Responses | `/responses` | Bearer |
| `messages` | Anthropic Messages | `/messages` | Bearer on OpenRouter, `x-api-key` and `anthropic-version` elsewhere |
| `gemini` | Google Gemini (`generateContent`) | `/models` | `x-goog-api-key` |
| `systemone` | TypeSafe Decision | `/systemone` | Bearer |
| `decisions` | OpenRouter Decisions (alpha) | `/decisions` | Bearer |
| `openai-decisions` | OpenAI Decisions (beta) | `/decisions` | Bearer |

| Feature | Asks for |
| --- | --- |
| A run | What its agent speaks (`model.apis` in its definition); a Harbor run, `chat`. A benchmark's judge and user simulator, their own `apis`, default `chat` |
| LLM judge | `chat` or `messages`. When both are available, `chat` unless [`LLM_JUDGE_PROTOCOL`](llm-judge.md) selects `messages` |
| Decision | `systemone`, `decisions` or `openai-decisions` |

Anthropic is offered to agents that speak `messages`. It is not offered to an
agent that speaks only `chat`, to a Harbor recipe, or to a judge or user simulator
that speaks only `chat`.
Google is offered to agents that speak `gemini`, the same way.
Run refuses a recipe whose provider does not serve what it asks for.

### Gemini

Google's own API, as its clients call it: AI Studio keys, not Vertex.

| | |
| --- | --- |
| Point a client at the relay | `GOOGLE_GEMINI_BASE_URL={base}` and `GOOGLE_API_KEY={key}`; the client adds `/v1beta` |
| The model | Named in the path: the run's model is put there, the one asked recorded as `model_asked` |
| Recorded, counted, capped | `generateContent` and `streamGenerateContent`, as any call; `countTokens` is free |
| A stream without `alt=sse` | Reaches its caller whole, at its end |
| `--reasoning` | Refused for the agent's model: its calls go as the agent sends them |
| Replay, `preflight` requests | Not for this API |
| A body that is not a JSON object | Refused with a 400, unsent |
| Fidelity | Reads no Gemini request: `no requests` |

On OpenRouter, whose base is fixed, a run may choose the serving providers of a
model: **Served by** on the builder's Model step, or
[`--served-by`](../cli/run.md#serving-providers).

## Configure a provider

1. **Settings → Model providers → + Add**: choose a preset or **Custom**, then enter its key or base. Click **Done** to save.
2. **Remove** clears the provider's key, or a custom provider's base and key. A value set in the process environment is removed there.
3. In the builder's Model step, choose the provider, then search its model list or enter an exact model ID. See [model selection](../builder.md#which-providers).

## Test a provider

**Test** on a provider card asks the provider with its saved settings. **Test all** tests every configured card. It sends only `GET` requests that cost nothing,
never a chat or completion request:

| Provider | Requests |
| --- | --- |
| OpenAI | `GET /v1/models` with the key |
| Anthropic | `GET /v1/models?limit=1000` with `x-api-key` and `anthropic-version` |
| Google | `GET /v1beta/models?pageSize=1000` with `x-goog-api-key`; a 400 saying "API key not valid" is a refused key, another shows Google's message |
| OpenRouter | `GET /api/v1/models` without the key (the list is public), then `GET /api/v1/key` with the key |
| Custom | `GET <base>/models` with the key, then the same request with a wrong key |
| TypeSafe | `GET /v1/models` with the key |

If a custom provider also answers the
wrong key, or has no key, the card says **does not check keys**.
A custom provider at OpenRouter’s base uses its key-information endpoint too.
A custom server without model listing reports **key not verified**; this does not establish that its key is invalid.

Review shows a notice when the recipe's provider failed its last
test, and Run still starts.

## Custom providers

A recipe on a removed provider stays marked on Review until another provider is chosen.

A key is never shown. The base holds no credential: Settings
refuses a URL with a user or a password in it, or a query parameter named like
a key (`key`, `api_key`, `token`, `secret`, `password`, `auth`, `sig` and the
like), and asks for the key in the Key field. A URL set before, in the file or
the environment, that fails this check is shown with those parts hidden and a
warning; the provider is not offered to runs or judges until it is fixed.

A rename does not break a recipe.

### Endpoints

**Endpoints** lists only supported, read-only endpoints for presets. Custom
providers have an editable row for every protocol. An empty row uses the base
and the protocol's default path. A row holds a path,
appended to the base with one slash (`/v2/chat` on `https://gw.example/v1` is
`https://gw.example/v1/v2/chat`), or a full URL, which passes the checks a base
gets. A path has no `..` segment. A row you fill also says that the provider
serves that protocol: pickers list such providers first, and a judge uses a
protocol that the provider lists before one that it does not. A base on a
preset's host suggests that preset's endpoints. Run relays forward the agent's
paths below the base URL; endpoint rows configure provider tests and judges.

If one provider serves both decision formats, set at least one of them: both
default to `/decisions`.

## Settings file and environment

A provider is one setting that holds a JSON object, without the key. The key is
a setting of its own.

| Setting | Holds |
| --- | --- |
| `MODEL_<ID>` | A custom provider: `name`, `base`, `endpoints` |
| `MODEL_<ID>_API_KEY` | Its key (secret) |
| `OPENROUTER`, `OPENAI`, `ANTHROPIC`, `GOOGLE`, `TYPESAFE` | Unsupported overrides; use Custom instead |
| `<PRESET>_API_KEY` | The preset's key (secret) |
| `MODEL_API_URL`, `MODEL_API_KEY` | The custom provider named OpenAI-compatible; recipes with no endpoint id use it |

```json title="settings.json · a custom provider"
{
  "MODEL_GW": "{\"name\": \"Gateway\", \"base\": \"https://gw.example/v1\", \"endpoints\": {\"decisions\": \"https://gw.example/alpha/decisions\"}}",
  "MODEL_GW_API_KEY": "YOUR_KEY"
}
```

A custom provider merges `settings.json` and the environment field by field,
the environment winning. An environment
value is a partial object: it changes only the fields it names. `endpoints`
merges by protocol, and `null` removes a field. An older setting does not
replace a field that `null` removes.

```sh
export MODEL_GW='{"base": "https://gw-eu.example/v1", "endpoints": {"messages": "/messages"}}'
```

| Rule | |
| --- | --- |
| No key | Leave it empty; Nullius sends the placeholder `local` |
| Reachable from | The calling machine; loopback on a host is that host's |

### Older settings

`MODEL_<ID>_NAME` and `MODEL_<ID>_API_URL` are still read, as `name` and
`base`. If the record also sets the field, the record wins. Saving a card moves the old lines into the
record. `nullius migrate --providers` shows the same rewrite of
`settings.json`; add `--apply` to write it. The environment is never changed.
Keys keep their names. `LLM_JUDGE_PROVIDER` still reads `local` and
`local:<ID>` as `custom` and `custom:<ID>`.

## Where credentials go

| | |
| --- | --- |
| A run | Its provider's key and base; on a custom provider, that provider's alone |
| A judge | Its provider's key, to that provider's endpoint only; a redirect is refused |
| A recipe, a log, a provider record | Nothing; logs are redacted |
| A standard run on Anthropic or Google | The relay alone |

<div class="grid cards" markdown>

- [Save](README.md#save)

    Precedence, reloads.

- [Decision](decision.md), [LLM judge](llm-judge.md)

    The judges.

- [Custom keys](agent-keys.md)

    Agent and benchmark credentials.

</div>
