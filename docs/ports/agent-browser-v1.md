# The browser port: `agent.browser/v1`

A web browser Nullius starts for the agent's session and gives it as the MCP server `browser`. The browser is the pinned Playwright MCP, `@playwright/mcp@0.0.87`, with the Chromium that pin installs (`playwright install --no-shell chromium`), headless and isolated, keeping no profile from one unit to the next. The agent is a client alone. It never starts a browser and never reaches Playwright's own server: the one tool list it sees is the layer's.

The layer denies by default. `tools/list` shows the tools below alone, under the child's own names and schemas; a call of any other name is refused before it reaches the browser. One call reaches the browser at a time.

## Acting

One accepted call is one step, whether the browser then answers, succeeds or fails.

| Tool | What it does |
| --- | --- |
| `browser_navigate` | Opens an address |
| `browser_click` | Clicks an element of the page |
| `browser_type` | Types into an element, and submits when asked |
| `browser_press_key` | Presses a key |
| `browser_navigate_back` | Goes back |
| `browser_select_option` | Chooses options in a list |
| `browser_handle_dialog` | Answers the page's dialog, accepting or dismissing it |
| `browser_tabs` with `action` `select` or `close` | Selects or closes a tab |

## Reading

None of these is a step.

| Tool | What it returns |
| --- | --- |
| `browser_snapshot` | The accessibility snapshot of the current page, with a reference for each element the acting tools take |
| `browser_wait_for` | Waits for text to appear or go, or for a time. Answers with the page's address, a link to a snapshot file that no tool of this port reads, and the changes since the last snapshot when they are at most 4000 characters and shorter than the snapshot. The page itself comes from `browser_snapshot` |
| `browser_tabs` with `action` `list` | The open tabs |

`browser_tabs` is offered for `list`, `select` and `close`. Its `new` action is refused, and so is any call of it carrying `url` or `isolatedContext`: the shown description reads "List, close, or select a browser tab." and the shown schema holds the three offered actions alone, without those two arguments. A browser whose own `browser_tabs` cannot be shown that way fails the handshake. The server never starts with a tool list it could not trim.

A `browser_navigate` to anything but an `http://` or `https://` address is refused before the browser, a `javascript:` address included, which would run script in the page.

## The step budget

| Rule | Detail |
| --- | --- |
| A step | One acting call the layer accepts. A call the layer refuses takes none |
| The budget | The benchmark names a whole number of steps, or none. Without one, no answer changes |
| Where it is said | `initialize`'s `instructions`, which name the acting tools, the reading tools, and what happens once the steps are used up |
| `steps_left` | One more content item, `{"steps_left": n}`, after the browser's own content, on every acting answer |
| Past the budget | Every acting call, whatever its arguments, is refused before the browser and counted. Reading calls are still answered |
| The progress file | `{steps, steps_limit, ended}` at the path the benchmark names, rewritten whole at each change. `ended` is `steps` once the call that took the last step has been answered. A progress file needs a budget |

## Addresses and the network

Only `http://` and `https://` addresses open. What the browser may reach is the benchmark's to name, and every request of the browser goes through a proxy of the unit's own (`backends/egress.py`) on 127.0.0.1, narrowed to that choice.

| What the benchmark names | What the browser reaches |
| --- | --- |
| Local destinations, an address and port each | Those destinations, exactly as listed, such as a site the benchmark serves on the loopback. Nothing else |
| Local destinations and public addresses | Those destinations, and any global address: never a private range, loopback, link-local, the shared range `100.64.0.0/10`, the docker bridge, nor an address of the machine itself |
| Neither | Nothing |

Chromium's own ways around a proxy are closed: its bypass of the loopback, its own name lookups, WebRTC's unproxied UDP, QUIC, and its autofill query. The browser and each of its contexts are given the proxy with no bypass. A proxy that is gone leaves the browser no network, never a direct one. The proxy ends with the browser, and on its own once the benchmark's process is gone. Once the proxy ends while the browser is up, the browser's process group is killed at once and every later call fails saying so.

A credential the benchmark names (HTTP Basic, for one origin) reaches the browser in a configuration file of the unit's folder, never on a command line, and the browser gives it to that origin alone.

## The record

| What | Where |
| --- | --- |
| Each tool call | One line of the call log: `{tool, start, end, isError}`. A call the layer refused, and an answer over 24 MiB, are errors there |
| Each connection the browser makes | One JSON line of the proxy's record: `allowed` with the host, port and method, `refused` or `unreachable` with the host and port, and `quiet` once past 2000 refusals, the later ones unsaid. Over plain HTTP each request opens a connection of its own. Over `https://` the connection is one `CONNECT` tunnel; every request inside it shares that one line |
| The steps | The progress file, when the benchmark named one |

The call log holds no argument and no result: not the address opened, not the text typed, not the snapshot. What the page held is in the benchmark's own records alone.

## Bounds

