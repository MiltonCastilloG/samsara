"""Minimal offline tests for Samsara and Karma parsing/reporting."""
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

from common import paths, streams
from harness import arms as harness_arms, checks as harness_checks, configs, freezes, reports, workflow
from judges import ask, code as code_judge
from recorder import agy as agy_recorder, claude as claude_recorder, commands as karma_commands


def write_jsonl(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")


class SamsaraTests(unittest.TestCase):
    def test_cli_entrypoints_help(self):
        for script in ("samsara.py", "karma.py", "golden.py"):
            done = subprocess.run([sys.executable, str(SRC / script), "--help"],
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(done.returncode, 0, f"{script} --help failed: {done.stderr}")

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
            metrics, trace = streams.read_stream(stream)
            self.assertEqual(metrics, {
                "cost_usd": 1.23, "input_tokens": 3, "cache_read_tokens": 4000, "cache_write_tokens": 600,
                "output_tokens": 150, "subagents": 1, "tool_calls": 2, "tool_errors": 1,
            })
            self.assertIn("main: TEXT Checking files", trace)
            self.assertIn("worker: Bash", trace)
            self.assertIn("worker: ERROR boom", trace)

    def test_failure_output(self):
        self.assertIn("No output", harness_checks.failure_output("   \n"))
        vitest = "noise\n  ✓ ok\n  × bad\nmore noise"
        self.assertEqual(harness_checks.failure_output(vitest), "  ✓ ok\n  × bad")
        no_fail_marks = "\n".join(f"line {i}" for i in range(60))
        self.assertEqual(len(harness_checks.failure_output(no_fail_marks).splitlines()), 50)

    def test_red_failure_output_and_read_red_checks(self):
        self.assertIn("No output", harness_checks.red_failure_output("  \n"))
        vitest_with_dom = "\n".join([
            "$ vitest run",
            "  × S1: renders sort",
            "⎯⎯⎯ Failed Tests 1 ⎯⎯⎯",
            " FAIL  tests/sort.test.tsx > S1: renders sort",
            "TestingLibraryElementError: Unable to find role \"group\"",
            "",
            "Here are the accessible roles:",
            "  \x1b[36m<main>\x1b[39m",
            "    <div>huge dom</div>",
            "  \x1b[36m</main>\x1b[39m",
            " ❯ tests/sort.test.tsx:12:5",
            "Test Files  1 failed (1)",
        ])
        out = harness_checks.red_failure_output(vitest_with_dom)
        self.assertIn("TestingLibraryElementError", out)
        self.assertIn("[DOM dump omitted]", out)
        self.assertNotIn("huge dom", out)
        self.assertIn("❯ tests/sort.test.tsx:12:5", out)
        self.assertIn("Test Files  1 failed (1)", out)

        node_test = "▶ suite\n  ✖ fails contract\n    AssertionError: expected 1 to be 2\n"
        self.assertIn("AssertionError: expected 1 to be 2", harness_checks.red_failure_output(node_test))

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "checks.txt").write_text(
                f"$ pnpm test:all\nexit 1\n{vitest_with_dom}\n"
                "$ pnpm typecheck\nexit 2\nui/src/a.test.ts(5,3): error TS2339: Property 'sort' does not exist\n"
                "$ pnpm check\nexit 0\nall good\n"
            )
            extracted = harness_checks.read_red_checks(run_dir)
            self.assertIn("$ pnpm test:all\nexit 1\n", extracted)
            self.assertIn("TestingLibraryElementError", extracted)
            self.assertNotIn("huge dom", extracted)
            self.assertIn("$ pnpm typecheck\nexit 2\n", extracted)
            self.assertIn("TS2339", extracted)
            self.assertIn("$ pnpm check\nexit 0\n", extracted)
            self.assertNotIn("all good", extracted)

    def test_expand_repo_missing_var(self):
        self.assertEqual(paths.expand_repo("$APP/repo", {"APP": "/tmp"}, "demo"), "/tmp/repo")
        with self.assertRaises(SystemExit) as ctx:
            paths.expand_repo("$MISSING_REPO", {}, "demo")
        self.assertIn("MISSING_REPO", str(ctx.exception))

    def test_write_report_and_read_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            checks = "$ pytest\nexit 0\n"
            reports.write_report(out, "c/a--1", {"seconds": 10, "checks": "1/1"}, checks)
            self.assertEqual(harness_checks.read_checks(out), checks)
            self.assertNotIn("## Code", (out / "report.md").read_text())

            reports.write_report(out, "c/a--1", {"seconds": 10}, checks, judge_error="timeout")
            self.assertIn("Judge failed: timeout", (out / "report.md").read_text())
            self.assertEqual(harness_checks.read_checks(out), checks)

            verdict = {"summary": "Looks good.", "failed": ["fit: one"], "findings": ["minor: x"]}
            reports.write_report(out, "c/a--1", {"seconds": 10, "fit": 4}, checks, verdict=verdict)
            report = (out / "report.md").read_text()
            self.assertIn("Looks good.", report)
            self.assertIn("- no to fit: one", report)
            self.assertEqual(harness_checks.read_checks(out), checks)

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
            reports.write_report(run_dir, "demo/direct--20261224-120000",
                                 {"seconds": 65, "cost_usd": 0.5, "checks": "1/1"}, "$ ok\nexit 0\n")

            fake_verdict = {"scores": {"correctness": 5, "tests": 4, "fit": 5, "clarity": 5},
                            "failed": [], "findings": [], "summary": "Clean."}
            with mock.patch.multiple(paths, ROOT=root, RUNS=runs):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    reports.list_all("demo")
                self.assertIn("1m05s", buf.getvalue())
                self.assertIn("$0.50", buf.getvalue())

                with mock.patch.object(code_judge, "judge_code", return_value=fake_verdict), \
                     contextlib.redirect_stdout(io.StringIO()):
                    workflow.rejudge("demo/direct--20261224-120000", "opus")
                saved = json.loads((run_dir / "run.json").read_text())
                self.assertEqual(saved["correctness"], 5)
                self.assertEqual(saved["judge"], ask.JUDGES["opus"][1])
                self.assertIn("Clean.", (run_dir / "report.md").read_text())

                with self.assertRaises(SystemExit):
                    workflow.rejudge("demo/missing", "opus")
                with self.assertRaises(SystemExit):
                    reports.list_all("no-such-case")

    def test_read_agy_stream_metrics_and_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "stream.jsonl")
            write_jsonl(stream, [
                {"event": "init", "conversation_id": "c1", "init": {"model": "gemini-4-neon-medium"}},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "hi"}},
                {"event": "step_update", "step_update": {"step_type": "agent_response", "state": "DONE", "text_delta": "All set"}},
                {"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "run_command",
                                                         "tool_info": {"name": "run_command", "parameters": {"CommandLine": "ls"}}}},
                {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "run_command",
                                                         "tool_info": {"name": "run_command", "parameters": {"CommandLine": "ls"},
                                                                       "error": "boom"}}},
                {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "invoke_subagent",
                                                         "tool_info": {"name": "invoke_subagent", "parameters": {"Role": "Tester"}}}},
                {"event": "result", "result": {"status": "SUCCESS", "usage": {
                    "input_tokens": 1200, "cache_read_tokens": 800, "output_tokens": 90, "thinking_tokens": 40,
                }}},
            ])
            metrics, trace = streams.read_stream(stream)
            self.assertEqual(metrics, {
                "input_tokens": 1200, "cache_read_tokens": 800, "output_tokens": 90, "thinking_tokens": 40,
                "subagents": 1, "tool_calls": 2, "tool_errors": 1,
            })
            self.assertIn("main: TEXT All set", trace)
            self.assertIn("main: run_command", trace)
            self.assertIn("main: ERROR boom", trace)
            self.assertEqual(streams.stream_model(stream), "gemini-4-neon-medium")

            write_jsonl(stream, [{"event": "init"}, {"event": "result", "result": {"status": "ERROR"}}])
            with self.assertRaises(SystemExit):
                streams.read_stream(stream)

    def test_agy_subagent_numbers_dedup_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub_log = Path(tmp, "sub.jsonl")
            write_jsonl(sub_log, [
                {"type": "PLANNER_RESPONSE", "input_tokens": 10, "cache_read_tokens": 20, "output_tokens": 5,
                 "tool_calls": [{"name": "read_file", "args": {}}]},
            ])
            stream = Path(tmp, "stream.jsonl")
            sub_uri = f"file://{sub_log}"
            missing_uri = f"file://{Path(tmp, 'missing.jsonl')}"
            write_jsonl(stream, [
                {"event": "step_update", "step_update": {
                    "state": "DONE", "step_type": "subagent",
                    "subagent_info": {"subagents": [{"log_uri": sub_uri}, {"log_uri": sub_uri}, {"log_uri": missing_uri}]},
                }},
            ])
            self.assertEqual(streams.agy_subagent_numbers([stream]), {
                "input_tokens": 10, "cache_read_tokens": 20, "output_tokens": 5, "tool_calls": 1, "tool_errors": 0,
            })

    def test_declarative_arm_and_judge_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            skills_src = Path(tmp, "my-skills")
            (skills_src / "demo").mkdir(parents=True)
            (skills_src / "demo" / "SKILL.md").write_text("hello")
            clone = Path(tmp, "clone")
            clone.mkdir()
            arm = configs.ArmConfig(skills="$WORKSPACE/my-skills", prompt_prefix="Use demo.")

            harness_arms.install_skills(arm, "agy", clone, {"WORKSPACE": tmp})
            self.assertTrue((clone / ".agents/skills/demo/SKILL.md").exists())
            harness_arms.install_skills(arm, "claude", clone, {"WORKSPACE": tmp})
            self.assertTrue((clone / ".claude/skills/demo/SKILL.md").exists())

            prompt_dir = Path(tmp, "prompt")
            prompt_dir.mkdir()
            agy_cmd = harness_arms.build_agent_cmd(arm, "agy", "gemini-4-neon-medium", "Do X", prompt_dir)
            self.assertEqual(agy_cmd[0], "agy")
            self.assertIn("--add-dir", agy_cmd)
            self.assertIn("gemini-4-neon-medium", agy_cmd)
            self.assertEqual((prompt_dir / "task.md").read_text(), "Use demo.\n\nDo X")

            claude_cmd = harness_arms.build_agent_cmd(arm, "claude", None, "Do X")
            self.assertEqual(claude_cmd[0], "claude")
            self.assertIn("Use demo.\n\nDo X", claude_cmd)

            fake_stdout = json.dumps({"structured_output": {
                "findings": [], "checks": {"fit": {"right_layer": True, "reuses_helpers": True,
                                                   "only_needed_edits": True, "follows_conventions": True},
                                           "clarity": {"one_job": True, "no_repetition": True,
                                                       "no_extras": True, "flat": True}},
                "scores": {"correctness": 5, "tests": 5}, "summary": "Good",
            }})
            fake_done = mock.Mock(returncode=0, stdout=fake_stdout, stderr="")
            with mock.patch.object(ask.subprocess, "run", return_value=fake_done) as run_mock:
                code_judge.judge("neon", "code.md", "diff")
                self.assertEqual(run_mock.call_args.args[0][0], "agy")
                self.assertIn(ask.JUDGES["neon"][1], run_mock.call_args.args[0])

    def test_config_loaders_validate_keys_and_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_case = Path(tmp, "case.json")
            bad_case.write_text(json.dumps({"repo": "/r", "base_commit": "abc", "check": ["pytest"]}))
            with self.assertRaisesRegex(SystemExit, "unknown key.*check"):
                configs.load_case(bad_case)

            bad_case.write_text(json.dumps({"repo": "/r"}))
            with self.assertRaisesRegex(SystemExit, "base_commit"):
                configs.load_case(bad_case)

            bad_arm = Path(tmp, "arm.json")
            bad_arm.write_text(json.dumps({"agent": "unknown"}))
            with self.assertRaisesRegex(SystemExit, "agent"):
                configs.load_arm(bad_arm)

            bad_arm.write_text(json.dumps({"steps": [{"name": "plan", "promp": "x"}]}))
            with self.assertRaisesRegex(SystemExit, "unknown key.*promp"):
                configs.load_arm(bad_arm)


