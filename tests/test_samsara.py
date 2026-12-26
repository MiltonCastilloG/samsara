"""Minimal offline tests for Samsara and Karma parsing/reporting."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import karma
import samsara


def write_jsonl(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")


class SamsaraTests(unittest.TestCase):
    def test_read_stream_metrics_and_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "stream.jsonl")
            write_jsonl(stream, [
                {"type": "assistant", "message": {"content": [
                    {"type": "text", "text": "Checking files"},
                    {"type": "tool_use", "id": "t1", "name": "Agent", "input": {"description": "worker"}},
                ]}},
                {"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [
                    {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "false"}},
                ]}},
                {"type": "user", "parent_tool_use_id": "t1", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "boom"},
                ]}},
                {"type": "result", "is_error": False, "total_cost_usd": 1.234,
                 "modelUsage": {
                     "a": {"inputTokens": 1, "cacheReadInputTokens": 1000, "cacheCreationInputTokens": 200,
                           "outputTokens": 100},
                     "b": {"inputTokens": 2, "cacheReadInputTokens": 3000, "cacheCreationInputTokens": 400,
                           "outputTokens": 50}}},
            ])
            metrics, trace = samsara.read_stream(stream)
            self.assertEqual(metrics, {
                "cost_usd": 1.23, "input_tokens": 3, "cache_read_tokens": 4000, "cache_write_tokens": 600,
                "output_tokens": 150, "subagents": 1, "tool_calls": 2, "tool_errors": 1,
            })
            self.assertIn("main: TEXT Checking files", trace)
            self.assertIn("worker: Bash", trace)
            self.assertIn("worker: ERROR boom", trace)

    def test_failure_output(self):
        self.assertIn("No output", samsara.failure_output("   \n"))
        vitest = "noise\n  ✓ ok\n  × bad\nmore noise"
        self.assertEqual(samsara.failure_output(vitest), "  ✓ ok\n  × bad")
        no_fail_marks = "\n".join(f"line {i}" for i in range(60))
        self.assertEqual(len(samsara.failure_output(no_fail_marks).splitlines()), 50)

    def test_expand_repo_missing_var(self):
        self.assertEqual(samsara.expand_repo("$APP/repo", {"APP": "/tmp"}, "demo"), "/tmp/repo")
        with self.assertRaises(SystemExit) as ctx:
            samsara.expand_repo("$MISSING_REPO", {}, "demo")
        self.assertIn("MISSING_REPO", str(ctx.exception))

    def test_write_report_and_read_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            checks = "$ pytest\nexit 0\n"
            samsara.write_report(out, "c/a--1", {"seconds": 10, "checks": "1/1"}, checks)
            self.assertEqual(samsara.read_checks(out), checks)
            self.assertNotIn("## Code", (out / "report.md").read_text())

            samsara.write_report(out, "c/a--1", {"seconds": 10}, checks, judge_error="timeout")
            self.assertIn("Judge failed: timeout", (out / "report.md").read_text())
            self.assertEqual(samsara.read_checks(out), checks)

            verdict = {"summary": "Looks good.", "failed": ["fit: one"], "findings": ["minor: x"]}
            samsara.write_report(out, "c/a--1", {"seconds": 10, "fit": 4}, checks, verdict=verdict)
            report = (out / "report.md").read_text()
            self.assertIn("Looks good.", report)
            self.assertIn("- no to fit: one", report)
            self.assertEqual(samsara.read_checks(out), checks)

    def test_rejudge_and_list_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "repo")
            runs = Path(tmp, "runs")
            case_dir = root / "cases" / "demo"
            case_dir.mkdir(parents=True)
            (case_dir / "case.json").write_text(json.dumps({"repo": "/r", "base_commit": "abc"}))
            (case_dir / "task.md").write_text("Do X")
            run_dir = runs / "demo" / "direct--20261224-120000"
            run_dir.mkdir(parents=True)
            (run_dir / "diff.patch").write_text("diff --git a/a b/a\n")
            samsara.write_report(run_dir, "demo/direct--20261224-120000",
                                 {"seconds": 65, "cost_usd": 0.5, "checks": "1/1"}, "$ ok\nexit 0\n")

            fake_verdict = {"scores": {"correctness": 5, "tests": 4, "fit": 5, "clarity": 5},
                            "failed": [], "findings": [], "summary": "Clean."}
            with mock.patch.object(samsara, "ROOT", root), mock.patch.object(samsara, "RUNS", runs):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    samsara.list_all("demo")
                self.assertIn("1m05s", buf.getvalue())
                self.assertIn("$0.50", buf.getvalue())

                with mock.patch.object(samsara, "judge_code", return_value=fake_verdict), \
                     contextlib.redirect_stdout(io.StringIO()):
                    samsara.rejudge("demo/direct--20261224-120000", "opus")
                saved = json.loads((run_dir / "run.json").read_text())
                self.assertEqual(saved["correctness"], 5)
                self.assertEqual(saved["judge"], samsara.JUDGES["opus"])
                self.assertIn("Clean.", (run_dir / "report.md").read_text())

                with self.assertRaises(SystemExit):
                    samsara.rejudge("demo/missing", "opus")
                with self.assertRaises(SystemExit):
                    samsara.list_all("no-such-case")


class KarmaTests(unittest.TestCase):
    def test_messages_and_dedup(self):
        entries = [
            {"type": "user", "timestamp": "2026-12-24T10:00:00+00:00",
             "message": {"content": "Fix bug<system-reminder>ignore</system-reminder>"}},
            {"type": "attachment", "timestamp": "2026-12-24T10:00:01+00:00",
             "attachment": {"type": "queued_command", "origin": {"kind": "human"}, "prompt": "Fix bug"}},
            {"type": "user", "timestamp": "2026-12-24T10:01:00+00:00", "isMeta": True,
             "message": {"content": "meta"}},
        ]
        msgs = karma.messages(entries)
        self.assertEqual(len(msgs), 1)
        self.assertIn("Fix bug", msgs[0])
        self.assertNotIn("system-reminder", msgs[0])

    def test_numbers_and_add_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "s1.jsonl")
            entries = [
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "is_error": True}]}},
                {"type": "cost-state", "totalCostUSD": 2.5, "totalAPIDuration": 4000, "totalToolDuration": 1000,
                 "modelUsage": {"sonnet": {"inputTokens": 5, "cacheReadInputTokens": 9000,
                                           "cacheCreationInputTokens": 700, "outputTokens": 300, "costUSD": 2.5}}},
            ]
            nums = karma.numbers(path, entries)
            self.assertEqual(nums["cost_usd"], 2.5)
            self.assertEqual(nums["working_seconds"], 5.0)
            self.assertEqual(nums["tool_calls"], 1)
            self.assertEqual(nums["tool_errors"], 1)
            delta = karma.add_up({"s1": nums}, {"s1": {**nums, "cost_usd": 1.0, "cost of sonnet": 1.0}})
            self.assertEqual(delta["cost_usd"], 1.5)
            self.assertEqual(delta["cost of sonnet"], 1.5)

            self.assertEqual(nums["cache_read_tokens"], 9000)
            delta = karma.add_up({"s1": nums}, {"s1": {**nums, "cache_read_tokens": 4000}})
            self.assertEqual(delta["cache_read_tokens"], 5000)
            # A record from before these counts existed: no number beats a wrong one.
            old = {name: value for name, value in nums.items() if name != "cache_read_tokens"}
            self.assertNotIn("cache_read_tokens", karma.add_up({"s1": nums}, {"s1": old}))
            self.assertEqual(karma.add_up({"s2": nums}, {"s1": old})["cache_read_tokens"], 9000)


if __name__ == "__main__":
    unittest.main()
