"""MedAgentBench's FHIR server: the authors' address, localhost:8080, reaches it; every other address is left as upstream has it.

Docker is stubbed, and so is urllib3's ``create_connection`` (requests opens its
connections there): the stand-in connects with a real socket, so the tests see
where a connection lands.
"""
import importlib.util
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

FHIR = Path(__file__).resolve().parents[1] / "nullius" / "catalogue" / "benchmarks" / "medagentbench" / "fhir.py"
PROXIES = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")


def load():
    spec = importlib.util.spec_from_file_location("medagentbench_fhir", FHIR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    return s


class FhirServerTest(unittest.TestCase):
    def setUp(self):
        self.fhir = load()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fhir.LOCK = os.path.join(temp.name, "lock")
        self.server, self.other = listener(), listener()            # the FHIR server's free port; any other address
        for s in (self.server, self.other):
            self.addCleanup(s.close)
        port = self.server.getsockname()[1]
        connection = ModuleType("urllib3.util.connection")
        connection.create_connection = lambda where, *a, **k: socket.create_connection(where, timeout=5)
        util, urllib3 = ModuleType("urllib3.util"), ModuleType("urllib3")
        util.connection, urllib3.util = connection, util
        self.connection = connection

        def docker(*args, seconds=120):
            return {"inspect": f"true {self.fhir.IMAGE}", "port": f"127.0.0.1:{port}"}[args[0]]
        env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy",) + PROXIES}
        env["https_proxy"] = "http://proxy.invalid:3128"                          # this machine's own proxy
        for p in (patch.dict(os.environ, env, clear=True), patch.object(self.fhir.subprocess, "Popen"),
                  patch.object(self.fhir, "_docker", docker),
                  patch.dict(sys.modules, {"urllib3": urllib3, "urllib3.util": util, "urllib3.util.connection": connection})):
            p.start()
            self.addCleanup(p.stop)

    def lands(self, where):
        """The listener a connection to ``where`` reaches."""
        with self.connection.create_connection(where):
            for s in (self.server, self.other):
                s.settimeout(0.5)
                try:
                    s.accept()[0].close()
                    return s
                except socket.timeout:
                    pass

    def test_only_the_authors_address_reaches_the_server_and_no_proxy_stands_in_front(self):
        self.fhir.start(lambda: True)
        self.fhir.start(lambda: True)                                             # a second start wraps once
        self.assertIs(self.lands(("localhost", 8080)), self.server)
        self.assertIs(self.lands(("127.0.0.1", "8080")), self.server)
        self.assertIs(self.lands(self.other.getsockname()), self.other)          # any other address: as upstream
        self.assertEqual(os.environ["https_proxy"], "http://proxy.invalid:3128")
        self.assertNotIn("http_proxy", os.environ)
        for name in ("no_proxy", "NO_PROXY"):                                     # localhost: never a proxy
            self.assertEqual(os.environ[name], "localhost,127.0.0.1")


if __name__ == "__main__":
    unittest.main()