PLAN_VERDICTS = [
    {"gaps": {"gap_1": {"quote": "Which color?", "status": "asked"}, "gap_2": {"quote": "", "status": "missed"}},
     "unnecessary_questions": []},
    {"plan_shown": True, "gaps": {"gap_1": {"note": "red", "followed": True},
                                  "gap_2": {"note": "no size", "followed": False}},
     "failures": {"failed_load": {"note": "says nothing", "status": "missing"},
                  "failed_save": {"note": "says so", "status": "covered"},
                  "corrupt_data": {"note": "stores nothing", "status": "not_applicable"}},
     "misses": ["no tests"], "summary": "Thin."},
]
CODE_VERDICT = {"scores": {"correctness": 5, "tests": 4, "fit": 5, "clarity": 5},
                "failed": [], "findings": [], "summary": "Clean."}
RED_VERDICT = {
    "findings": ["moderate: tests/a.test.ts:10 misses empty state"],
    "checks": {
        "tests_only": True,
        "right_failure": True,
        "updates_broken_tests": True,
        "behavior_focused": True,
        "isolated": False,
    },
    "misses": ["Empty state behavior"],
    "summary": "Tests fail on the right contract but call cleanup mid-test.",
}


class StepTests(unittest.TestCase):
    """Whole runs of an arm with steps, with tests/fake_claude.py as the agent."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="samsara tests ")  # with spaces, as a real path can have
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        source, root = self.tmp / "source", self.tmp / "repo"
        self.case, self.skills = root / "cases" / "demo", self.tmp / "skills"
        for path in (source, self.case, root / "arms", self.skills, self.tmp / "runs"):
            path.mkdir(parents=True)
        who = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "t"), ("EMAIL", "t@t"))}
        for patch in (mock.patch.dict("os.environ", {**who, "FAKE_HOME": str(self.tmp), "AGY_HOME": str(self.tmp / "agy"),
                                                      "SKILLS": str(self.skills)}),
                      mock.patch.multiple(paths, ROOT=root, RUNS=self.tmp / "runs",
                                          CLONES=self.tmp / "clones", FREEZES=self.tmp / "freezes"),
                      mock.patch.multiple(harness_arms, claude_version=lambda: "1", agy_version=lambda: "1.6.7"),
                      contextlib.redirect_stdout(io.StringIO())):
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)
        paths.git(source, "init", "-q")
        paths.git(source, "commit", "-q", "--allow-empty", "-m", "x")
        self.settings = {"repo": str(source), "base_commit": paths.git(source, "rev-parse", "HEAD").strip(),
                         "checks": ["test -e green.txt"]}
        (self.case / "case.json").write_text(json.dumps(self.settings))
        (self.case / "task.md").write_text("Paint it for $5")
        (self.skills / "flow.md").write_text("old skill")
        (self.skills / "gone.md").write_text("only in the old version")
        fake = Path(__file__).resolve().parent / "fake_claude.py"
        (root / "arms" / "flow.json").write_text(json.dumps({
            "setup": 'mkdir -p .claude/skills && cp "$SKILLS"/* .claude/skills/',
            "run_cmd": f'"{sys.executable}" "{fake}" "$PROMPT" "$@"',
            "steps": [{"name": "plan", "judge": "plan", "prompt": "Use flow.\n\n$TASK"},
                      {"name": "red", "judge": "none", "prompt": "Use flow.\n\n$TASK\n\n# Settled plan\n\n$PLAN"},
                      *({"name": name, "starts": f"flow-{name}"} for name in ("green", "refactor", "review"))]}))

    def run_flow(self, when, arm="flow", **options):
        """Run the arm. Return (run folder, run.json)."""
        with mock.patch.object(workflow.time, "strftime", return_value=when), \
             mock.patch.object(code_judge, "judge_code", return_value=CODE_VERDICT):
            workflow.run("demo", arm, "opus", **options)
        out = self.tmp / "runs" / "demo" / f"{arm}--{when}"
        return out, json.loads((out / "run.json").read_text())

    def messages(self):
        return [json.loads(line)[0] for line in (self.tmp / "calls.jsonl").read_text().splitlines()]

    def test_full_run_then_each_step_from_its_freeze(self):
        full, numbers = self.run_flow("full")
        self.assertEqual((numbers["checks"], numbers["cost_usd"], numbers["correctness"]), ("1/1", 5, 5))
        self.assertNotIn("steps", numbers)
        self.assertNotIn("skill", "".join(line for line in (full / "diff.patch").read_text().splitlines()
                                          if line.startswith("diff")))
        self.assertIn("THE PLAN", (full / "plan.md").read_text())
        with self.assertRaises(SystemExit):  # not accepted yet
            self.run_flow("early", first="green")
        freezes.accept_freeze("demo/flow--full")
        self.assertFalse((full / "freezes").exists())

        # A new version of the workflow, which also dropped a file.
        (self.skills / "flow.md").write_text("new skill")
        (self.skills / "gone.md").unlink()

        out, numbers = self.run_flow("green", first="green", last="green")
        diff = (out / "diff.patch").read_text()
        self.assertEqual(self.messages()[-1], "Continue.")
        self.assertIn("red.txt", diff)  # what was done before the freeze
        self.assertIn("+new skill", diff)
        self.assertNotIn("old skill", diff)
        self.assertNotIn("refactor.txt", diff)
        self.assertNotIn(".claude", diff)
        # Only the cost since the freeze, and the refused call to refactor doesn't count.
        self.assertEqual((numbers["steps"], numbers["freeze"], numbers["subagents"], numbers["tool_errors"]),
                         ("green", "flow--full", 1, 0))
        self.assertEqual(numbers["cost_usd"], 2)
        self.assertFalse((self.tmp / "clones" / "full").exists())

        out, numbers = self.run_flow("end", first="3")
        self.assertEqual(numbers["steps"], "refactor to review")
        self.assertIn("+old skill", (out / "diff.patch").read_text())  # green's work, from the freeze
        self.assertFalse((out / "freezes").exists())

        out, numbers = self.run_flow("red", first="red", last="red")
        self.assertIn("THE PLAN", self.messages()[-1])
        self.assertIn("for $5", self.messages()[-1])
        self.assertEqual((numbers["mode"], numbers["checks"]), ("none", "0/1"))
        self.assertNotIn("correctness", numbers)
        with self.assertRaises(SystemExit):
            workflow.rejudge(str(out), "opus")

        table = io.StringIO()
        with contextlib.redirect_stdout(table):
            reports.list_all("demo")
            reports.list_all()
        self.assertIn("refactor to review", table.getvalue())
        self.assertIn("freeze: demo/flow--full", table.getvalue())

        self.run_flow("full2")
        freezes.accept_freeze("demo/flow--full2")
        self.assertEqual(json.loads((self.tmp / "freezes/demo/freeze.json").read_text())["run"], "demo/flow--full2")
        (self.case / "task.md").write_text("Something else")
        with self.assertRaises(SystemExit):  # the freeze is for the old task
            self.run_flow("stale", first="green")

    def test_refusals(self):
        self.run_flow("full")
        freezes.accept_freeze("demo/flow--full")
        for steps in ({"first": "review", "last": "green"}, {"first": "blue"}):
            with self.assertRaises(SystemExit):
                self.run_flow("no", **steps)
        for run in ("demo/flow--full", "demo/missing"):  # already accepted, not a run
            with self.assertRaises(SystemExit):
                freezes.accept_freeze(run)
        (self.tmp / "clones" / "full").mkdir(parents=True)  # another run uses this freeze
        with self.assertRaises(SystemExit):
            self.run_flow("busy", first="green")
        self.assertTrue((self.tmp / "clones" / "full").exists())

    def test_steps_in_an_arm_without_run_cmd(self):
        arms, skills = self.case.parent.parent / "arms", self.tmp / "skills"
        arm = json.loads((arms / "flow.json").read_text())
        declared = {"skills": str(skills), "steps": arm["steps"]}
        (arms / "declared.json").write_text(json.dumps(declared))
        # Put the fake agent where Claude Code would be.
        (self.tmp / "bin").mkdir()
        program = self.tmp / "bin" / "claude"
        program.write_text(f"""#!/bin/sh
