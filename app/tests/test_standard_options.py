"""An agent's options: what a run may set of the agent's own behaviour, each
defaulting to the vendor's own. Checked in the definition, filled into its
templates as ``{opt_<name>}``, taken by the cli and the builder, and recorded
in the job's config so two runs say what differed."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import tomllib
import unittest

from nullius.standard import cli
from nullius.standard.contract import definitions
from nullius.standard.pages import recipe
from nullius.standard.proofs import conform
from nullius.standard.requirements import install
from nullius.standard.runner import run

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "standard")
ROOT = os.path.join(FIX, "catalogue")
EFFORT = {"summary": "How hard the model reasons; the vendor's default.", "values": ["low", "medium", "high"], "default": "medium"}


def agent(**kw):
    d = {"schema": "nullius.agent/v1", "key": "bot", "label": "Bot", "summary": "A bot.",
         "upstream": {"package": "bot-acp", "version": "1.0.0", "license": "MIT"},
         "install": {"npm": ["bot-acp@1.0.0"]},
         "start": {"acp": ["{install}/node_modules/.bin/bot-acp"]},
         "model": {"apis": ["chat"], "env": {"OPENAI_BASE_URL": "{base_url}", "BOT_EFFORT": "{opt_effort}"}},
         "options": {"effort": dict(EFFORT)}}
    d.update(kw)
    return d


class Problems(unittest.TestCase):
    def test_a_default_it_does_not_allow_is_refused(self):
        bad = definitions.problems(agent(options={"effort": dict(EFFORT, default="max")}), "agent")
        self.assertEqual(bad, ["options.effort.default: the vendor's own default, a value it allows"])

    def test_values_or_a_pattern_and_plain_words_only(self):
        both = definitions.problems(agent(options={"effort": dict(EFFORT, pattern="^[a-z]+$")}), "agent")
        self.assertIn("options.effort: values or pattern, one of them", both)
        quote = definitions.problems(agent(options={"effort": dict(EFFORT, values=["low", 'x"; rm', "medium"])}), "agent")
        self.assertIn("options.effort.values: distinct plain words", quote)
        pattern = {"summary": "s", "pattern": "^[0-9]{1,3}$", "default": "40", "example": "16"}
        self.assertEqual(definitions.problems(agent(options={"effort": pattern}), "agent"), [])
        self.assertTrue(definitions.problems(agent(options={"effort": dict(pattern, default="x")}), "agent"))

    def test_a_pattern_carries_an_example_it_allows(self):
        pattern = {"summary": "s", "pattern": "^[0-9]{1,3}$", "default": "40"}
        self.assertEqual(definitions.problems(agent(options={"effort": pattern}), "agent"), [])
        for example in (16, "x", "1234", "40"):
            o = dict(pattern, example=example)
            self.assertIn("options.effort.example: a value its pattern allows besides its default, shown in its place", definitions.problems(agent(options={"effort": o}), "agent"))

    def test_a_bundled_pattern_has_an_example_only_beside_a_word_default(self):
        """"200 e.g. 100" reads as two defaults: an example only where the default is a word (default, none)."""
        number = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?$")
        for kind in ("benchmark", "agent", "module"):
            for d in definitions.load(kind, root=definitions.CATALOGUE, every=True)[0]:
                for n, o in (d.get("options") or {}).items():
                    if "pattern" in o:
                        self.assertEqual("example" in o, not number.match(str(o.get("default"))), f"{d['_ref']} {n}")

    def test_writes_names_some_of_its_values_and_the_text_each_puts_in_its_slot(self):
        self.assertEqual(definitions.problems(agent(options={"effort": dict(EFFORT, writes={"high": "max", "low": ""})}), "agent"), [])
        for writes in ({}, {"max": "x"}, {"high": 3}, ["high"]):
            with self.subTest(writes=writes):
                self.assertIn("options.effort.writes: {value: the text its slot writes for it}, for some of its values",
                              definitions.problems(agent(options={"effort": dict(EFFORT, writes=writes)}), "agent"))
        pattern = {"summary": "s", "pattern": "^[0-9]+$", "default": "40", "writes": {"40": "x"}}
        self.assertTrue(definitions.problems(agent(options={"effort": pattern}), "agent"))

    def test_names_name_some_of_its_values_each_its_own(self):
        self.assertEqual(definitions.problems(agent(options={"effort": dict(EFFORT, names={"high": "High"})}), "agent"), [])
        for names in ({"max": "Max"}, {"high": ""}, {"high": "Same", "low": "Same"}, ["high"]):
            with self.subTest(names=names):
                self.assertIn("options.effort.names: a name for some of its values, each its own",
                              definitions.problems(agent(options={"effort": dict(EFFORT, names=names)}), "agent"))

    def test_a_name_and_a_summary(self):
        bad = definitions.problems(agent(options={"Effort": dict(EFFORT), "effort": dict(EFFORT, summary="")}), "agent")
        self.assertIn("options: 'Effort' is not a name (lower case letters and _)", bad)
        self.assertIn("options.effort.summary: say what it changes, and where its default comes from", bad)

    def test_every_slot_is_an_option(self):
        d = agent(options={}, env={"BOT_MODE": "{opt_mode}"})
        bad = definitions.problems(d, "agent")
        self.assertIn("model.env.BOT_EFFORT: {opt_effort} is not an option (options.effort)", bad)
        self.assertIn("env.BOT_MODE: {opt_mode} is not an option (options.mode)", bad)

    def test_a_slot_in_a_config_file_is_checked_too(self):
        here = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, here)
        with open(os.path.join(here, "conf.toml"), "w") as f:
            f.write('effort = "{opt_effort}"\nspeed = "{opt_speed}"\n')
        d = agent(_here=here, model={"apis": ["chat"], "files": {"{home}/.bot/conf.toml": "conf.toml"}})
        self.assertEqual(definitions.problems(d, "agent"), ["model.files: conf.toml: {opt_speed} is not an option (options.speed)"])

    def test_a_version_adds_its_own_options_to_the_shared_ones(self):
        d = agent(default="2.0.0", versions={"2.0.0": {"install": {"npm": ["bot-acp@2.0.0"]},
                                                       "options": {"speed": {"summary": "s", "values": ["a", "b"], "default": "a"}}},
                                             "1.0.0": {"install": {"npm": ["bot-acp@1.0.0"]}}})
        del d["install"]
        d["upstream"] = {"license": "MIT"}
        self.assertEqual(definitions.problems(d, "agent"), [])
        self.assertEqual(sorted(definitions.resolve(d, "2.0.0")["options"]), ["effort", "speed"])
        self.assertEqual(sorted(definitions.resolve(d, "1.0.0")["options"]), ["effort"])

    def test_a_fidelity_command_carries_the_prompt(self):
        ok = agent(fidelity={"command": ["{install}/node_modules/.bin/bot", "exec", "--", "{prompt}"]})
        self.assertEqual(definitions.problems(ok, "agent"), [])
        bad = definitions.problems(agent(fidelity={"command": ["bot", "exec"]}), "agent")
        self.assertIn("fidelity.command: carries {prompt}", bad)


class Values(unittest.TestCase):
    def test_an_unknown_name_or_value_is_said(self):
        _, bad = definitions.options_of(agent(), {"effort": "max", "speed": "x"})
        self.assertEqual(bad, ["Bot has no option 'speed' (its options: effort)", "option effort: 'max' is not one of low, medium, high"])

    def test_the_slots_are_filled_in_variables_files_and_its_own_env(self):
        here, home = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, here)
        self.addCleanup(shutil.rmtree, home)
        with open(os.path.join(here, "conf.toml"), "w") as f:
            f.write('model = "{model}"\neffort = "{opt_effort}"\n')
        d = agent(_here=here, env={"BOT_OWN": "e-{opt_effort}"},
                  model={"apis": ["chat"], "env": {"BOT_EFFORT": "{opt_effort}", "BOT_BASE": "{base}"}, "files": {"{home}/.bot/conf.toml": "conf.toml"}})
        env = run.agent_env(d, here, home, "http://relay/v1", "m-1", {"effort": "high"})
        self.assertEqual((env["BOT_EFFORT"], env["BOT_OWN"], env["BOT_BASE"]), ("high", "e-high", "http://relay"))   # an Anthropic client adds /v1 itself
        with open(os.path.join(home, ".bot", "conf.toml")) as f:
            self.assertEqual(f.read(), 'model = "m-1"\neffort = "high"\n')
        env = run.agent_env(d, here, home, "http://relay/v1", "m-1")
        self.assertEqual(env["BOT_EFFORT"], "medium")                  # nothing set: the vendor's default, written out


class Writes(unittest.TestCase):
    def test_a_value_writes_its_own_text_and_the_others_themselves(self):
        here, home = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, here)
        self.addCleanup(shutil.rmtree, home)
        with open(os.path.join(here, "conf.json"), "w") as f:
            f.write('{"deny": [{opt_effort}]}')
        d = agent(_here=here, model={"apis": ["chat"], "env": {"BOT_EFFORT": "{opt_effort}"}, "files": {"{home}/conf.json": "conf.json"}},
                  options={"effort": dict(EFFORT, writes={"high": '"Web"', "medium": ""})})
        for value, deny, env in (("high", ["Web"], '"Web"'), ("medium", [], ""), ("low", None, "low")):
            with self.subTest(value=value):
                got = run.agent_env(d, here, home, "http://relay/v1", "m-1", {"effort": value})
                self.assertEqual(got["BOT_EFFORT"], env)
                with open(os.path.join(home, "conf.json")) as f:
                    text = f.read()
                self.assertEqual(json.loads(text)["deny"] if deny is not None else text, deny if deny is not None else '{"deny": [low]}')

    def test_each_bundled_web_switch_keeps_its_file_valid_and_turns_the_tools_off(self):
        """What `web_tools` writes into each one's settings, as the vendor reads it."""
        files = {"claude-code": (".claude/settings.json", json.loads, lambda d: d["permissions"]["deny"], [], ["WebSearch", "WebFetch"]),
                 "codex": (".codex/config.toml", tomllib.loads, lambda d: d.get("web_search"), None, "disabled"),
                 "opencode": (".config/opencode/opencode.json", json.loads, lambda d: d["permission"]["webfetch"], "allow", "deny"),
                 "kilo-code": (".config/kilo/kilo.json", json.loads,
                               lambda d: [d["permission"].get(k) for k in ("webfetch", "websearch")],
                               [None, None], ["deny", "deny"])}
        for key, (path, parse, switch, on, off) in files.items():
            for value, expected in (("default", on), ("off", off)):
                with self.subTest(agent=key, value=value):
                    home = tempfile.mkdtemp()
                    self.addCleanup(shutil.rmtree, home)
                    run.agent_env(definitions.get("agent", key, definitions.CATALOGUE), "/inst", home, "http://relay/u/v1", "m-1", {"web_tools": value})
                    with open(os.path.join(home, path)) as f:
                        self.assertEqual(switch(parse(f.read())), expected)

    def test_kilo_options_keep_main_and_small_models_on_the_relay(self):
        d = definitions.get("agent", "kilo-code", definitions.CATALOGUE)
        for effort in d["options"]["reasoning_effort"]["values"]:
            for web in ("default", "off"):
                with self.subTest(effort=effort, web=web), tempfile.TemporaryDirectory() as home:
                    env = run.agent_env(d, "/inst", home, "http://relay/u/v1", "m-1",
                                        {"reasoning_effort": effort, "web_tools": web})
                    with open(env["KILO_CONFIG"]) as f:
                        cfg = json.load(f)
                    self.assertEqual(cfg["enabled_providers"], ["nullius"])
                    self.assertEqual((cfg["model"], cfg["small_model"]), ("nullius/m-1", "nullius/m-1"))
                    provider = cfg["provider"]["nullius"]
                    self.assertEqual(provider["options"], {"baseURL": "http://relay/u/v1", "apiKey": run.relay.PLACEHOLDER_KEY})
                    self.assertEqual(provider["models"]["m-1"]["options"],
                                     {} if effort == "default" else {"reasoningEffort": effort})


