"""A unit's network: what a benchmark's agents need of it, and what a run leaves of what it grants.

**Declared public web** fails closed for evaluated agents. Original setups and
controls are separate protocols. A reachable HTTPS probe proves connectivity,
not that an agent can search, browse or interpret media.

**A run's tier** (``run --network``) narrows what its benchmark grants a unit's
containers beyond the model route (``GRANTS``), and never grants more: a unit
its benchmark gives no way out has none under any tier. ``offline`` and
``model`` close each grant, ``offline`` also refusing a model endpoint that is
a public address; ``allowlist`` leaves a grant's proxy the listed destinations
alone (``allowed``), each still a public address, and a licence server only
with the ``licences`` preset. Only the container backend holds one: a run
whose network it does not hold (local processes, Boat, an Original setup) is
refused before any unit. The benchmark's driver, its servers on the machine,
the installs and the image pulls are this machine's, outside any tier. A
search an agent's provider runs inside a model call leaves by no network of
the unit's: under a tier every agent that has the option runs with its web
tools off (``AGENT_OPTIONS``).
"""
import ipaddress
import re
import socket
from typing import Dict, List, Optional
from urllib.parse import urlsplit

#: a run's tiers, each with its name on a page; ``SAYS``, what each leaves a unit, the builder's tooltip
TIERS = {"offline": "Offline", "model": "Model only", "allowlist": "Allowlist"}
SAYS = {"": "What the benchmark grants its units, unchanged.",
        "offline": "The relay alone, calling a model on this machine or a private network.",
        "model": "The relay alone.",
        "allowlist": "The relay, and the listed destinations where the benchmark grants a way out."}
#: what a benchmark grants a unit's containers beyond the model route, in the order a unit meets them, as a
#: trial's record names each (``standard.network.narrowed``) and as a page does
GRANTS = {"licence": "Licence server", "preparation": "Preparation", "web": "Public web", "internet": "Task internet",
          "check": "Check"}
#: what a run under a tier sets for every agent that has the option, another value refused, as a benchmark's
#: ``agent_options`` are: no proxy holds what a provider does of its own
AGENT_OPTIONS = {"web_tools": "off"}
#: an allowlist's presets, each with its name on a page and the hosts it stands for: ``registries``, the package
#: registries; ``licences``, the licence servers the benchmark's environments declare, which no host names
PRESETS = {
    "registries": {"label": "Package registries", "hosts": (
        "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com",
        "crates.io", "static.crates.io", "index.crates.io", "proxy.golang.org", "sum.golang.org",
        "repo.maven.apache.org", "repo1.maven.org", "rubygems.org", "index.rubygems.org",
        "deb.debian.org", "security.debian.org", "archive.ubuntu.com", "security.ubuntu.com",
        "ports.ubuntu.com", "dl-cdn.alpinelinux.org", "conda.anaconda.org", "repo.anaconda.com")},
    "licences": {"label": "Licence servers", "hosts": ()},
}
_HOST = re.compile(r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})")
_PORT = re.compile(r"[1-9][0-9]{0,4}")           # as a proxy compares it: no sign, no leading zero, no other digit
ENTRY = "HOST[:PORT], *.DOMAIN[:PORT] for a domain's subdomains, or a preset (" + ", ".join(PRESETS) + ")"
#: the destinations a proxy is told, in one argument: Linux takes none past 131072 bytes
ALLOW_BYTES = 100_000
SHOWN = 60                                        # of an entry that does not read: the start says which


def _address(entry: str) -> bool:
    for text in {entry, entry.rpartition(":")[0]}:
        try:
            ipaddress.ip_address(text.strip("[]"))
            return True
        except ValueError:
            pass
    return False


def unread(entry: str) -> str:
    """Why an allowlist's entry does not read (a preset, ``HOST[:PORT]`` or ``*.DOMAIN[:PORT]``, a name of 253
    characters at most, as a proxy takes one), as the command and the builder say it; "" when it does."""
    host, colon, port = entry.partition(":")
    if entry in PRESETS or _HOST.fullmatch(host) and len(host) <= 253 and (not colon or _PORT.fullmatch(port) and int(port) < 65536):
        return ""
    for mistaken, said in (("," in entry, "one entry each"), ("/" in entry, "a host, not a URL"),
                           (not host.isascii(), "a name in its xn-- form"), (_address(entry), "a name, not an address"),
                           (host.endswith("."), "a name with no dot after it")):
        if mistaken:
            return f"{said}: {ENTRY}"
    return ENTRY


def refused(allow) -> str:
    """Why an allowlist's entries are refused, as the command says it after ``--allow`` and the builder after
    ``Allowlist:``: the first that does not read, or a list longer than a proxy takes; "" when they read."""
    for entry in allow:
        why = unread(entry)
        if why:
            return f"{entry if len(entry) <= SHOWN else entry[:SHOWN] + '…'}: {why}"
    told = len(",".join(allowed({"allow": allow})))
    return f"{len(allow)} entries are more than a proxy takes: {told} bytes of destinations, {ALLOW_BYTES} at most" if told > ALLOW_BYTES else ""


