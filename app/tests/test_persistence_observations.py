"""Evidence crosses the ACP boundary by cursor, never by model or workspace text."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock

from nullius.standard.protocols.acp import AgentFailed, Client


path = Path(__file__).resolve().parents[1] / "nullius/catalogue/benchmarks/past-bench/persistence.py"
spec = importlib.util.spec_from_file_location("past_test_persistence", path)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def empty():
    return {"memory_file_exists": False, "memory_chars": 0, "memory_entries": [],
            "skill_names": [], "skill_count": 0, "skill_docs": {},
            "internal_tools": {"calls": [], "tool_call_counts": {}, "memory_action_counts": {},
                               "skill_manage_action_counts": {}, "memory_read_count": 0,
                               "memory_write_count": 0, "memory_calls": 0, "session_search_calls": 0,
                               "skill_view_calls": 0, "skill_read_count": 0, "skill_manage_calls": 0,
                               "skill_create_count": 0, "skill_update_count": 0}}


def example(*kinds):
    before = {"version": 1, "sessionId": "s", "cursor": "a",
              "memory": {"status": "observed", "entries": []},
              "learned_skills": {"status": "unavailable"}}
    after = dict(before, cursor="b", memory={"status": "observed", "entries": ["private preference"]})
    return {"before": before, "window": {"version": 1, "sessionId": "s", "cursor": "a",
        "after": after, "status": "partial",
        "events": [{"kind": k, "id": str(i), "at": "2026-01-01T00:00:01Z"} for i,k in enumerate(kinds)]}}


class Observations(unittest.TestCase):
    def test_wrong_session_cursor_and_oversized_response_are_rejected(self):
        client = Client([], {}, "unused")
        pair = example()
        client.request = Mock(return_value=pair["before"])
        self.assertEqual(client.persistence("other"), {"status":"invalid"})
        self.assertEqual(client.persistence("s", {"cursor":"different"}), {"status":"invalid"})
        client.request.return_value = dict(pair["before"], extra="x"*262145)
        self.assertEqual(client.persistence("s"), {"status":"invalid"})
        client.request.side_effect = AgentFailed("private error")
        self.assertEqual(client.persistence("s"), {"status":"unavailable"})

    def test_write_cannot_be_credited_to_previous_state(self):
        pair = example("memory.write", "memory.search", "skill.read", "history.search")
        before, after, coverage = adapter.convert(pair, empty)
        self.assertFalse(before["memory_file_exists"])
        self.assertTrue(after["memory_file_exists"])
        self.assertNotIn("private preference", str(coverage))
        self.assertEqual(coverage["observed_operations"], 4)
        tools = after["internal_tools"]
        for field in ("memory_write_count", "memory_read_count", "skill_read_count", "session_search_calls"):
            self.assertEqual(tools[field], 1)
        self.assertEqual(tools["memory_calls"], 2)
        self.assertEqual(tools["calls"][0]["args"]["action"], "add")
        self.assertNotIn("memory_injection_count", tools)

    def test_missing_snapshot_and_catalog_do_not_prove_learning(self):
        pair = example("history.observed", "enabled_skills.observed")
        pair["before"]["memory"] = {"status":"unavailable"}
        pair["before"]["enabled_skills"] = {"status":"observed", "items":[{"skill_id":"x"}]}
        a, b, coverage = adapter.convert(pair, empty)
        self.assertEqual((a, b), (empty(), empty()))
        self.assertEqual(coverage["memory"], ["unavailable", "observed"])
        self.assertEqual(coverage["observed_operations"], 0)
        self.assertEqual(adapter.convert(None, empty)[2]["status"], "unavailable")

    def test_duplicate_or_misbound_event_invalidates_window(self):
        for fault in ("duplicate", "session", "cursor"):
            pair = example("memory.write")
            window = pair["window"]
            if fault == "duplicate":
                window["events"] *= 2
            elif fault == "session":
                window["sessionId"] = "other"
            else:
                window["cursor"] = "other"
            self.assertEqual(adapter.convert(pair, empty), (empty(), empty(), {"status":"invalid"}))

    def test_learned_skill_document_is_distinct_from_installed_inventory(self):
        pair = example("skill.create", "skill.update")
        pair["before"]["learned_skills"] = {"status":"observed", "items":[]}
        pair["window"]["after"]["learned_skills"] = {"status":"observed", "items":[{"name":"x","content":"guide"}]}
        a,b,_ = adapter.convert(pair, empty)
        self.assertEqual(a["skill_count"], 0)
        self.assertEqual(b["skill_names"], ["x"])
        self.assertEqual(b["internal_tools"]["skill_manage_calls"], 2)

    def test_failed_search_does_not_count_as_retrieval(self):
        pair = example("memory.search")
        pair["window"]["events"][0]["outcome"] = "failed"
        _, after, coverage = adapter.convert(pair, empty)
        self.assertEqual(after["internal_tools"]["memory_read_count"], 0)
        self.assertEqual(coverage["observed_operations"], 0)
