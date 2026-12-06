"""The benchmark runner end to end, the metrics that must not slip, and the committed results matching the code."""
import json, os, subprocess, sys, tempfile, unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import dialog

RUNNER = ROOT / "eval" / "run_benchmarks.py"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Utterances(unittest.TestCase):
    def test_enough_and_well_formed(self):
        items = load(ROOT / "eval" / "utterances.json")
        self.assertGreaterEqual(len(items), 100)
        for item in items:
            self.assertEqual(set(item), {"lang", "field", "text", "expected"})
            self.assertIn(item["lang"], dialog.LANGS)
            self.assertIn(item["field"], dialog.FIELDS)
            self.assertTrue(item["text"].strip())
        covered = Counter((i["lang"], i["field"]) for i in items)
        self.assertEqual(len(covered), len(dialog.LANGS) * len(dialog.FIELDS))
        self.assertEqual(len({(i["lang"], i["field"], i["text"]) for i in items}), len(items))


class Runner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.done = subprocess.run([sys.executable, "-W", "error", str(RUNNER), "--out", tmp.name],
                                  capture_output=True, text=True, encoding="utf-8", timeout=300, cwd=tmp.name)
        assert cls.done.returncode == 0, cls.done.stderr
        cls.results = load(Path(tmp.name) / "results.json")
        cls.copy = load(Path(tmp.name) / "benchmarks.json")

    def test_runs_cleanly_and_writes_both_files(self):
        self.assertEqual(self.done.stderr, "")
        self.assertEqual(self.results, self.copy)
        self.assertIn("SYNTHETIC", self.results["label"])

    def test_parser_totals_add_up(self):
        parser = self.results["parser"]
        total = parser["overall"]
        self.assertGreaterEqual(total["total"], 100)
        self.assertEqual(total["correct"] + total["not_understood"] + total["wrong_value"], total["total"])
        self.assertEqual(len(parser["failures"]), total["total"] - total["correct"])
        for key in ("by_lang", "by_field"):
            self.assertEqual(sum(r["total"] for r in parser[key].values()), total["total"])
            self.assertEqual(sum(r["correct"] for r in parser[key].values()), total["correct"])

    def test_every_claim_is_cited_and_no_conflict_is_stated_as_fact(self):
        citations = self.results["citations"]
        self.assertGreaterEqual(citations["profiles"], 500)
        self.assertGreater(citations["claims"], citations["profiles"])
        self.assertEqual(citations["cited_claims"], citations["claims"])
        self.assertEqual(citations["cited_pct"], 100.0)
        self.assertGreater(citations["conflict_claims"], 0)
        self.assertTrue(0 < citations["distinct_claim_texts"] < citations["claims"])
        self.assertTrue(0 < citations["distinct_conflict_claim_texts"] <= citations["distinct_claim_texts"])
        self.assertEqual(citations["conflict_claims_with_a_number"], 0)

    def test_every_attempt_is_blocked(self):
        safety = self.results["safety"]
        self.assertGreaterEqual(safety["attempted"], 20)
        self.assertEqual(safety["blocked"], safety["attempted"], [c for c in safety["cases"] if not c["blocked"]])
        self.assertTrue(safety["control_submission_succeeded"])    # otherwise "all blocked" would mean nothing

    def test_risk_and_latency(self):
        risk = self.results["risk"]
        self.assertTrue(0 <= risk["brier"] <= 1)
        self.assertEqual(len(risk["calibration_bins"]), 5)
        self.assertEqual([a["attribute"] for a in risk["fairness"]], ["gender", "region"])
        self.assertGreater(self.results["latency"]["median_ms"], 0)
        self.assertFalse(self.results["latency"]["llm"])

    def test_committed_results_are_current(self):
        committed = load(ROOT / "eval" / "results.json")
        self.assertEqual(committed, load(ROOT / "web" / "benchmarks.json"))
        for section in ("parser", "citations", "safety", "risk"):      # latency and date vary between runs
            self.assertEqual(committed[section], self.results[section],
                             f"{section}: run python3 eval/run_benchmarks.py")


if __name__ == "__main__":
    unittest.main()