def tier(name: Optional[str], allow=()) -> Optional[dict]:
    """A run's tier as its job records it: ``{"tier"}``, with ``allow`` (its entries, each once, the presets
    first: one order however they were given) for an allowlist. None when none is asked. ValueError says what is
    wrong with it, a record that is no tier included."""
    if not isinstance(allow, (list, tuple, set, frozenset, type(None))) or name is not None and not isinstance(name, str):
        raise ValueError(f"--network: a tier's name (one of {', '.join(TIERS)}) and a list of entries")
    allow = sorted({str(x).strip().lower() for x in allow or ()}, key=lambda x: (x not in PRESETS, x))
    if not name:
        if allow:
            raise ValueError("--allow lists what --network allowlist lets through")
        return None
    if name not in TIERS:
        raise ValueError(f"--network {name}: one of {', '.join(TIERS)}")
    if name != "allowlist":
        if allow:
            raise ValueError(f"--allow lists what --network allowlist lets through, not {name}")
        return {"tier": name}
    if not allow:
        raise ValueError("--network allowlist: name what it lets through with --allow " + ENTRY)
    if refused(allow):
        raise ValueError("--allow " + refused(allow))
    return {"tier": "allowlist", "allow": allow}


def named(policy: Optional[dict]) -> str:
    """A run's tier as a page and a command name it, an allowlist with its entries, a preset by its name; ""
    for none. Read leniently: a job's record is whatever was written."""
    if not policy or not policy.get("tier"):
        return ""
    entries = [PRESETS[x]["label"] if x in PRESETS else x for x in policy.get("allow") or ()]
    return TIERS.get(policy["tier"], policy["tier"]) + (": " + ", ".join(entries) if entries else "")


def allowed(policy: Optional[dict]) -> Optional[List[str]]:
    """The destinations a narrowed grant's proxy lets through, ``host:port`` each (``egress.py --allow``): a
    host with no port, its ports 80 and 443. [] for a tier that closes the grants; None for no tier, where
    the proxy lets through any public address."""
    if not policy:
        return None
    out = []
    for entry in policy.get("allow") or ():
        for host in PRESETS[entry]["hosts"] if entry in PRESETS else (entry,):
            out += [host] if ":" in host else [host + ":80", host + ":443"]
    return list(dict.fromkeys(out))


def keeps_licences(policy: Optional[dict]) -> bool:
    """Whether a unit still reaches the licence servers its environment declares."""
    return not policy or "licences" in (policy.get("allow") or ())


def narrowed(policy: Optional[dict], had: Dict[str, bool]) -> List[str]:
    """The grants of a unit (``had``, by ``GRANTS`` name) the run's tier narrowed, in their order."""
    if not policy:
        return []
    return [g for g in GRANTS if had.get(g) and not (g == "licence" and keeps_licences(policy))]


def outside(url: str, resolve=socket.getaddrinfo) -> Optional[str]:
    """Why a model endpoint is not on this machine or a private network (an offline run calls no other), or None."""
    host = ""
    try:
        host = urlsplit(url).hostname or ""
        found = [(a, _carried(ipaddress.ip_address(a))) for a in sorted({i[4][0].split("%", 1)[0] for i in resolve(host, None)})]
    except (OSError, UnicodeError):
        return f"{host or url.rpartition('@')[2]} does not resolve"      # never a user or password the URL may hold
    except ValueError:
        return f"{url.rpartition('@')[2]} is not an endpoint"
    for address, ip in found:
        if ip.is_global or ip.is_multicast:
            return f"{host} is a {'multicast' if ip.is_multicast else 'public'} address ({address})"
    return None


def _carried(ip):
    """The IPv4 address an IPv6 one stands for (mapped, 6to4, Teredo), which is where it leads; else itself."""
    if ip.version == 6:
        return ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else ip)
    return ip


def required(bench, other):
    if other.get("_kind") != "agent":
        return []
    # Environment selection may also be made per unit by the driver. Require
    # the declared connectivity before launching any evaluated agent.
    return sorted({e["network"]["probe"] for e in (bench.get("environments") or {}).values()
                   if e.get("network")})


def check(bench, other, opener=None):
    # The same check on every backend: once, before any task. In a container the
    # run's first unit also checks the route through its public proxy.
    from urllib.request import Request, urlopen      # here: a reader of results takes this module's names alone
    for url in required(bench, other):
        try:
            # Do not send provider credentials or benchmark access tokens.
            with (opener or urlopen)(Request(url, headers={"User-Agent": "Nullius-connectivity-check"}), timeout=10) as response:
                if not 200 <= response.status < 400:
                    raise OSError(f"HTTP {response.status}")
        except Exception as exc:
            return [f"{bench['label']} requires public HTTPS access; connectivity check failed "
                    f"for {url}: {type(exc).__name__}. No tasks were started."]
    return []


def machine_addresses() -> List[str]:
    """This machine's own addresses, a network each (a prefix routed to ``lo``
    is all its own): the kernel's local routes on Linux; elsewhere the
    addresses it goes out from."""
    held = []
    try:
        with open("/proc/net/fib_trie") as f:
            at = ""
            for words in map(str.split, f):
                if words[:1] == ["|--"]:
                    at = words[1]
                elif words[1:] == ["host", "LOCAL"]:
                    held.append(at + words[0])
    except OSError:
        for family, probe in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
            try:
                with socket.socket(family, socket.SOCK_DGRAM) as s:
                    s.connect((probe, 9))
                    held.append(s.getsockname()[0])
            except OSError:
                pass
    try:
        with open("/proc/net/if_inet6") as f:
            held += [str(ipaddress.IPv6Address(bytes.fromhex(line.split()[0]))) for line in f if line.strip()]
    except OSError:
        pass
    return list(dict.fromkeys(str(ipaddress.ip_network(a, strict=False)) for a in held))
