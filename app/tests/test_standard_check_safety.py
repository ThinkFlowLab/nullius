"""An own image's check runs with nothing of the agent's left running and
with a way out to public addresses only.

Docker checks require Docker and are skipped otherwise."""
from __future__ import annotations

import ipaddress
import json
import os
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from nullius.standard.backends import container, egress
from nullius.standard.contract import definitions
from nullius.standard.runner import run
from tests import docker_tier

TB = os.path.join(definitions.CATALOGUE, "benchmarks", "terminal-bench")


class Step(unittest.TestCase):
    BASE = {"copy": {"t": "/tests"}, "run": ["sh", "/tests/x.sh"], "collect": "/logs", "network": True}

    def test_a_check_may_keep_what_the_agent_left_running(self):
        self.assertEqual(container.step_problems(dict(self.BASE, keep_processes=True), collect=True), [])
        self.assertEqual(container.step_problems(dict(self.BASE, keep_processes=False), collect=True), [])
        self.assertTrue(any("keep_processes: true or false" in p
                            for p in container.step_problems(dict(self.BASE, keep_processes="yes"), collect=True)))
        solve = {"copy": {"s": "/solution"}, "run": ["sh", "/solution/solve.sh"], "keep_processes": True}
        self.assertTrue(any("keep_processes: not a field" in p for p in container.step_problems(solve, collect=False)))

    def test_fresh_check_needs_a_bounded_capture_step_and_no_nested_regrade(self):
        capture = {"run": ["capture"], "collect": "/patch", "seconds": 30}
        self.assertEqual(container.step_problems(dict(self.BASE, capture=capture, in_place=self.BASE), collect=True), [])
        for extra in ({"capture": {"run": ["capture"]}}, {"in_place": self.BASE},
                      {"capture": {**capture, "capture": capture}}, {"capture": capture, "keep_processes": True}):
            self.assertTrue(container.step_problems(dict(self.BASE, **extra), collect=True))


def _fake_proc(root: str, procs: dict):
    """A /proc of our own: pid -> (comm, state, ppid)."""
    for pid, (comm, state, ppid) in procs.items():
        d = os.path.join(root, str(pid))
        os.makedirs(d)
        with open(os.path.join(d, "stat"), "w") as f:
            f.write(f"{pid} ({comm}) {state} {ppid} {pid} 1 0 -1 4194560\n")
        with open(os.path.join(d, "comm"), "w") as f:
            f.write(comm + "\n")