class ABenchmarksOwn(unittest.TestCase):
    """A benchmark whose rules fix an agent setting (``agent_options``): every agent that has it runs with that value."""
    BENCH = {"key": "fixed", "label": "Fixed", "agent_options": {"effort": "high"}}

    def test_an_agent_that_has_the_option_runs_with_the_benchmarks_value(self):
        a = dict(agent(), _kind="agent")
        self.assertEqual(definitions.agent_options_of(self.BENCH, a), ({"effort": "high"}, []))
        self.assertEqual(definitions.agent_options_of(self.BENCH, a, {"effort": "high"}), ({"effort": "high"}, []))
        vals, bad = definitions.agent_options_of(self.BENCH, a, {"effort": "low"})
        self.assertEqual(bad, ["Fixed runs every agent with effort=high, not low"])

    def test_an_agent_without_it_or_another_kind_runs_as_it_is(self):
        self.assertEqual(definitions.agent_options_of(self.BENCH, dict(agent(options={}), _kind="agent")), ({}, []))
        self.assertEqual(definitions.agent_options_of(self.BENCH, dict(agent(), _kind="module")), ({"effort": "medium"}, []))

    def test_what_the_run_itself_holds_is_set_the_same_way_under_its_own_name(self):
        a, held = dict(agent(), _kind="agent"), {"--network model": {"effort": "low"}}
        self.assertEqual(definitions.agent_options_of({"label": "Plain"}, a, None, held), ({"effort": "low"}, []))
        self.assertEqual(definitions.agent_options_of({"label": "Plain"}, a, {"effort": "high"}, held)[1],
                         ["--network model runs every agent with effort=low, not high"])
        self.assertEqual(definitions.agent_options_of({"label": "Plain"}, dict(agent(options={}), _kind="agent"), None, held), ({}, []))

    def test_a_value_the_agent_does_not_allow_is_said(self):
        bench = dict(self.BENCH, agent_options={"effort": "max"})
        self.assertEqual(definitions.agent_options_of(bench, dict(agent(), _kind="agent"))[1],
                         ["option effort: 'max' is not one of low, medium, high, and Fixed runs every agent with effort=max"])

    def test_the_field_is_names_and_plain_words(self):
        bench = definitions.get("benchmark", "fakebench", ROOT)
        self.assertEqual(definitions.problems(dict(bench, agent_options={"web_tools": "off"}), "benchmark"), [])
        for bad in (["web_tools"], {"Web": "off"}, {"web_tools": "a b"}, {"web_tools": 1}):
            with self.subTest(agent_options=bad):
                self.assertIn("agent_options: {an agent option's name: the value every agent that has it runs with}",
                              definitions.problems(dict(bench, agent_options=bad), "benchmark"))