shift
message=$1
shift
for settings; do [ "$last" = --settings ] && hooks=$settings; [ "$last" = --resume ] && session=$settings; last=$settings; done
exec "{sys.executable}" "{Path(__file__).resolve().parent / 'fake_claude.py'}" "$message" --settings "$hooks" ${{session:+--resume $session}}
""")
        program.chmod(0o755)
        with mock.patch.dict("os.environ", {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"}):
            out, numbers = self.run_flow("full", "declared", model="some-model")
            self.assertEqual((numbers["agent"], numbers["model"], numbers["checks"]), ("claude", "some-model", "1/1"))
            self.assertNotIn(".claude", (out / "diff.patch").read_text())
            freezes.accept_freeze("demo/declared--full")
            (skills / "flow.md").write_text("new skill")
            out, numbers = self.run_flow("green", "declared", first="green", last="green")
            self.assertEqual((numbers["steps"], numbers["cost_usd"]), ("green", 2))
            self.assertIn("+new skill", (out / "diff.patch").read_text())
            # A freeze made by Claude Code is refused when resuming with agy, except for red (which only uses plan.md).
            with self.assertRaisesRegex(SystemExit, "frozen with claude, not agy"):
                self.run_flow("wrong-agent", "declared", agent="agy", first="green", last="green")
            (arms / "declared.json").write_text(json.dumps({**declared, "prompt_prefix": "Use flow."}))
            with self.assertRaisesRegex(SystemExit, "prompt_prefix"):
                self.run_flow("prefix", "declared")
        with self.assertRaisesRegex(SystemExit, "cannot take --agent"):
            self.run_flow("fixed", agent="claude")

    def test_antigravity_steps_freeze_resume_stop(self):
        arms, skills = self.case.parent.parent / "arms", self.tmp / "skills"
        arm = json.loads((arms / "flow.json").read_text())
        (arms / "agy-flow.json").write_text(json.dumps({"agent": "agy", "skills": str(skills), "steps": arm["steps"]}))
        (self.tmp / "bin").mkdir()
        program = self.tmp / "bin" / "agy"
        program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve().parent / "fake_agy.py"}" "$@"\n')
        program.chmod(0o755)
        with mock.patch.dict("os.environ", {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"}):
            (self.case / "case.json").write_text(json.dumps({**self.settings, "checks": ["test -e green.txt -a ! -e .agents/hooks.json"]}))
            full, numbers = self.run_flow("full", "agy-flow")
            self.assertEqual((numbers["agent"], numbers["checks"], numbers["subagents"]), ("agy", "1/1", 3))
            self.assertNotIn("cost_usd", numbers)
            self.assertNotIn("incomplete", numbers)
            self.assertIn("THE PLAN", (full / "plan.md").read_text())
            self.assertNotIn(".agents", (full / "diff.patch").read_text())
            freezes.accept_freeze("demo/agy-flow--full")
            frozen = json.loads((self.tmp / "freezes/demo/freeze.json").read_text())
            self.assertEqual((frozen["agent"], frozen["agent_version"]), ("agy", "1.6.7"))

            (skills / "flow.md").write_text("new skill")
            out, numbers = self.run_flow("green", "agy-flow", first="green", last="green")
            diff = (out / "diff.patch").read_text()
            self.assertEqual(self.messages()[-1], "Continue.")
            self.assertIn("red.txt", diff)
            self.assertIn("+new skill", diff)
            self.assertNotIn("refactor.txt", diff)
            self.assertNotIn(".agents", diff)
            # Refused refactor call doesn't count, pre-freeze tokens (plan+red = 20*10) are subtracted,
            # and only this run's subagent is added (7 tokens, 2 tool calls).
            self.assertEqual((numbers["steps"], numbers["freeze"], numbers["subagents"]), ("green", "agy-flow--full", 1))
            self.assertEqual((numbers["input_tokens"], numbers["tool_calls"]), (107, 3))

            out, numbers = self.run_flow("end", "agy-flow", first="3")
            self.assertEqual(numbers["steps"], "refactor to review")
            self.assertIn("+old skill", (out / "diff.patch").read_text())

            out, numbers = self.run_flow("red", "agy-flow", first="red", last="red")
            self.assertIn("THE PLAN", self.messages()[-1])
            self.assertEqual((numbers["mode"], numbers["checks"]), ("none", "0/1"))

            # Cross-agent: Claude cannot resume an agy freeze, but can start at red from its plan.
            with self.assertRaisesRegex(SystemExit, "frozen with agy, not claude"):
                self.run_flow("wrong", "flow", first="green", last="green")
            out, numbers = self.run_flow("claude-red", "flow", first="red", last="red")
            self.assertEqual((numbers["agent"], numbers["mode"]), ("claude", "none"))

            # An agent that ends its turn early leaves a run that says so.
            with mock.patch.dict("os.environ", {"FAKE_QUITS_BEFORE": "refactor"}):
                out, numbers = self.run_flow("early", "agy-flow")
            self.assertEqual(numbers["incomplete"], "refactor, review never started")

            # The arm's model belongs to its own agent.
            (arms / "gemini.json").write_text(json.dumps({"agent": "agy", "model": "gemini-x"}))
            for agent, expected in (("agy", "gemini-x"), ("claude", None)):
                with mock.patch.object(harness_arms, "run_agent", side_effect=SystemExit) as called, self.assertRaises(SystemExit):
                    self.run_flow(f"model-{agent}", "gemini", agent=agent)
                self.assertEqual(called.call_args.args[2], expected)

            # A repo's own hooks file would end up in the diff, so steps refuse it.
            source = Path(self.settings["repo"])
            (source / ".agents").mkdir()
            (source / ".agents/hooks.json").write_text("{}")
            paths.git(source, "add", "-A")
            paths.git(source, "commit", "-q", "-m", "hooks")
            head = paths.git(source, "rev-parse", "HEAD").strip()
            (self.case / "case.json").write_text(json.dumps({**self.settings, "base_commit": head}))
            with self.assertRaisesRegex(SystemExit, "hooks.json"):
                self.run_flow("hooks", "agy-flow")

            # Plan with questions and PostToolUse stop on agy.
            (self.case / "case.json").write_text(json.dumps({**self.settings, "gaps": ["SECRET color", "SECRET size"]}))
            (self.case / "answers.md").write_text("- red\n- big")
            with mock.patch.dict("os.environ", {"FAKE_ASKS": "1"}), \
                 mock.patch.object(ask, "ask_judge", side_effect=PLAN_VERDICTS):
                out, numbers = self.run_flow("plan", "agy-flow", last="plan")
            self.assertEqual((numbers["mode"], numbers["gaps_asked"]), ("plan", "1/2"))
            self.assertIn("Which color?", (out / "questions.md").read_text())
            self.assertIn("THE PLAN", (out / "plan.md").read_text())

    def test_antigravity_arm_runs_end_to_end(self):
        (self.case.parent.parent / "arms" / "plain.json").write_text(json.dumps({"skills": "$WORKSPACE/skills"}))
        (self.tmp / "bin").mkdir()
        program = self.tmp / "bin" / "agy"
        program.write_text("""#!/bin/sh