class Scripts(unittest.TestCase):
    """The scripts, over a made-up /proc: ``kill`` and ``sleep`` are shell
    functions here (a function comes before a regular builtin), so nothing of
    this machine is signalled."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proc = os.path.join(self.tmp, "proc")
        self.log = os.path.join(self.tmp, "kills")
        os.makedirs(self.proc)

    def sh(self, script: str, *args: str, dies: bool = True):
        prelude = (f'kill() {{ echo "$1 $2" >> {self.log}; '
                   + (f'[ "$1" = -KILL ] && rm -rf "{self.proc}/$2"; ' if dies else "")
                   + 'return 0; }\nsleep() { :; }\n')
        body = prelude + script.replace("/proc", self.proc)
        return subprocess.run(["sh", "-c", body, "sh", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=60)

    def kills(self):
        try:
            with open(self.log) as f:
                return f.read().split("\n")
        except OSError:
            return []

    def test_everything_but_init_and_the_keep_alive_is_stopped_then_killed(self):
        _fake_proc(self.proc, {1: ("docker-init", "S", 0), 7: ("sh", "S", 1), 8: ("sleep", "S", 7),
                               20: ("my ) agent", "S", 1), 21: ("gone", "Z", 1), 30: ("server", "S", 20)})
        r = self.sh(container.SETTLE, "7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(l for l in r.stdout.splitlines()), ["stopped 20 my ) agent", "stopped 30 server"])
        k = self.kills()
        self.assertLess(k.index("-STOP 20"), k.index("-KILL 20"))          # stopped first: a stopped process cannot fork
        self.assertLess(k.index("-STOP 30"), k.index("-KILL 20"))
        for spared in ("1", "7", "8", "21"):
            self.assertFalse([l for l in k if l.endswith(" " + spared)], spared)
        self.assertEqual(sorted(os.listdir(self.proc)), ["1", "21", "7", "8"])

    def test_what_will_not_die_is_said_and_fails(self):
        _fake_proc(self.proc, {1: ("docker-init", "S", 0), 7: ("sh", "S", 1), 40: ("stubborn", "D", 1)})
        r = self.sh(container.SETTLE, "7", dies=False)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout.splitlines()[-1], "still running: 40")

    def test_the_keep_alive_is_the_one_child_of_init(self):
        _fake_proc(self.proc, {1: ("docker-init", "S", 0), 7: ("sh", "S", 1), 8: ("sleep", "S", 7)})
        r = self.sh(container.KEEPER)
        self.assertEqual(r.stdout.split(), ["7"])


class FakeBox:
    def __init__(self, fail_settle: bool = False, fail_offline: bool = False, exit: int = 0):
        self.did, self.fail_settle, self.egress = [], fail_settle, None
        self.fail_offline, self.exit, self.users = fail_offline, exit, []

    def settle(self):
        self.did.append("settle")
        if self.fail_settle:
            raise container.Unavailable("what the agent left running could not be stopped: still running: 40")
        return ["20 server"]

    def copy_in(self, src, dest):
        self.did.append("copy " + dest)

    def online(self):
        self.did.append("online")
        return {"HTTPS_PROXY": "http://egress:3128"}

    def offline(self):
        self.did.append("offline")
        if self.fail_offline:
            raise container.Unavailable("the way out (x-egress) could not be removed")

    def write_in(self, dest, text):
        self.did.append("write " + dest)

    def run(self, cmd, seconds, *, user=None, env=None):
        self.did.append(("run", cmd[0], dict(env or {})))
        self.users.append(user)
        return {"exit": self.exit, "output": "ok", "timed_out": False}

    def egress_said(self):
        return '{"event": "refused", "host": "169.254.169.254", "port": 80}\n'

    def copy_out(self, src, dest):
        return True


class Order(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "tests"))
        self.r = run.Run.__new__(run.Run)
        self.r.up, self.r.bench, self.r.turn_seconds = self.tmp, {"_here": self.tmp}, 60
        self.step = {"copy": {"tests": "/tests"}, "run": ["bash", "/tests/test.sh"], "collect": "/logs", "network": True}

    def test_stopped_then_copied_then_online_and_the_proxy_named_to_the_check_alone(self):
        box = FakeBox()
        trial = os.path.join(self.tmp, "trial")
        v = self.r.verify(self.step, box, trial)
        self.assertEqual(box.did[:3], ["settle", "copy /tests", "online"])
        self.assertEqual(box.did[-1], ("run", "bash", {"HTTPS_PROXY": "http://egress:3128"}))
        self.assertEqual(v["exit"], 0)
        with open(os.path.join(trial, "verifier", "stopped.txt")) as f:
            self.assertEqual(f.read(), "20 server\n")
        with open(os.path.join(trial, "verifier", "egress.log")) as f:
            self.assertIn("refused", f.read())

    def test_a_check_that_keeps_processes_is_not_settled(self):
        box = FakeBox()
        self.r.verify(dict(self.step, keep_processes=True), box, os.path.join(self.tmp, "trial"))
        self.assertNotIn("settle", box.did)

    def test_a_timed_out_check_keeps_evidence_but_cannot_be_scored(self):
        box = FakeBox()
        trial = os.path.join(self.tmp, "trial")
        with mock.patch.object(box, "run", return_value={
            "exit": None, "output": "Downloading torch\n", "timed_out": True,
        }), mock.patch.object(box, "copy_out", return_value=True) as collect:
            with self.assertRaises(run._Ended) as e:
                self.r.verify(dict(self.step, collect="/logs/verifier"), box, trial)
        self.assertEqual(e.exception.kind, "VerifierError")
        self.assertFalse(e.exception.retryable)
        self.assertIn("Downloading torch", e.exception.said)
        collect.assert_called_once_with("/logs/verifier", os.path.join(trial, "verifier"))
        with open(os.path.join(trial, "verifier", "test-stdout.txt")) as f:
            self.assertEqual(f.read(), "Downloading torch\n")
        with open(os.path.join(trial, "verifier", "egress.log")) as f:
            self.assertIn("refused", f.read())

    def test_a_check_without_the_network_has_no_proxy(self):
        box = FakeBox()
        self.r.verify(dict(self.step, network=False), box, os.path.join(self.tmp, "trial"))
        self.assertNotIn("online", box.did)
        self.assertEqual(box.did[-1], ("run", "bash", {}))

    def test_what_cannot_be_stopped_is_no_check(self):
        box = FakeBox(fail_settle=True)
        with self.assertRaises(run._Ended) as e:
            self.r.verify(self.step, box, os.path.join(self.tmp, "trial"))
        self.assertEqual(e.exception.kind, "VerifierError")
        self.assertIn("still running", e.exception.said)
        self.assertEqual(box.did, ["settle"])                  # nothing copied in, nothing online

    def test_a_reference_solution_is_not_settled(self):
        box = FakeBox()
        self.r.in_box(box, {"copy": {"tests": "/solution"}, "run": ["sh", "/solution/solve.sh"]}, collect=False, what="oracle")
        self.assertNotIn("settle", box.did)

    def test_capture_is_transferred_and_only_the_fresh_result_is_primary(self):
        box, fresh = FakeBox(exit=1), FakeBox(exit=0)
        capture = {"run": ["capture"], "collect": "/captured"}
        box.run = mock.Mock(side_effect=lambda cmd, *a, **kw: {"exit": 0 if cmd[0] == "capture" else 1,
                                                             "output": "original", "timed_out": False})
        with mock.patch.object(box, "fresh", return_value=fresh, create=True), \
                mock.patch.object(fresh, "stop", create=True) as stop:
            got = self.r.verify({**self.step, "capture": capture, "in_place": self.step}, box, self.tmp)
        self.assertEqual(got["exit"], 0)
        self.assertEqual(got["in_place"]["exit"], 1)
        self.assertEqual(got["capture"]["exit"], 0)
        self.assertEqual(fresh.did[0], "copy /captured")
        self.assertEqual(got["in_place"]["dir"], os.path.join(self.tmp, "verifier", "in-place"))
        self.assertEqual(got["dir"], os.path.join(self.tmp, "verifier"))
        stop.assert_called_once()

    def test_failed_or_missing_capture_never_starts_a_fresh_check(self):
        for exit, collected in ((1, True), (0, False)):
            box = FakeBox(exit=exit)
            with mock.patch.object(box, "copy_out", return_value=collected), \
                    mock.patch.object(box, "fresh", create=True) as fresh:
                with self.assertRaisesRegex(run._Ended, "capture failed"):
                    self.r.verify({**self.step, "capture": {"run": ["capture"], "collect": "/patch"}}, box, self.tmp)
            fresh.assert_not_called()

    def test_fresh_check_failure_always_removes_its_container(self):
        box, fresh = FakeBox(), FakeBox(fail_settle=True)
        with mock.patch.object(box, "fresh", return_value=fresh, create=True), \
                mock.patch.object(fresh, "stop", create=True) as stop:
            with self.assertRaises(run._Ended):
                self.r.verify({**self.step, "capture": {"run": ["capture"], "collect": "/patch"}}, box, self.tmp)
        stop.assert_called_once()


class Prepare(unittest.TestCase):
    """A unit's preparation: run as root before anyone works in the box, its
    way out the check's proxy, closed and what it left stopped before the
    agent starts; any failure is the environment's."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.r = run.Run.__new__(run.Run)
        self.r.up, self.r.bench, self.r.turn_seconds = self.tmp, {"_here": self.tmp}, 60
        self.step = {"write": {"/opt/p.sh": "true"}, "run": ["sh", "/opt/p.sh"], "network": True}
        self.trial = os.path.join(self.tmp, "trial")

    def test_online_then_run_as_root_then_closed_then_settled(self):
        box = FakeBox()
        self.r.prepare(self.step, box, self.trial)
        self.assertEqual(box.did, ["write /opt/p.sh", "online", ("run", "sh", {"HTTPS_PROXY": "http://egress:3128"}),
                                   "offline", "settle"])
        self.assertEqual(box.users, ["0"])
        with open(os.path.join(self.trial, "setup", "prepare.txt")) as f:
            self.assertEqual(f.read(), "ok")
        with open(os.path.join(self.trial, "setup", "egress.log")) as f:
            self.assertIn("refused", f.read())

    def test_without_the_network_it_has_no_proxy(self):
        box = FakeBox()
        self.r.prepare(dict(self.step, network=False), box, self.trial)
        self.assertNotIn("online", box.did)
        self.assertEqual(box.did[1], ("run", "sh", {}))

    def test_a_failed_preparation_is_a_setup_error(self):
        box = FakeBox(exit=2)
        with self.assertRaises(run._Ended) as e:
            self.r.prepare(self.step, box, self.trial)
        self.assertEqual(e.exception.kind, "EnvironmentSetupError")
        self.assertIn("exit 2", e.exception.said)
        self.assertIn("offline", box.did)                  # the way out is closed all the same

    def test_a_way_out_that_cannot_be_closed_is_a_setup_error(self):
        box = FakeBox(fail_offline=True)
        with self.assertRaises(run._Ended) as e:
            self.r.prepare(self.step, box, self.trial)
        self.assertEqual(e.exception.kind, "EnvironmentSetupError")
        self.assertIn("could not be removed", e.exception.said)
        self.assertNotIn("settle", box.did)


