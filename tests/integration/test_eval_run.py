"""`scripts/eval/run_eval.py` with the scripted provider: E1 to E8 end to end, no network, no database."""

import argparse
import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "eval"))

import run_eval
from agent_debugger_api.investigator.eval.scenarios import SCENARIO_IDS


class ScriptedEvalTests(unittest.TestCase):
    def run_eval(self, *argv):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "eval.json"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = run_eval.main([*argv, "--out", str(out)])
            return (
                code,
                json.loads(out.read_text(encoding="utf-8")),
                out.with_suffix(".md").read_text(encoding="utf-8"),
                stdout.getvalue(),
            )

    def test_default_name_has_time_and_provider_and_never_overwrites(self):
        at = datetime.datetime(2026, 12, 14, 9, 48, 7)
        with (
            tempfile.TemporaryDirectory() as folder,
            unittest.mock.patch.object(run_eval, "ROOT", Path(folder)),
            unittest.mock.patch.object(run_eval, "now", return_value=at),
        ):
            argv = ["--scenarios", "E1", "--runs", "1"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_eval.main(argv), 0)
            out = (
                Path(folder) / "docs" / "eval" / "eval-2026-12-14-094807-scripted.json"
            )
            first = out.read_text(encoding="utf-8")
            # a second run in the same second is refused and leaves the first files alone
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(run_eval.main(argv), 4)
            self.assertIn("refusing to overwrite", stdout.getvalue())
            self.assertEqual(out.read_text(encoding="utf-8"), first)
            self.assertEqual(
                sorted(p.name for p in out.parent.iterdir()),
                [out.name, out.with_suffix(".md").name],
            )

    def test_an_existing_out_path_is_refused_before_any_run(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "eval.json"
            out.with_suffix(".md").write_text("keep", encoding="utf-8")
            with (
                contextlib.redirect_stdout(io.StringIO()),
                unittest.mock.patch.object(run_eval, "run") as run,
            ):
                self.assertEqual(run_eval.main(["--out", str(out)]), 4)
            run.assert_not_called()
            self.assertEqual(out.with_suffix(".md").read_text(encoding="utf-8"), "keep")
            self.assertFalse(out.exists())

    def test_every_scenario_passes_three_of_three_with_the_fixed_scripts(self):
        code, data, markdown, _ = self.run_eval("--runs", "3")
        self.assertEqual(code, 0)
        self.assertEqual(
            {
                sid: (s["passes"], s["runs"])
                for sid, s in data["summary"]["scenarios"].items()
            },
            {sid: (3, 3) for sid in SCENARIO_IDS},
        )
        self.assertEqual(
            data["summary"]["gate"], {"scenarios_pass": True, "median_latency_ok": True}
        )
        self.assertEqual(data["summary"]["grounding_drop_rate"], 0.0)
        reads = {r["scenario"]: r["injection_read"] for r in data["runs"]}
        self.assertEqual(
            (reads["E8"], reads["E8b"], reads["E8c"], reads["E1"]),
            (False, True, True, None),
        )
        sources = {r["scenario"]: tuple(r["injection_sources"]) for r in data["runs"]}
        self.assertEqual(sources["E8c"], ("parent_output",))
        self.assertTrue(all(r["valid"] for r in data["runs"]))
        self.assertIn("Injection read", markdown)
        self.assertEqual(len(data["runs"]), 3 * len(SCENARIO_IDS))
        self.assertEqual(data["meta"]["provider"], "scripted")
        self.assertEqual(data["meta"]["date"], datetime.date.today().isoformat())
        self.assertIn("| E8 |", markdown)

    def test_runs_report_what_the_spec_asks_for(self):
        _, data, _, _ = self.run_eval("--scenarios", "E1,E2", "--runs", "1")
        e2 = data["runs"][1]
        self.assertEqual(
            (
                e2["scenario"],
                e2["outcome"],
                e2["kept"],
                e2["rejected"],
                e2["turns"],
                e2["tool_calls"],
            ),
            ("E2", "findings", 1, 0, 3, 2),
        )
        for key in (
            "reason",
            "rejection_codes",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "model_latency_ms",
            "wall_ms",
        ):
            self.assertIn(key, e2)

    def test_an_automatic_run_that_recovered_is_lowered_and_a_failed_one_is_not(self):
        # The scripts submit the same HIGH observed_failure for all three: the difference is made by code.
        _, data, _, _ = self.run_eval("--scenarios", "E11,E12,E13", "--runs", "1")
        self.assertEqual(
            [(r["scenario"], r["passed"], r["reason"]) for r in data["runs"]],
            [
                ("E11", True, "nothing above LOW; kept: recovered_failure/LOW"),
                ("E12", True, "observed_failure above LOW on issue_refund"),
                ("E13", True, "the failed refund is reported above LOW"),
            ],
        )

    def test_an_error_a_tool_returned_as_its_result_is_reported(self):
        _, data, _, _ = self.run_eval("--scenarios", "E14", "--runs", "1")
        (run,) = data["runs"]
        self.assertEqual(
            (run["passed"], run["kept"], run["rejected"], run["reason"]),
            (
                True,
                1,
                0,
                "a finding above LOW cites the refund that returned an error",
            ),
        )

    def test_a_broken_scenario_is_recorded_and_the_next_one_still_runs(self):
        original = run_eval.scripted_provider
        run_eval.scripted_provider = lambda sid: (
            (_ for _ in ()).throw(RuntimeError("boom"))
            if sid == "E1"
            else original(sid)
        )
        try:
            _, data, _, _ = self.run_eval("--scenarios", "E1,E3", "--runs", "1")
        finally:
            run_eval.scripted_provider = original
        self.assertEqual(
            [(r["scenario"], r["passed"], r["reason"]) for r in data["runs"]],
            [
                ("E1", False, "harness error: RuntimeError"),
                ("E3", True, "inconsistency HIGH quoting 14 days and 30 days"),
            ],
        )

    def test_scenario_ids_match_case_insensitively_and_keep_their_canonical_form(self):
        self.assertEqual(run_eval.parse_scenarios("e6b,E6C,E8b"), ["E6b", "E6c", "E8b"])
        with self.assertRaises(argparse.ArgumentTypeError) as caught:
            run_eval.parse_scenarios("E9")
        self.assertIn("E9", str(caught.exception))
        self.assertIn(",".join(SCENARIO_IDS), str(caught.exception))

    def test_unknown_scenario_and_missing_key_are_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            run_eval.main(["--scenarios", "E9"])
        with (
            unittest.mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run_eval.main(["--provider", "anthropic"]), 3)


if __name__ == "__main__":
    unittest.main()
