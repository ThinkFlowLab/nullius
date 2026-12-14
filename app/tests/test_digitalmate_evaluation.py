"""The job pin and deployment options reach the installed product ACP client."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from nullius.standard.contract import definitions


ENTRY = Path(__file__).resolve().parents[1] / "nullius/catalogue/agents/digitalmate"
VERSION = "main-evaluation-v1"


class EvaluationTest(unittest.TestCase):
    def test_job_pin_is_isolated_and_carries_no_other_versions_proofs(self):
        spec = importlib.util.spec_from_file_location("prepare_dm", ENTRY / "evaluation_prepare.py")
        prepare = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prepare)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "job"
            prepare.pin(root, "a" * 40)
            agent = definitions.get("agent", "digitalmate@" + VERSION, str(root))
            self.assertEqual(agent["upstream"]["tested"], "a" * 40)
            self.assertEqual(agent["proven"], {})
            self.assertTrue((Path(agent["_here"]) / "evaluation_agent.py").is_file())
            with self.assertRaises(FileExistsError):
                prepare.pin(root, "b" * 40)
            with self.assertRaises(ValueError):
                prepare.pin(Path(tmp) / "other", "main")

    def test_catalogue_launches_product_with_deployment_provider(self):
        agent = json.loads((ENTRY / "agent.json").read_text())["versions"][VERSION]
        self.assertIn("dm_evaluation.prepare", agent["install"]["commands"][-1])
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "dm_evaluation"
            package.mkdir()
            (package / "acp.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
            args = [s.replace("{here}", str(ENTRY)).replace("{install}", tmp) for s in agent["start"]["acp"]]
            for provider in agent["options"]["search_provider"]["values"]:
                env = dict(os.environ, HOME=tmp, PYTHONPATH=tmp, DM_EVALUATION_SEARCH_PROVIDER=provider)
                env.pop("DM_EVALUATION_TURN_SECONDS", None)
                result = subprocess.check_output([sys.executable, *args[1:]], env=env, text=True)
                self.assertEqual(json.loads(result), ["--source", tmp + "/src", "--search-provider", provider,
                                                     "--evidence", tmp + "/.dm-evaluation"])

    def test_explicit_evidence_and_deadline_override_defaults_in_both_argument_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "dm_evaluation"
            package.mkdir()
            (package / "acp.py").write_text(
                "import argparse, json\n"
                "p = argparse.ArgumentParser()\n"
                "p.add_argument('--search-provider')\n"
                "p.add_argument('--evidence')\n"
                "p.add_argument('--turn-seconds', type=float)\n"
                "print(json.dumps(vars(p.parse_args())))\n")
            env = dict(os.environ, HOME=tmp, PYTHONPATH=tmp,
                       DM_EVALUATION_SEARCH_PROVIDER="keenable_public",
                       DM_EVALUATION_TURN_SECONDS="1800")
            evidence = str(Path(tmp) / "chosen evidence")
            for options in (["--evidence", evidence, "--turn-seconds", "17"],
                            ["--evidence=" + evidence, "--turn-seconds=17"], []):
                with self.subTest(options=options):
                    result = subprocess.check_output(
                        [sys.executable, str(ENTRY / "evaluation_agent.py"), *options],
                        env=env, text=True)
                    parsed = json.loads(result)
                    self.assertEqual(parsed["evidence"], evidence if options else tmp + "/.dm-evaluation")
                    self.assertEqual(parsed["turn_seconds"], 17 if options else 1800)