echo done > green.txt
echo '{"event": "init", "init": {"model": "gemini-x"}}'
echo '{"event": "result", "result": {"status": "SUCCESS", "usage": {"input_tokens": 7}}}'
""")
        program.chmod(0o755)
        with mock.patch.dict("os.environ", {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"}):
            out, numbers = self.run_flow("agy", "plain", agent="agy")
        self.assertEqual((numbers["agent"], numbers["model"], numbers["input_tokens"], numbers["checks"]),
                         ("agy", "gemini-x", 7, "1/1"))
        self.assertNotIn("cost_usd", numbers)
        self.assertNotIn(".agents", (out / "diff.patch").read_text())
        self.assertFalse((out / "freezes").exists())

    def test_plan_with_questions(self):
        (self.case / "case.json").write_text(json.dumps({**self.settings, "gaps": ["SECRET color", "SECRET size"]}))
        (self.case / "answers.md").write_text("- red\n- big")
        with mock.patch.dict("os.environ", {"FAKE_ASKS": "1"}), \
             mock.patch.object(ask, "ask_judge", side_effect=PLAN_VERDICTS) as ask_mock:
            out, numbers = self.run_flow("plan", last="plan")
        self.assertEqual(self.messages(), ["Use flow.\n\nPaint it for $5", "My answers:\n\n- red\n- big"])
        # The judge of the questions must not see what the answers and the plan reveal.
        sections = "\n".join(ask_mock.call_args_list[0].args[3:])
        self.assertIn("Which color?", sections)
        self.assertNotIn("big", sections)
        self.assertNotIn("THE PLAN", sections)
        self.assertIn("THE PLAN", ask_mock.call_args_list[1].args[-1])
        self.assertEqual((numbers["mode"], numbers["gaps_asked"], numbers["answers_followed"], numbers["failures_covered"]),
                         ("plan", "1/2", "1/2", "1/2"))
        self.assertNotIn("correctness", numbers)
        report = (out / "report.md").read_text()
        self.assertIn("- missed: SECRET size", report)
        self.assertIn("- misses: no tests", report)
        with mock.patch.object(ask, "ask_judge", side_effect=RuntimeError("down")), \
             mock.patch.dict("os.environ", {"FAKE_ASKS": "1"}), contextlib.redirect_stderr(io.StringIO()):
            out, _ = self.run_flow("down", last="plan")
        self.assertIn("Judge failed: down", (out / "report.md").read_text())
        with mock.patch.object(ask, "ask_judge", side_effect=PLAN_VERDICTS):
            workflow.rejudge(str(out), "opus")
        self.assertEqual(json.loads((out / "run.json").read_text())["gaps_asked"], "1/2")

    def test_plan_without_questions(self):
        verdict = {**PLAN_VERDICTS[1], "gaps": {}}
        with mock.patch.object(ask, "ask_judge", return_value=verdict) as ask_mock:
            out, numbers = self.run_flow("plan", last="plan")
        self.assertEqual(ask_mock.call_count, 1)
        self.assertNotIn("gaps_asked", numbers)
        self.assertIn("THE PLAN", (out / "plan.md").read_text())

    def test_red_mode_run_rejudge_and_list(self):
        arms = self.case.parent.parent / "arms"
        arm = json.loads((arms / "flow.json").read_text())
        arm["steps"][1]["judge"] = "red"
        (arms / "flow-red.json").write_text(json.dumps(arm))

        self.run_flow("full", "flow-red")
        freezes.accept_freeze("demo/flow-red--full")

        with mock.patch.object(ask, "ask_judge", return_value=RED_VERDICT) as ask_mock:
            out, numbers = self.run_flow("red", "flow-red", first="red", last="red")
        self.assertEqual(numbers["mode"], "red")
        self.assertEqual(numbers["tests_only"], True)
        self.assertEqual(numbers["isolated"], False)
        self.assertEqual(numbers["red_misses"], 1)
        self.assertEqual(numbers["judge"], ask.JUDGES["opus"][1])
        self.assertIn("red_rubric", numbers)
        self.assertIn("THE PLAN", (out / "plan.md").read_text())
        sections = "\n".join(ask_mock.call_args.args[3:])
        self.assertIn("# Settled plan", sections)
        self.assertIn("THE PLAN", sections)
        report = (out / "report.md").read_text()
        self.assertIn("## Red", report)
        self.assertIn("- no to isolated", report)
        self.assertIn("- misses: Empty state behavior", report)

        # Rejudge reads checks.txt directly (even if report.md had truncated checks).
        (out / "checks.txt").write_text("$ test -e green.txt\nexit 1\nAssertionError: fresh failure reason\n")
        (out / "report.md").write_text("# stale\n\n## Checks\n\n```\nstale truncated\n```\n")
        updated = {**RED_VERDICT, "checks": {**RED_VERDICT["checks"], "isolated": True}, "misses": []}
        with mock.patch.object(ask, "ask_judge", return_value=updated) as ask_mock:
            workflow.rejudge(str(out), "opus")
        rejudge_sections = "\n".join(ask_mock.call_args.args[3:])
        self.assertIn("AssertionError: fresh failure reason", rejudge_sections)
        self.assertNotIn("stale truncated", rejudge_sections)
        self.assertIn("THE PLAN", rejudge_sections)
        saved = json.loads((out / "run.json").read_text())
        self.assertEqual((saved["isolated"], saved["red_misses"]), (True, 0))

        # list <case> shows a separate red table.
        table = io.StringIO()
        with contextlib.redirect_stdout(table):
            reports.list_all("demo")
        self.assertIn("tests_only", table.getvalue())
        self.assertIn("right_fail", table.getvalue())
        self.assertIn("flow-red--red", table.getvalue())

        # Judge failure on red writes Judge failed and leaves run rejudgeable.
        with mock.patch.object(ask, "ask_judge", side_effect=RuntimeError("down")), \
             contextlib.redirect_stderr(io.StringIO()):
            out_fail, nums_fail = self.run_flow("red-fail", "flow-red", first="red", last="red")
        self.assertEqual(nums_fail["mode"], "red")
        self.assertIn("Judge failed: down", (out_fail / "report.md").read_text())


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
        msgs = claude_recorder.messages(entries)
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
            nums = claude_recorder.numbers(path, entries)
            self.assertEqual(nums["cost_usd"], 2.5)
            self.assertEqual(nums["working_seconds"], 5.0)
            self.assertEqual(nums["tool_calls"], 1)
            self.assertEqual(nums["tool_errors"], 1)
            delta = karma_commands.add_up({"s1": nums}, {"s1": {**nums, "cost_usd": 1.0, "cost of sonnet": 1.0}})
            self.assertEqual(delta["cost_usd"], 1.5)
            self.assertEqual(delta["cost of sonnet"], 1.5)

            self.assertEqual(nums["cache_read_tokens"], 9000)
            delta = karma_commands.add_up({"s1": nums}, {"s1": {**nums, "cache_read_tokens": 4000}})
            self.assertEqual(delta["cache_read_tokens"], 5000)
            # A record from before these counts existed: no number beats a wrong one.
            old = {name: value for name, value in nums.items() if name != "cache_read_tokens"}
            self.assertNotIn("cache_read_tokens", karma_commands.add_up({"s1": nums}, {"s1": old}))
            self.assertEqual(karma_commands.add_up({"s2": nums}, {"s1": old})["cache_read_tokens"], 9000)

    def test_agy_messages_numbers_and_session_discovery(self):
        entries = [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-12-31T10:00:00Z",
             "content": "<USER_REQUEST>\nFix sorting\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>"},
            {"type": "USER_INPUT", "source": "SYSTEM", "created_at": "2026-12-31T10:01:00Z", "content": "ignore"},
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-12-31T10:05:00Z",
             "content": "<USER_REQUEST>\nAlso add test\n</USER_REQUEST>"},
        ]
        all_msgs = agy_recorder.agy_messages(entries)
        self.assertEqual(len(all_msgs), 2)
        self.assertIn("Fix sorting", all_msgs[0])
        self.assertNotIn("ADDITIONAL_METADATA", all_msgs[0])
        later = agy_recorder.agy_messages(entries, since=agy_recorder.datetime.fromisoformat("2026-12-31T10:02:00Z").timestamp())
        self.assertEqual(len(later), 1)
        self.assertIn("Also add test", later[0])

        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp, "brain")
            db = Path(tmp, "conversation_summaries.db")
            work = Path(tmp, "my repo").resolve()
            work.mkdir()

            main_log = brain / "cid-main" / ".system_generated" / "logs" / "transcript_full.jsonl"
            sub_log = brain / "cid-sub" / ".system_generated" / "logs" / "transcript_full.jsonl"
            main_log.parent.mkdir(parents=True)
            sub_log.parent.mkdir(parents=True)
            write_jsonl(main_log, [
                {"type": "PLANNER_RESPONSE", "input_tokens": 100, "cache_read_tokens": 500, "output_tokens": 20,
                 "tool_calls": [{"name": "read_file", "args": {"Path": str(work / "a.py")}}]},
                {"type": "GENERIC", "status": "ERROR", "error": "boom"},
            ])
            write_jsonl(sub_log, [
                {"type": "PLANNER_RESPONSE", "input_tokens": 50, "cache_read_tokens": 200, "output_tokens": 10,
                 "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest"}}]},
            ])

            with contextlib.closing(sqlite3.connect(db)) as con:
                con.execute("CREATE TABLE conversation_summaries "
                            "(conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT)")
                con.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                            ("cid-main", "Sort Fix", json.dumps([f"file://{str(work).replace(' ', '%20')}"]), ""))
                con.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                            ("cid-sub", "", json.dumps([f"file://{str(work).replace(' ', '%20')}"]), "cid-main"))
                con.commit()

            with mock.patch.object(agy_recorder, "AGY_BRAIN", brain), mock.patch.object(agy_recorder, "AGY_DB", db):
                found = agy_recorder.agy_session_files(work)
                self.assertEqual(list(found.keys()), ["cid-main"])
                self.assertEqual(found["cid-main"][1:], (1, 1, "Sort Fix"))

                nums = agy_recorder.agy_numbers("cid-main", streams.read_events(main_log), agy_recorder.agy_summaries())
                self.assertEqual(nums, {
                    "input_tokens": 150, "cache_read_tokens": 700, "output_tokens": 30,
                    "subagents": 1, "tool_calls": 2, "tool_errors": 1,
                })
                delta = karma_commands.add_up({"cid-main": nums}, {"cid-main": {**nums, "input_tokens": 100, "tool_calls": 1}})
                self.assertEqual(delta["input_tokens"], 50)
                self.assertEqual(delta["tool_calls"], 1)


if __name__ == "__main__":
    unittest.main()