class AgentInternet(unittest.TestCase):
    setUp = Prepare.setUp

    def test_task_policy_closes_before_check_on_success_failure_and_cancellation(self):
        rl = container.Unit.__new__(container.Unit)
        rl.doors, rl.reach = [("benchmark-tools", 9000, "/socket")], {"licence:80": "licence-server-1:80"}
        for error in (None, RuntimeError("agent failed"), KeyboardInterrupt()):
            box = FakeBox()
            online = box.online
            def proxy():
                return dict(online(), NO_PROXY="localhost,127.0.0.1,::1")
            box.online = proxy
            try:
                with self.r.agent_internet({"internet": True, "verify": {"keep_processes": True}}, box, rl, self.trial):
                    self.assertEqual(box.agent_proxy["NO_PROXY"], "localhost,127.0.0.1,::1,0.0.0.0,relay,benchmark-tools,licence-server-1")
                    self.r.in_box(box, {"run": ["solve"]}, collect=False, what="oracle")
                    self.assertEqual(box.did[-1][2], box.agent_proxy)
                    if error:
                        raise error
            except (RuntimeError, KeyboardInterrupt) as caught:
                self.assertIs(caught, error)
            self.assertEqual(box.did[-1], "offline")
            self.assertEqual(box.agent_proxy, {})
            self.r.verify({"run": ["check"], "keep_processes": True}, box, self.trial)
            self.assertNotIn("settle", box.did)
            self.assertEqual(box.did[-1], ("run", "check", {}))
            with open(os.path.join(self.trial, "agent", "egress.log")) as f:
                self.assertIn("refused", f.read())

    def test_unrequested_internet_does_nothing_and_failed_teardown_prevents_verification(self):
        for policy in ({}, {"internet": False}):
            box = FakeBox()
            with self.r.agent_internet(policy, box, None, self.trial):
                pass
            self.assertEqual(box.did, [])
        box = FakeBox(fail_offline=True)
        box.online = lambda: {"NO_PROXY": "localhost"}
        with self.assertRaises(run._Ended) as caught:
            with self.r.agent_internet({"internet": True}, box, None, self.trial):
                pass
            self.fail("verification must not start")
        self.assertEqual(caught.exception.kind, "VerifierError")
        self.assertEqual(box.agent_proxy, {})

    def test_an_existing_proxy_is_not_started_twice(self):
        box = container.Box("test", "u0001", "img", workdir="/")
        with mock.patch.object(container, "base_image", return_value="base"), \
                mock.patch.object(container, "make_bridge") as bridge, \
                mock.patch.object(container, "_docker") as docker, mock.patch.object(container, "wait_listening") as ready, \
                mock.patch.object(box, "run", return_value={"exit": 0, "output": "/etc/sudoers.d/nullius-egress-0123456789\n"}) as policy:
            first = box.online()
            started = list(docker.call_args_list)
            self.assertEqual(box.online(), first)
            self.assertEqual(docker.call_args_list, started)
        ready.assert_called_once()
        bridge.assert_called_once()
        policy.assert_called_once_with(["sh", "-c", container.PROXY_SUDOERS], 60, user="0")

    def test_a_steps_proxy_on_the_units_network_is_not_the_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            unit = container.Unit("test", "u0001", tmp, image="base", app="/app", base="https://provider", key="",
                                  network_probe="https://example.org/", probe_now=False)
            box = container.Box("test", "u0001", "img", workdir="/", network=unit.names["network"])
            with mock.patch.object(container, "base_image", return_value="base"), mock.patch.object(container, "make_bridge"), \
                    mock.patch.object(container, "_docker", return_value=subprocess.CompletedProcess([], 0, "", "")) as docker, \
                    mock.patch.object(unit, "_wait"), mock.patch.object(container, "wait_listening"), \
                    mock.patch.object(box, "run", return_value={"exit": 0, "output": "/etc/sudoers.d/nullius-egress-0123456789\n"}):
                unit._online()
                env = box.online()
                box.offline()
        calls = [c.args[0] for c in docker.call_args_list]
        names = [a[a.index("--name") + 1] for a in calls if a[0] == "run"]
        aliases = [a[a.index("--alias") + 1] for a in calls if a[:2] == ["network", "connect"]]
        self.assertEqual(len(set(names)), 2, names)                 # two proxies, two names
        self.assertEqual(len(set(aliases)), 2, aliases)             # and two addresses on the one network
        self.assertNotIn(["rm", "-f", names[0]], calls)             # the step's clean-up leaves the agent's proxy
        self.assertNotEqual(env["HTTPS_PROXY"], unit.network_env["HTTPS_PROXY"])

    def test_a_failed_proxy_policy_install_is_not_accepted(self):
        box = container.Box("test", "u0001", "img", workdir="/")
        with mock.patch.object(container, "base_image", return_value="base"), \
                mock.patch.object(container, "make_bridge"), mock.patch.object(container, "_docker"), \
                mock.patch.object(container, "wait_listening"), \
                mock.patch.object(box, "run", return_value={"exit": 1, "output": "read-only filesystem"}):
            with self.assertRaisesRegex(container.Unavailable, "preserved through sudo"):
                box.online()
        self.assertIsNone(box.proxy_sudoers)

    def test_the_sudo_policy_is_removed_when_the_proxy_closes_and_cleanup_errors_are_reported(self):
        for code in (0, 1):
            with self.subTest(exit=code):
                box = container.Box("test", "u0001", "img", workdir="/")
                box.egress = box.name + "-egress"
                path = box.proxy_sudoers = "/etc/sudoers.d/nullius-egress-0123456789"
                with mock.patch.object(container, "_docker", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                        mock.patch.object(box, "run", return_value={"exit": code, "output": ""}) as remove:
                    if code:
                        with self.assertRaisesRegex(container.Unavailable, "sudo could not be removed"):
                            box.offline()
                        self.assertEqual(box.proxy_sudoers, path)
                    else:
                        box.offline()
                        self.assertIsNone(box.proxy_sudoers)
                        self.assertIsNone(box.egress)
                remove.assert_called_once_with(["rm", "-f", path], 30, user="0")


class Rule(unittest.TestCase):
    def test_only_global_addresses_are_reached(self):
        for no in ("169.254.169.254", "100.100.100.200", "10.1.2.3", "172.17.0.1", "192.168.1.1", "127.0.0.1",
                   "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fd00::1", "::ffff:169.254.169.254", "not an ip"):
            self.assertFalse(egress.public(no), no)
        for yes in ("1.1.1.1", "151.101.0.223", "2606:4700:4700::1111"):
            self.assertTrue(egress.public(yes), yes)

    def test_this_machine_holds_the_address_it_goes_out_from(self):
        held = [ipaddress.ip_network(a) for a in container.machine_addresses()]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))
            except OSError:
                self.skipTest("no route out")
            out = ipaddress.ip_address(s.getsockname()[0])
        self.assertTrue(any(out in n for n in held), (out, held))
        if os.path.exists("/proc/net/if_inet6"):
            self.assertIn(ipaddress.ip_network("::1/128"), held)

    def test_a_run_s_list_names_a_host_and_port_or_a_domain_s_subdomains(self):
        allow = ["pypi.org:443", "*.example.org:8443"]
        for host, port, yes in (("pypi.org", 443, True), ("PyPI.org.", 443, True), ("pypi.org", 80, False),
                                ("evil-pypi.org", 443, False), ("pypi.org.evil.example", 443, False),
                                ("a.example.org", 8443, True), ("a.b.example.org", 8443, True), ("example.org", 8443, False),
                                ("badexample.org", 8443, False), ("a.example.org", 443, False)):
            self.assertEqual(egress.listed(host, port, allow), yes, (host, port))
        self.assertFalse(egress.listed("pypi.org", 443, []))

    def test_a_request_names_its_destination(self):
        self.assertEqual(egress.target(b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443")[:3], ("CONNECT", "pypi.org", 443))
        m, host, port, head, tls = egress.target(b"GET http://archive.example/ubuntu/x?y=1 HTTP/1.1\r\nHost: another.example\r\n"
                                            b"Proxy-Connection: keep-alive\r\nUser-Agent: apt\r\n host : folded.example")
        self.assertFalse(tls)
        self.assertEqual((m, host, port), ("GET", "archive.example", 80))
        # the origin is named by the request's target, never by the client's Host: its address may serve other sites
        self.assertEqual(head, b"GET /ubuntu/x?y=1 HTTP/1.1\r\nHost: archive.example\r\nUser-Agent: apt\r\nConnection: close\r\n\r\n")
        self.assertIn(b"\r\nHost: archive.example:8080\r\n", egress.target(b"GET http://Archive.example:8080/ HTTP/1.1\r\nHost: x")[3])
        with self.assertRaises(ValueError):          # a line break of its own could carry a second Host
            egress.target(b"GET http://archive.example/ HTTP/1.1\r\nX-A: b\nHost: another.example")
        self.assertTrue(head.startswith(b"GET /ubuntu/x?y=1 HTTP/1.1\r\n"))
        self.assertIn(b"Connection: close\r\n", head)
        self.assertNotIn(b"Proxy-Connection", head)
        self.assertTrue(head.endswith(b"\r\n\r\n"))
        with self.assertRaises(ValueError):
            egress.target(b"GET /relative HTTP/1.1\r\nHost: x")

    def test_a_proxy_goes_quiet_about_refusals_past_its_limit_and_still_says_what_it_let_through(self):
        lines = []
        with mock.patch.object(egress, "REFUSALS", 2), mock.patch.object(egress, "_refused", 0), \
                mock.patch("builtins.print", lambda text, **kw: lines.append(json.loads(text))):
            for event in ("refused", "refused", "refused", "allowed", "refused"):
                egress._say(event, host="example.com", port=443)
        self.assertEqual([said["event"] for said in lines], ["refused", "refused", "quiet", "allowed"])

    def test_absolute_https_names_tls_and_default_or_explicit_port(self):
        for uri, port in (("https://example.org/a?q=1", 443), ("https://example.org:8443/a?q=1", 8443)):
            method, host, got_port, head, tls = egress.target(f"GET {uri} HTTP/1.1\r\nHost: example.org".encode())
            self.assertEqual((method, host, got_port, tls), ("GET", "example.org", port, True))
            self.assertTrue(head.startswith(b"GET /a?q=1 HTTP/1.1\r\n"))

    def test_jvm_proxy_preserves_image_options_and_runs_the_requested_command(self):
        env = {**os.environ, **container.proxy_env(), "JAVA_TOOL_OPTIONS": "-Xmx1g"}
        r = subprocess.run(["sh", "-c", container.JVM_PROXY, "proxy", "sh", "-c", 'printf %s "$JAVA_TOOL_OPTIONS"'],
                           env=env, capture_output=True, text=True, check=True)
        self.assertTrue(r.stdout.startswith("-Xmx1g "))
        for prop in ("http.proxyHost=egress", "https.proxyPort=3128", "aether.connector.http.useSystemProperties=true"):
            self.assertIn("-D" + prop, r.stdout)

    def test_box_uses_jvm_proxy_only_for_online_commands(self):
        box = container.Box("job", "unit", "img", workdir="/")
        with mock.patch.object(container.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"")) as call:
            box.run(["mvn", "test"], 10, env=container.proxy_env())
            self.assertEqual(call.call_args.args[0][-6:], ["sh", "-c", container.JVM_PROXY, "proxy", "mvn", "test"])
            box.run(["mvn", "test"], 10)
            self.assertNotIn(container.JVM_PROXY, call.call_args.args[0])


class Refusals(unittest.TestCase):
    """The proxy itself, served on this machine: a private destination, by
    address or by a name resolving to one, is refused before any connection."""

    def setUp(self):
        said = mock.patch.object(egress, "_say", lambda event, **kw: self.said.append((event, kw)))
        self.said = []
        said.start()
        self.addCleanup(said.stop)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.addCleanup(self.srv.close)

        def loop():
            while True:
                try:
                    c, _ = self.srv.accept()
                except OSError:
                    return
                threading.Thread(target=egress._serve, args=(c,), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()

    def ask(self, raw: bytes) -> bytes:
        with socket.create_connection(self.srv.getsockname(), timeout=10) as s:
            s.sendall(raw)
            out = b""
            while True:
                d = s.recv(4096)
                if not d:
                    return out
                out += d

    def test_metadata_private_this_machine_and_what_is_not_a_proxy_request_are_refused(self):
        for raw in (b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\n",
                    b"CONNECT 100.100.100.200:443 HTTP/1.1\r\n\r\n",
                    b"GET https://10.0.0.1/ HTTP/1.1\r\n\r\n",
                    b"CONNECT localhost:%d HTTP/1.1\r\n\r\n" % self.srv.getsockname()[1]):
            self.assertTrue(self.ask(raw).startswith(b"HTTP/1.1 403"), raw)
        self.assertEqual([e for e, _ in self.said], ["refused"] * 4)
        self.assertTrue(self.ask(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n").startswith(b"HTTP/1.1 400"))

    def test_this_machines_public_addresses_are_refused_by_the_proxy_the_run_starts(self):
        """Global, yet a container on the bridge reaching one reaches this machine."""
        held = ["127.0.0.0/8", "1.2.3.4/32", "5.6.7.0/24", "fe80::1/128", "2a01:4f8::1/128"]
        with mock.patch.object(container, "machine_addresses", return_value=held):
            argv = container.egress_argv("img", name="e", job="j")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        words = argv[argv.index(container.EGRESS_IN) + 1:]
        words[words.index("--listen") + 1] = f"127.0.0.1:{port}"
        proxy = subprocess.Popen([sys.executable, container.EGRESS, *words], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proxy.stdout.close)
        self.addCleanup(proxy.wait, 10)
        self.addCleanup(proxy.kill)
        self.assertIn("listening", proxy.stdout.readline())
        for to in ("1.2.3.4:22", "[::ffff:1.2.3.4]:22", "5.6.7.9:5432", "[2a01:4f8::1]:8765"):
            with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
                c.sendall(f"CONNECT {to} HTTP/1.1\r\n\r\n".encode())
                self.assertTrue(c.recv(4096).startswith(b"HTTP/1.1 403"), to)

    def test_the_proxy_the_run_starts_is_given_no_local_destination(self):
        """``--local`` opens addresses off the public web: no proxy of the container backend's takes it."""
        for tier in (None, [], ["example.org:443"]):
            for held in ([], ["127.0.0.0/8", "1.2.3.4/32"]):
                with self.subTest(tier=tier, held=held), mock.patch.object(container, "_ALLOW", tier), \
                        mock.patch.object(container, "machine_addresses", return_value=held):
                    argv = container.egress_argv("img", name="e", job="j")
                words = argv[argv.index(container.EGRESS_IN) + 1:]
                self.assertEqual({w for w in words if w.startswith("-")} - {"--listen", "--refuse", "--allow"}, set(),
                                 words)

    def test_a_destination_the_run_does_not_list_is_refused_before_any_lookup(self):
        with mock.patch.object(egress, "ALLOW", ["pypi.org:443", "*.example.org:8443"]), \
                mock.patch.object(egress, "resolve", return_value=(None, ["10.0.0.1"])) as resolve:
            for raw in (b"CONNECT example.com:443 HTTP/1.1\r\n\r\n", b"CONNECT pypi.org:8443 HTTP/1.1\r\n\r\n",
                        b"GET http://example.org:8443/ HTTP/1.1\r\nHost: example.org\r\n\r\n"):
                self.assertIn(b"is not allowed in this run", self.ask(raw), raw)
            # a name the lookup would read short of what the list read (a NUL), or one too long to be a name: no proxy request
            for raw in (b"CONNECT 127.0.0.1\x00.example.org:8443 HTTP/1.1\r\n\r\n",
                        b"GET http://127.0.0.1\x00.example.org:8443/ HTTP/1.1\r\n\r\n",
                        b"CONNECT " + b"a" * 250 + b".example.org:8443 HTTP/1.1\r\n\r\n"):
                self.assertTrue(self.ask(raw).startswith(b"HTTP/1.1 400"), raw)
            resolve.assert_not_called()
            self.assertEqual([(e, kw.get("why")) for e, kw in self.said], [("refused", "not listed")] * 3)
            # a listed one is looked up, and still refused when it is no public address
            self.assertIn(b"is not a public address", self.ask(b"CONNECT a.example.org:8443 HTTP/1.1\r\n\r\n"))
            resolve.assert_called_once_with("a.example.org", 8443)
        with mock.patch.object(egress, "ALLOW", []), mock.patch.object(egress, "resolve") as resolve:
            self.assertTrue(self.ask(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403"))   # a closing tier
            resolve.assert_not_called()

    def test_absolute_https_reaches_a_verified_tls_origin_at_the_checked_address(self):
        import ssl
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = os.path.join(tmp, "cert.pem"), os.path.join(tmp, "key.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=origin.invalid", "-addext", "subjectAltName=DNS:origin.invalid",
                            "-keyout", key, "-out", cert], check=True, capture_output=True)
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(self.path.encode())
                def log_message(self, *args):
                    pass
            origin = HTTPServer(("127.0.0.1", 0), Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            origin.socket = context.wrap_socket(origin.socket, server_side=True)
            thread = threading.Thread(target=origin.serve_forever, daemon=True)
            thread.start()
            trusted = ssl.create_default_context(cafile=cert)
            try:
                with mock.patch.object(egress, "resolve", return_value=((socket.AF_INET, origin.server_address), ["1.1.1.1"])) as resolve, \
                        mock.patch.object(egress.ssl, "create_default_context", return_value=trusted):
                    response = self.ask(b"GET https://origin.invalid/test?q=1 HTTP/1.1\r\nHost: origin.invalid\r\n\r\n")
                self.assertIn(b"200 OK", response)
                self.assertTrue(response.endswith(b"/test?q=1"))
                resolve.assert_called_once_with("origin.invalid", 443)
                with mock.patch.object(egress, "resolve", return_value=((socket.AF_INET, origin.server_address), ["1.1.1.1"])):
                    response = self.ask(b"GET https://origin.invalid/ HTTP/1.1\r\nHost: origin.invalid\r\n\r\n")
                self.assertIn(b"502 Bad Gateway", response)  # its self-signed certificate is not normally trusted
            finally:
                origin.shutdown()
                origin.server_close()
                thread.join(5)

    def test_a_local_service_at_the_unspecified_address_bypasses_the_public_proxy(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"local service")

            def log_message(self, *args):
                pass

        origin = HTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=origin.serve_forever, daemon=True)
        worker.start()
        try:
            with mock.patch.object(container, "EGRESS_ALIAS", "127.0.0.1"), \
                    mock.patch.object(container, "EGRESS_PORT", self.srv.getsockname()[1]):
                env = container.proxy_env()
            with mock.patch.dict(os.environ, env, clear=True):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler())
                with opener.open(f"http://0.0.0.0:{origin.server_port}/", timeout=5) as response:
                    self.assertEqual(response.read(), b"local service")
            self.assertEqual(self.said, [])
            self.assertTrue(self.ask(b"GET http://0.0.0.0:5000/ HTTP/1.1\r\nHost: 0.0.0.0\r\n\r\n")
                            .startswith(b"HTTP/1.1 403"))
        finally:
            origin.shutdown()
            origin.server_close()
            worker.join(timeout=5)


class Origins:
    """Two HTTP servers on 127.0.0.1 that answer each GET with its path and count what they got."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.got = {"named": [], "other": []}
        self.ports = {}
        for which in self.got:
            class Handler(BaseHTTPRequestHandler):
                got = self.got[which]

                def do_GET(self):
                    self.got.append(self.path)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(self.path.encode())

                def log_message(self, *args):
                    pass
            server = HTTPServer(("127.0.0.1", 0), Handler)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            case.addCleanup(worker.join, 5)
            case.addCleanup(server.server_close)
            case.addCleanup(server.shutdown)
            self.ports[which] = server.server_port


def first_answer(proxy: tuple, raw: bytes) -> bytes:
    """The proxy's first answer to ``raw``, the connection then closed: a tunnel it opens stays open otherwise."""
    with socket.create_connection(proxy, timeout=10) as s:
        s.sendall(raw)
        return s.recv(4096)


class Local(unittest.TestCase):
    """The opt-in local list under each of the proxy's tiers: a named destination off the public web is let through
    as named, every other one is still refused, whether the tier lets any public destination through or none."""

    setUp, ask = Refusals.setUp, Refusals.ask

    def refused_all_but_the_named(self, named: int, other: int) -> list[bytes]:
        return [b"GET http://127.0.0.1:%d/ HTTP/1.1\r\n\r\n" % other,
                b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % other,
                b"GET http://localhost:%d/ HTTP/1.1\r\n\r\n" % named,
                b"CONNECT [::1]:%d HTTP/1.1\r\n\r\n" % named,
                b"CONNECT 127.0.0.2:%d HTTP/1.1\r\n\r\n" % named,
                b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\n\r\n",
                b"CONNECT 10.0.0.1:%d HTTP/1.1\r\n\r\n" % named,
                b"CONNECT 192.168.1.1:443 HTTP/1.1\r\n\r\n",
                b"GET http://100.100.100.200/ HTTP/1.1\r\n\r\n"]

    def test_a_named_local_destination_is_let_through_and_every_other_local_one_refused(self):
        o = Origins(self)
        named, other = o.ports["named"], o.ports["other"]
        for allow in (None, []):
            with self.subTest(allow=allow), mock.patch.object(egress, "LOCAL", [("127.0.0.1", named)]), \
                    mock.patch.object(egress, "ALLOW", allow):
                got = self.ask(b"GET http://127.0.0.1:%d/page?q=1 HTTP/1.1\r\nHost: elsewhere\r\n\r\n" % named)
                self.assertTrue(got.startswith(b"HTTP/1.0 200"), got)
                self.assertTrue(got.endswith(b"/page?q=1"), got)
                self.assertTrue(first_answer(self.srv.getsockname(), b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % named)
                                .startswith(b"HTTP/1.1 200 Connection established"))
                for raw in self.refused_all_but_the_named(named, other):
                    self.assertTrue(self.ask(raw).startswith(b"HTTP/1.1 403"), raw)
        self.assertEqual(o.got["other"], [])
        self.assertEqual(o.got["named"], ["/page?q=1", "/page?q=1"])

    def test_without_the_list_no_local_destination_is_let_through(self):
        o = Origins(self)
        for allow in (None, [], ["127.0.0.1:%d" % o.ports["named"]]):
            with self.subTest(allow=allow), mock.patch.object(egress, "ALLOW", allow):
                for raw in (b"GET http://127.0.0.1:%d/ HTTP/1.1\r\n\r\n" % o.ports["named"],
                            b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % o.ports["named"]):
                    self.assertTrue(self.ask(raw).startswith(b"HTTP/1.1 403"), raw)
        self.assertEqual(o.got, {"named": [], "other": []})

    def test_a_proxy_says_the_port_it_bound_and_lets_its_local_destination_alone_through(self):
        o = Origins(self)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            fixed = s.getsockname()[1]
        for listen, public in (("127.0.0.1:0", False), (f"127.0.0.1:{fixed}", True)):
            with self.subTest(listen=listen):
                proxy = subprocess.Popen([sys.executable, egress.__file__, "--listen", listen,
                                          "--local", f"127.0.0.1:{o.ports['named']}", *([] if public else ["--allow", ""])],
                                         stdout=subprocess.PIPE, text=True)
                self.addCleanup(proxy.stdout.close)
                self.addCleanup(proxy.wait, 10)
                self.addCleanup(proxy.kill)
                said = json.loads(proxy.stdout.readline())
                self.assertEqual(said["event"], "listening")
                if listen.endswith(":0"):
                    self.assertNotEqual(said["port"], 0)
                else:
                    self.assertEqual(said["port"], fixed)
                at = ("127.0.0.1", said["port"])
                self.assertTrue(first_answer(at, b"GET http://127.0.0.1:%d/x HTTP/1.1\r\n\r\n" % o.ports["named"])
                                .startswith(b"HTTP/1.0 200"))
                for raw in self.refused_all_but_the_named(o.ports["named"], o.ports["other"]):
                    self.assertTrue(first_answer(at, raw).startswith(b"HTTP/1.1 403"), raw)
                self.assertEqual(json.loads(proxy.stdout.readline())["event"], "allowed")
        self.assertEqual(o.got["other"], [])

    def test_a_local_destination_is_an_address_and_a_port(self):
        for local in ("localhost:80", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:x", "*.example.org:80"):
            with self.subTest(local=local):
                r = subprocess.run([sys.executable, egress.__file__, "--listen", "127.0.0.1:0", "--local", local],
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")


class TerminalBench(unittest.TestCase):
    """The driver's setup, over a made-up upstream: processes are kept for the
    tasks whose tests need a service the agent left running, and only them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for t in ("mailman", "regex-log", "build-pmars", "nginx-request-logging", "bn-fit-modify", "mteb-retrieve",
                  "hf-model-inference", "install-windows-3.11"):
            os.makedirs(os.path.join(self.tmp, t))
            with open(os.path.join(self.tmp, t, "instruction.md"), "w") as f:
                f.write("do it\n")
            with open(os.path.join(self.tmp, t, "task.toml"), "w") as f:
                f.write("[verifier]\ntimeout_sec = 300\n")

    def setup_of(self, unit):
        r = subprocess.run(["python3", os.path.join(TB, "driver.py")], input=json.dumps({"op": "setup", "unit": unit, "dir": self.tmp}) + "\n",
                           env={"PATH": os.environ["PATH"], "NULLIUS_UPSTREAM": self.tmp}, stdout=subprocess.PIPE, text=True, timeout=60)
        return json.loads(r.stdout)

    def test_a_service_task_keeps_its_processes_and_the_rest_do_not(self):
        kept = self.setup_of("mailman")["verify"]
        self.assertIs(kept["keep_processes"], True)
        self.assertEqual(container.step_problems(kept, collect=True), [])
        plain = self.setup_of("regex-log")["verify"]
        self.assertNotIn("keep_processes", plain)
        self.assertEqual(container.step_problems(plain, collect=True), [])
        self.assertNotIn("internet", self.setup_of("regex-log"))
        self.assertIs(self.setup_of("build-pmars")["internet"], True)
        self.assertIs(self.setup_of("nginx-request-logging")["verify"]["keep_processes"], True)
        self.assertIs(self.setup_of("hf-model-inference")["verify"]["keep_processes"], True)
        self.assertIs(self.setup_of("install-windows-3.11")["verify"]["keep_processes"], True)

    def test_a_reward_left_by_the_agent_does_not_count(self):
        logs = os.path.join(self.tmp, "verifier")
        os.makedirs(logs)
        script = os.path.join(self.tmp, "test.sh")
        step = self.setup_of("regex-log")["verify"]
        command = step["run"][-1].replace(step["collect"], logs).replace("/tests/test.sh", script)
        for tests, expected in (("exit 1\n", 0.0), (f"echo 1 > {logs}/reward.txt\n", 1.0)):
            with self.subTest(tests=tests):
                for name in ("reward.txt", "reward.json"):
                    with open(os.path.join(logs, name), "w") as f:
                        f.write("1\n")
                with open(script, "w") as f:
                    f.write(tests)
                checked = subprocess.run([*step["run"][:-1], command], capture_output=True, timeout=30)
                self.assertEqual(checked.returncode, 1 if expected == 0 else 0)
                self.assertFalse(os.path.exists(os.path.join(logs, "reward.json")))
                request = {"op": "score", "unit": "regex-log", "dir": self.tmp,
                           "transcript": [], "answer": "", "verified": {"dir": logs}}
                scored = subprocess.run(["python3", os.path.join(TB, "driver.py")],
                                        input=json.dumps(request) + "\n", capture_output=True, text=True, check=True)
                result = json.loads(scored.stdout)
                self.assertEqual((result["reward"], result["passed"]), (expected, bool(expected)))

    def test_all_tasks_have_image_pins_and_only_downloading_tasks_get_internet(self):
        with mock.patch("sys.stdin", []):     # the driver serves its stdin as it loads: not the test runner's
            data = runpy.run_path(os.path.join(TB, "driver.py"), run_name="metadata")
        self.assertEqual((len(data["ALL"]), len(data["INTERNET"]), len(data["OFFLINE"])), (89, 38, 51))
        self.assertFalse(set(data["INTERNET"]) & set(data["OFFLINE"]))
        self.assertEqual(set(data["ALL"]), set(data["IMAGES"]))
        for image in data["IMAGES"].values():
            self.assertEqual(container.spec_problems({"pull": image}), [])
        self.assertEqual(data["DATASETS"]["full"], data["ALL"])

    def test_every_task_is_prepared_with_tmux_through_the_proxy(self):
        for unit in ("mailman", "regex-log"):
            prep = self.setup_of(unit)["prepare"]
            self.assertEqual(container.step_problems(prep, collect=False), [])
            self.assertIs(prep["network"], True)
            self.assertIn("tmux", prep["run"][-1])

    def test_the_tmux_script_leaves_an_image_that_has_it_alone(self):
        script = self.setup_of("regex-log")["prepare"]["run"][-1]
        bin_ = os.path.join(self.tmp, "bin")
        os.makedirs(bin_)
        for name in ("tmux", "apt-get"):                      # tmux here; apt-get would record being called
            with open(os.path.join(bin_, name), "w") as f:
                f.write(f"#!/bin/sh\necho {name} called >> {self.tmp}/called\n")
            os.chmod(os.path.join(bin_, name), 0o755)
        r = subprocess.run(["sh", "-c", script], env={"PATH": bin_ + ":/usr/bin:/bin"}, stdout=subprocess.PIPE, text=True, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertIn("already here", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "called")))


class TerminalBenchPro(unittest.TestCase):
    def test_service_tasks_are_listed_and_preserve_their_entrypoint(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("optimize-product-search-query", "retrieve-vault-root-token", "ordinary"):
                os.mkdir(os.path.join(root, name))
                with open(os.path.join(root, name, "task.toml"), "w") as f:
                    f.write("[agent]\ntimeout_sec = 3600\n")
                with open(os.path.join(root, name, "instruction.md"), "w") as f:
                    f.write("task")
            with mock.patch.dict(os.environ, NULLIUS_UPSTREAM=root), mock.patch("sys.stdin", []):
                driver = runpy.run_path(os.path.join(definitions.CATALOGUE, "benchmarks", "terminal-bench-pro", "driver.py"))
                self.assertEqual(len(driver["units"]("full")["units"]), 3)
                for name in ("optimize-product-search-query", "retrieve-vault-root-token"):
                    setup = driver["setup"](name, root)
                    self.assertTrue(setup["image"]["keep_entrypoint"])
                    self.assertTrue(setup["verify"]["keep_processes"])
                self.assertNotIn("keep_entrypoint", driver["setup"]("ordinary", root)["image"])


def _docker_ready() -> str:
    return docker_tier.why_not()


def _online() -> bool:
    try:
        urllib.request.urlopen("https://pypi.org/simple/", timeout=10).close()
        return True
    except OSError:
        return False


@unittest.skipIf(_docker_ready(), _docker_ready() or "")
class InDocker(unittest.TestCase):
    """A box of the base image (it has curl): what an agent leaves running is
    gone before the check, and the check's way out reaches public addresses only."""

    def setUp(self):
        self.box = container.Box("nullius-test-check-safety", "u0001", container.base_tag(), workdir="/").start()
        self.addCleanup(self.box.stop)

    def test_a_loop_left_running_is_gone_before_the_check(self):
        self.box.run(["sh", "-c", "(while :; do date > /tmp/alive; sleep 0.2; done) >/dev/null 2>&1 & "
                                  "(sh -c 'while :; do sleep 1; done' &) ; echo left"], 30)
        stopped = self.box.settle()
        self.assertTrue(any(s.endswith(" sh") for s in stopped), stopped)
        r = self.box.run(["sh", "-c", "rm -f /tmp/alive; sleep 1; test ! -e /tmp/alive && echo gone"], 30)
        self.assertEqual(r["output"].strip(), "gone")
        self.assertEqual(self.box.settle(), [])             # and the keep-alive still keeps the box up
        self.assertEqual(self.box.run(["true"], 30)["exit"], 0)

    def test_the_checks_way_out_reaches_public_addresses_only(self):
        env = self.box.online()
        curl = lambda url, *extra: self.box.run(["curl", "-sS", *extra, "-o", "/dev/null", "-w", "%{http_code}",
                                                 "--max-time", "15", url], 30, env=env)["output"].strip()[-3:]
        for url in ("http://169.254.169.254/latest/meta-data/", "http://100.100.100.200/", "http://10.0.0.1/",
                    "https://169.254.169.254/"):
            self.assertIn(curl(url), ("403", "000"), url)
        self.assertIn("refused", self.box.egress_said())
        self.assertNotEqual(curl("http://1.1.1.1/", "--noproxy", "*"), "200")       # no route but the proxy
        if _online():
            self.assertEqual(curl("https://pypi.org/simple/"), "200")

    def test_a_run_s_tier_reaches_the_checks_way_out(self):
        self.addCleanup(container.allow, None)
        container.allow(["pypi.org:443"])
        env = self.box.online()
        curl = lambda url: self.box.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "15", url],
                                        30, env=env)["output"].strip()[-3:]
        self.assertNotEqual(curl("https://example.com/"), "200")
        self.assertIn('"why": "not listed"', self.box.egress_said())
        if _online():
            self.assertEqual(curl("https://pypi.org/simple/"), "200")

    def test_a_preparations_way_out_is_gone_before_the_agent(self):
        name = self.box.name + "-egress"
        env = self.box.online()
        self.assertEqual(self.box.run(["getent", "hosts", "egress"], 30)["exit"], 0)
        self.box.offline()
        self.assertIsNone(self.box.egress)
        listed = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^/{name}$"], stdout=subprocess.PIPE, text=True)
        self.assertEqual(listed.stdout.strip(), "")
        self.assertNotEqual(self.box.run(["getent", "hosts", "egress"], 30)["exit"], 0)     # no egress name left
        r = self.box.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10",
                          "https://pypi.org/simple/"], 30, env=env)
        self.assertNotEqual(r["output"].strip()[-3:], "200")                                 # nor a route out
        self.assertNotEqual(self.box.run(["curl", "-sS", "--max-time", "10", "--noproxy", "*", "http://1.1.1.1/"], 30)["exit"], 0)


if __name__ == "__main__":
    unittest.main()