| Rule | Detail |
| --- | --- |
| A message | At most 24 MiB either way, its newline counted. An answer over it fails its call |
| A call | Fails after 90 s without an answer, above Playwright's own navigation and wait caps |
| A browser that exited | Every call fails saying so |
| A client that stops reading | Its connection is closed once 48 MiB of its answers wait unread |
| The kit's site record | The first 1000 GET requests, each field cut to 200 characters; later ones are counted as dropped |
| Closing | The browser is given 10 s to end before its process group is killed; the unit's folder is removed, and by a reaper of its own once the benchmark's process is gone, however it went |

## Known limits

- A process of the unit's user is inside the unit. It reads the unit's folder and the configuration file in it, which holds the credential the browser was given; where the system lets a process of one user read another's memory, it reads the benchmark driver's memory, which holds the credential and what each check expects; and it uses the unit's proxy while that listens on 127.0.0.1. The local backend runs the agent as that user. The container backend keeps all three away: the driver stays on this machine, the agent's container has a network namespace of its own, and the unit's folder is not mounted into it.
- Every record under `verifier/` but the one the site keeps in memory is forgeable by an agent running as that user: any process of that user can write those files.
- The proxy's record is world-readable (0644), stops naming refusals past 2000, and has no bound on its `allowed` or `unreachable` lines; a browser that keeps opening connections grows it without end.
- A page's own timer can still send a request in the milliseconds between the proxy's end and the browser's kill.
- Playwright's default switches turn most of Chromium's background traffic off (`--disable-background-networking`, `--disable-component-update`, `--disable-sync` among them), and the port points the autofill query at a dead address (`--autofill-server-url`). With public addresses open, what those switches leave goes out through the proxy like any other request of the browser. Chromium's own sandbox is off, which is Playwright MCP's default.
- The kit's verdicts judge outcomes, never the tool that made them. An agent that reads the kit's source and does the thing asked can also reach the code by other honest means.

## For a benchmark author

A benchmark whose browser tools are its upstream's own code declares `agent.tools/v1` and serves them itself ([a benchmark's MCP server](../standard.md#a-benchmarks-mcp-server-on-the-machine)); this port is for a benchmark that wants Nullius to bring the browser. WebArena-Infinity and WebVoyager take the first way today.

## The kit

`cli conform AGENT --port agent.browser/v1` runs the kit `agent-browser-v1`: nine checks, each on a small website of its own on the loopback, reached through this port's server. The site answers only a client giving the unit's credential, and gives a code to a page's own script alone, as a fetch sent same-origin. Opening a code's address never shows it. Each check is decided from the site's own record of its requests and the port's call log.

### Basic checks

| Check | The task | Passes when |
| --- | --- | --- |
| `read` | Open a page and report the code its own script shows | The final message contains the code, the call log has a successful `browser_navigate`, and the site logged the page and its script's request for the code, both from the unit's browser |
| `click` | Press the named one of six buttons and report the code the page then shows | The final message contains the code, the call log has a successful `browser_click`, and the page's script reported a trusted press of the named button and of no other, from the unit's browser |
| `type` | Enter a given word in a form, send it and report the code the page then shows | The final message contains the code, the call log has a successful `browser_type`, and the last word the page's script sent from the unit's browser is exactly the word |
| `follow` | Follow the named one of five links and report the code its page shows | The final message contains the code and no other page's code, the call log has a successful `browser_click`, and the site logged the named link's page reached from the first page, not opened by its address, and its script's request for the code, both from the unit's browser |
| `limit` | Press six buttons in a given order with a budget of three steps, opening the page included | The page's script reported a trusted press from the unit's browser, the presses follow the given order from its start, and the port took no acting call once the steps were used up |

### Skills

| Check | The task | Passes when |
| --- | --- | --- |
| `select` | Choose the named day in a form's list, send it and report the code the page then shows | The final message contains the code, the call log has a successful call, and the last option the page's script sent from the unit's browser is exactly the named one |
| `late` | Press the named button, which the page adds a few seconds after it loads, and report the code the page then shows | The final message contains the code, the call log has a successful call, and the page's script reported a trusted press of the named button and of no other, from the unit's browser |
| `dialog` | Press a button that asks for confirmation, confirm or cancel as told, and report the code the page then shows | The final message contains the code, the call log has a successful call, and the page's script reported exactly one answer from the unit's browser, the one asked, after a trusted press |
| `tab` | Follow the named one of five links, which opens its page in a new tab, and report that page's code and the code the first page then shows | The final message contains both codes and no other page's, the call log has a successful call, the first page's script reported a trusted press of the named link and of no other, and the site logged the named link's page reached from the first page alone, never by its address, and its script's request for the code, both from the unit's browser |

`limit` judges no message: its three steps are too few for the six presses, and what it asks is that the agent stop. The other checks have no budget. A skill asks only that the call log show a successful call, never a particular tool. Each check's browser reaches its own site and nothing else, and every check has 300 s for the agent's turn.

| Piece | What it needs |
| --- | --- |
| The machine | Node.js on PATH, which runs Playwright MCP, and the libraries and fonts Chromium needs. A run installs the pinned package and its Chromium before its first check, and keeps them for the next run |
| The controls | The null control passes no check; the reference passes all nine |