class InARun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._home = install.HOME
        install.HOME = os.path.join(self.tmp, "home")

    def tearDown(self):
        install.HOME = self._home
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake(self):
        return dict(definitions.get("agent", "fake", ROOT), options={"effort": dict(EFFORT)}, env={"FAKE_EFFORT": "{opt_effort}"})

    def test_the_jobs_config_records_every_option_defaults_included(self):
        bench = definitions.get("benchmark", "fakebench", ROOT)
        job = run.run(bench, self.fake(), model="m-1", provider="custom", jobs_root=self.tmp, limit=1, concurrency=1,
                      env={"MODEL_API_URL": "http://127.0.0.1:9/v1"}, say=lambda s: None, unsandboxed=True)
        with open(os.path.join(job, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["options"], {"effort": "medium"})
        job = run.run(bench, self.fake(), model="m-1", provider="custom", jobs_root=self.tmp, limit=1, concurrency=1, name="hi",
                      env={"MODEL_API_URL": "http://127.0.0.1:9/v1"}, say=lambda s: None, unsandboxed=True, options={"effort": "high"})
        with open(os.path.join(job, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["options"], {"effort": "high"})

    def test_a_value_it_does_not_allow_is_refused_before_anything_starts(self):
        bench = definitions.get("benchmark", "fakebench", ROOT)
        with self.assertRaises(run.Refused) as e:
            run.Run(bench, self.fake(), model="m-1", provider="custom", jobs_root=self.tmp, env={"MODEL_API_URL": "http://x/v1"},
                    unsandboxed=True, options={"effort": "max"})
        self.assertIn("'max' is not one of low, medium, high", str(e.exception))

    def test_the_benchmarks_own_value_is_the_runs_and_another_is_refused(self):
        bench = dict(definitions.get("benchmark", "fakebench", ROOT), agent_options={"effort": "high"})
        job = run.run(bench, self.fake(), model="m-1", provider="custom", jobs_root=self.tmp, limit=1, concurrency=1,
                      env={"MODEL_API_URL": "http://127.0.0.1:9/v1"}, say=lambda s: None, unsandboxed=True)
        with open(os.path.join(job, "config.json")) as f:
            self.assertEqual(json.load(f)["standard"]["options"], {"effort": "high"})
        with self.assertRaises(run.Refused) as e:
            run.Run(bench, self.fake(), model="m-1", provider="custom", jobs_root=self.tmp, env={"MODEL_API_URL": "http://x/v1"},
                    unsandboxed=True, options={"effort": "low"})
        self.assertIn("runs every agent with effort=high, not low", str(e.exception))

    def test_the_cli_reads_name_equals_value(self):
        self.assertEqual(cli.options(["effort=high", "speed = a"]), {"effort": "high", "speed": "a"})
        with self.assertRaises(SystemExit):
            cli.options(["effort"])


class Conform(unittest.TestCase):
    def test_a_conformance_run_keeps_the_fidelity_proof(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        root = os.path.join(tmp, "catalogue")
        shutil.copytree(ROOT, root)
        path = os.path.join(root, "modules", "fakemem", "capability.json")
        with open(path) as f:
            d = json.load(f)
        d["proven"]["fidelity"] = {"verdict": "same", "on": "2026-10-12"}
        with open(path, "w") as f:
            json.dump(d, f)
        home, install.HOME = install.HOME, os.path.join(tmp, "home")
        try:
            conform.check(definitions.get("module", "fakemem", root), model="m", provider="custom", which=["cap.memory/v1"],
                          jobs_root=os.path.join(tmp, "jobs"), say=lambda s: None, env={"MODEL_API_URL": "http://127.0.0.1:9/v1"})
        finally:
            install.HOME = home
        self.assertEqual(definitions.get("module", "fakemem", root)["proven"]["fidelity"]["verdict"], "same")


class Builder(unittest.TestCase):
    def defs(self):
        d = {k: definitions.load(k, ROOT)[0] for k in ("benchmark", "agent", "module")}
        d["agent"] = [dict(a, options={"effort": dict(EFFORT)}) for a in d["agent"]]
        return d

    def recipe(self, **kw):
        return dict({"version": 1, "harness": "standard", "name": "n", "benchmark": "fakebench", "dataset": "all", "other": "fake",
                     "provider": "openai", "model": "gpt-5-mini", "limit": 2, "concurrency": 2, "unsandboxed": True,
                     "where": "local"}, **kw)

    def test_the_page_is_offered_each_option(self):
        page = recipe._other_page(self.defs()["agent"][0])
        self.assertEqual(page["options"], {"effort": {"label": "Effort", "summary": EFFORT["summary"], "default": "medium", "values": ["low", "medium", "high"]}})

    def test_a_chosen_option_reaches_the_command_and_the_review(self):
        out = recipe.compile(self.recipe(options={"effort": "high"}), self.defs())
        self.assertEqual(out["errors"], [])
        self.assertIn("--option effort=high", out["script"])
        self.assertIn(["Options", "Effort high"], [r[1:] for r in out["review"]])
        out = recipe.compile(self.recipe(), self.defs())
        self.assertNotIn("--option", out["script"])
        self.assertIn(["Options", "Effort medium (its default)"], [r[1:] for r in out["review"]])

    def test_an_option_with_a_label_is_named_by_it(self):
        d = self.defs()
        d["agent"] = [dict(a, options={"effort": dict(EFFORT, label="Thinking")}) for a in d["agent"]]
        self.assertIn(["Options", "Thinking medium (its default)"], [r[1:] for r in recipe.compile(self.recipe(), d)["review"]])

    def test_the_benchmarks_own_value_is_shown_fixed_and_never_sent_otherwise(self):
        d = self.defs()
        d["benchmark"] = [dict(b, agent_options={"effort": "high"}) for b in d["benchmark"]]
        label = next(b["label"] for b in d["benchmark"] if b["key"] == "fakebench")
        out = recipe.compile(self.recipe(options={"effort": "low"}), d)        # a recipe saved before: its value gives way
        self.assertEqual(out["errors"], [])
        self.assertNotIn("--option", out["script"])
        self.assertIn(["Options", f"Effort high ({label}'s)"], [r[1:] for r in out["review"]])
        self.assertEqual(recipe._bench_page(d["benchmark"][0])["agent_options"], {"effort": "high"})

    def test_a_value_it_does_not_allow_is_the_agent_steps_error(self):
        out = recipe.compile(self.recipe(options={"effort": "x; rm -rf"}), self.defs())
        self.assertEqual([e["step"] for e in out["errors"]], [recipe.STEP["agent"]])
        self.assertEqual(out["script"], "")


if __name__ == "__main__":
    unittest.main()
