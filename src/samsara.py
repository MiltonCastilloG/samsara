"""Run a coding agent on a fixed task, check and judge the result, write a short report."""
import argparse, hashlib, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from string import Template

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
RUNS = ROOT.parent / "samsara-runs"
CLONES = ROOT.parent / "samsara-clones"

# Scores from different judges or rubrics can't be compared, so every run records both.
JUDGES = {"opus": "claude-opus-5-6", "neon": "gemini-4-neon-medium"}  # the first is the default

# Yes/no checks the judge answers. A score is 1 plus a point for each yes.
CHECKS = {"judge-code.md": {
    "fit": ["right_layer", "reuses_helpers", "only_needed_edits", "follows_conventions"],
    "clarity": ["one_job", "no_repetition", "no_extras", "flat"],
}}


def fields(properties):
    return {"type": "object", "required": list(properties), "properties": properties}


def sh(cmd, cwd, **kw):
    return subprocess.run(cmd, shell=True, cwd=cwd, text=True, **kw)


def git(clone, *args):
    return subprocess.run(["git", *args], cwd=clone, text=True, check=True, stdout=subprocess.PIPE).stdout


def token_counts(used):
    """Sum Claude Code's `modelUsage` over all models. Thinking is part of output."""
    return {name: sum(model[key] for model in used.values()) for name, key in (
        ("input_tokens", "inputTokens"),  # only what was neither read from the cache nor written to it
        ("cache_read_tokens", "cacheReadInputTokens"),
        ("cache_write_tokens", "cacheCreationInputTokens"),
        ("output_tokens", "outputTokens"),
    )}


def read_stream(path):
    """Return (metrics, trace) from a Claude Code stream-json file."""
    result, trace, names = {}, [], {None: "main"}
    calls = errors = 0
    for line in path.read_text().splitlines():
        event = json.loads(line)
        if event["type"] == "result":
            result = event
        if event["type"] not in ("assistant", "user"):
            continue
        content = event["message"]["content"]
        if isinstance(content, str):
            continue
        who = names.get(event.get("parent_tool_use_id"), "subagent")
        for block in content:
            if block["type"] == "text" and event["type"] == "assistant":
                trace.append(f"{who}: TEXT {block['text'][:500]}")
            elif block["type"] == "tool_use":
                calls += 1
                if block["name"] in ("Agent", "Task"):
                    names[block["id"]] = block["input"].get("description", "subagent")
                trace.append(f"{who}: {block['name']} {json.dumps(block['input'])[:200]}")
            elif block["type"] == "tool_result" and block.get("is_error"):
                errors += 1
                trace.append(f"{who}: ERROR {str(block['content'])[:300]}")
    if result.get("is_error", True):
        sys.exit(f"Agent failed: {result.get('result', 'no result line')} (see {path})")
    metrics = {
        "cost_usd": round(result["total_cost_usd"], 2),
        # Not `usage`: that covers only the main agent's last turn.
        **token_counts(result["modelUsage"]),
        "subagents": len(names) - 1,
        "tool_calls": calls,
        "tool_errors": errors,
    }
    return metrics, "\n".join(trace)


def failure_output(output):
    """The part of a failed check's output that the report and the judge get."""
    if not output.strip():
        return "(No output. The check itself may be broken, so this failure is not proof of a bug.)"
    lines = output.splitlines()
    tests = [line for line in lines if line.lstrip(" ").startswith(("✓", "×"))]
    # Without a failed test, the reason is elsewhere, such as a test file that doesn't load.
    failed = any(line.lstrip(" ").startswith("×") for line in tests)
    return "\n".join(tests if failed else lines[-50:])


def run_checks(commands, clone, env, log):
    """Save every check's full output to log. Return (how many passed, a text with each command's result)."""
    # Color codes would hide the ✓ and × lines.
    env = {**env, "NO_COLOR": "1"}
    env.pop("FORCE_COLOR", None)
    passed, text = 0, "" if commands else "This case has no checks.\n"
    with log.open("w") as file:
        for cmd in commands:
            done = sh(cmd, clone, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            passed += done.returncode == 0
            head = f"$ {cmd}\nexit {done.returncode}\n"
            file.write(f"{head}{done.stdout}\n")
            text += head
            if done.returncode:
                text += failure_output(done.stdout) + "\n"
    return passed, text


def judge(model, rubric, *sections):
    checks = CHECKS.get(rubric, {})
    schema = fields({  # Findings come first so the scores follow from them.
        "findings": {"type": "array", "items": {"type": "string"}},
        "checks": fields({score: fields({name: {"type": "boolean"} for name in names})
                          for score, names in checks.items()}),
        "scores": {"type": "object", "additionalProperties": {"type": "integer"}},
        "summary": {"type": "string"},
    })
    text = "\n\n".join([(SRC / rubric).read_text(), *sections])
    # A folder of its own, so the judge sees only its input and never the arm name.
    with tempfile.TemporaryDirectory() as tmp:
        if model == "neon":  # Through a file: agy silently cuts long messages.
            Path(tmp, "judge-input.md").write_text(text)
            text = None
            cmd = ["agy", "-p", "Read all of judge-input.md in this folder and do what it says.", "--add-dir", tmp]
        else:
            cmd = ["claude", "-p", "--effort", "medium", "--tools", "", "--setting-sources", "project",
                   "--strict-mcp-config", "--dangerously-skip-permissions"]
        cmd += ["--model", JUDGES[model], "--output-format", "json", "--json-schema", json.dumps(schema)]
        done = subprocess.run(cmd, cwd=tmp, text=True, input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip()[:400]
        raise RuntimeError(f"exit {done.returncode}: {detail or 'no output'}")
    try:
        verdict = json.loads(done.stdout)["structured_output"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"bad judge output ({error}): {done.stdout.strip()[:300]}") from error
    verdict["failed"] = []
    for score in checks:
        answers = verdict["checks"][score]
        verdict["scores"][score] = 1 + sum(answers.values())
        verdict["failed"] += [f"{score}: {name}" for name, yes in answers.items() if not yes]
    return verdict


def judge_code(model, task, notes, checks, diff):
    return judge(model, "judge-code.md", f"# Task\n\n{task}", f"# Notes\n\n{notes}",
                 f"# Check results\n\n{checks}", f"# Diff\n\n{diff}")


def case_folder(case_name):
    folder = ROOT / "private-cases" / case_name
    return folder if folder.exists() else ROOT / "cases" / case_name


def expand_repo(repo, env, case_name):
    try:
        return Template(repo).substitute(env)
    except KeyError as missing:
        sys.exit(f"Environment variable {missing.args[0]} is not set (needed by {case_name}/case.json)")


def write_report(out, run_id, numbers, checks, verdict=None, judge_error=None):
    (out / "run.json").write_text(json.dumps(numbers, indent=2))
    report = [f"# {run_id}", "", *(f"- {k}: {v}" for k, v in numbers.items())]
    if verdict:
        report += ["", "## Code", "", verdict["summary"], "",
                   *(f"- no to {name}" for name in verdict["failed"]), *(f"- {f}" for f in verdict["findings"])]
    elif judge_error:
        report += ["", "## Code", "", f"Judge failed: {judge_error}"]
    report += ["", "## Checks", "", "```", checks + "```", ""]
    (out / "report.md").write_text("\n".join(report))


def read_checks(run_dir):
    report = run_dir / "report.md"
    if report.exists():
        text = report.read_text()
        marker = "\n## Checks\n\n```\n"
        if marker in text:
            return text.split(marker, 1)[1].rsplit("```", 1)[0]
    checks = run_dir / "checks.txt"
    return checks.read_text() if checks.exists() else "This case has no checks.\n"


def run(case_name, arm_name, judge_model):
    folder = case_folder(case_name)
    case = json.loads((folder / "case.json").read_text())
    prompt = (folder / "task.md").read_text()
    arm = json.loads((ROOT / "arms" / f"{arm_name}.json").read_text())
    run_id = f"{case_name}/{arm_name}--{time.strftime('%Y%m%d-%H%M%S')}"
    # The clone path can show up in check output, which the code judge reads, so it leaves out the arm.
    out, clone = RUNS / run_id, CLONES / run_id.split("--")[-1]
    env = {**os.environ, "PROMPT": prompt, "WORKSPACE": str(ROOT.parent),
           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}  # wait for background subagents, however long
    repo = expand_repo(case["repo"], env, case_name)
    out.mkdir(parents=True)
    clone.mkdir(parents=True)

    print("Setting up", clone)
    git(clone, "init", "-q")
    # Fetch only the base commit: a full clone would contain the finished solution.
    git(clone, "fetch", "-q", repo, case["base_commit"])
    git(clone, "checkout", "-q", "--detach", "FETCH_HEAD")
    for step in (case, arm):
        sh(step.get("setup", "true"), clone, env=env, check=True)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "--no-verify", "--allow-empty", "-m", "start")
    start = git(clone, "rev-parse", "HEAD").strip()

    print("Running", arm_name)
    began = time.time()
    with open(out / "stream.jsonl", "w") as stream:
        code = sh(arm["run_cmd"], clone, env=env, stdin=subprocess.DEVNULL, stdout=stream).returncode
    # The stream can't tell: it gets a success line each time the main session waits for a subagent.
    if code:
        sys.exit(f"Agent stopped with exit code {code} (see {out / 'stream.jsonl'})")
    seconds = round(time.time() - began)
    metrics, trace = read_stream(out / "stream.jsonl")
    (out / "trace.md").write_text(trace)

    git(clone, "add", "-A")
    # -W shows whole functions: the judge misses bugs in code it cannot see.
    diff = git(clone, "diff", "--cached", "-W", start)
    (out / "diff.patch").write_text(diff)

    print("Checking")
    commands = case.get("checks", [])
    passed, checks = run_checks(commands, clone, env, out / "checks.txt")
    numbers = {
        "seconds": seconds, **metrics,
        "diff": git(clone, "diff", "--cached", "--shortstat", start).strip(),
        "checks": f"{passed}/{len(commands)}",
    }
    write_report(out, run_id, numbers, checks)

    print("Judging")
    try:
        verdict = judge_code(judge_model, prompt, case.get("judge_notes", ""), checks, diff)
    except Exception as error:
        print(f"Judge failed: {error}", file=sys.stderr)
        write_report(out, run_id, numbers, checks, judge_error=error)
    else:
        numbers.update({
            **verdict["scores"],
            "judge": JUDGES[judge_model],
            "code_rubric": hashlib.sha256((SRC / "judge-code.md").read_bytes()).hexdigest()[:12],
        })
        write_report(out, run_id, numbers, checks, verdict=verdict)
    shutil.rmtree(clone)
    print(out / "report.md")


def rejudge(run_ref, judge_model):
    out = Path(run_ref)
    if not out.exists():
        out = RUNS / run_ref
    out = out.resolve()
    if not (out / "run.json").exists() or not (out / "diff.patch").exists():
        sys.exit(f"Not a run folder: {run_ref}")
    case_name = out.parent.name
    folder = case_folder(case_name)
    case = json.loads((folder / "case.json").read_text())
    prompt = (folder / "task.md").read_text()
    numbers = json.loads((out / "run.json").read_text())
    checks = read_checks(out)
    diff = (out / "diff.patch").read_text()
    run_id = f"{case_name}/{out.name}"
    print("Judging", run_id)
    verdict = judge_code(judge_model, prompt, case.get("judge_notes", ""), checks, diff)
    numbers.update({
        **verdict["scores"],
        "judge": JUDGES[judge_model],
        "code_rubric": hashlib.sha256((SRC / "judge-code.md").read_bytes()).hexdigest()[:12],
    })
    write_report(out, run_id, numbers, checks, verdict=verdict)
    print(out / "report.md")


def list_all(case_name=None):
    if case_name:
        paths = sorted((RUNS / case_name).glob("*/run.json"), key=lambda p: p.stat().st_mtime)
        if not paths:
            sys.exit(f"No runs for {case_name}")
        run_w = max(3, *(len(p.parent.name) for p in paths))
        cols = [("run", run_w), ("time", 7), ("cost", 6), ("checks", 6),
                ("corr", 4), ("tests", 5), ("fit", 3), ("clar", 4), ("judge", 0)]
        print("  ".join(f"{name:<{w}}" if w else name for name, w in cols))
        for path in paths:
            d = json.loads(path.read_text())
            sec = d.get("seconds")
            dur = f"{sec // 60}m{sec % 60:02d}s" if isinstance(sec, int) else "-"
            cost = f"${d['cost_usd']:.2f}" if "cost_usd" in d else "-"
            vals = [path.parent.name, dur, cost, str(d.get("checks", "-")),
                    str(d.get("correctness", "-")), str(d.get("tests", "-")),
                    str(d.get("fit", "-")), str(d.get("clarity", "-")), str(d.get("judge", "-"))]
            print("  ".join(f"{v:<{w}}" if w else v for v, (_, w) in zip(vals, cols)))
        return
    for kind in ("cases", "private-cases"):
        print(f"{kind}:", *sorted(p.parent.name for p in ROOT.glob(f"{kind}/*/case.json")))
    print("arms:", *sorted(p.stem for p in ROOT.glob("arms/*.json")))
    for path in sorted(RUNS.glob("*/*/run.json"), key=lambda p: p.stat().st_mtime)[-10:]:
        print(f"\n{path.parent.relative_to(RUNS)}\n  " + "  ".join(f"{k}={v}" for k, v in json.loads(path.read_text()).items()))


def add_judge_flag(parser):
    parser.add_argument("--judge-model", choices=JUDGES, default=next(iter(JUDGES)), help="default: %(default)s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run an arm on a case")
    run_parser.add_argument("case")
    run_parser.add_argument("arm")
    add_judge_flag(run_parser)
    rejudge_parser = commands.add_parser("rejudge", help="re-run the code judge on a saved run")
    rejudge_parser.add_argument("run", help="run folder path or <case>/<arm>--<time>")
    add_judge_flag(rejudge_parser)
    list_parser = commands.add_parser("list", help="show cases, arms and recent runs")
    list_parser.add_argument("case", nargs="?", help="show a table of runs for one case")
    args = parser.parse_args()
    if args.command == "run":
        run(args.case, args.arm, args.judge_model)
    elif args.command == "rejudge":
        rejudge(args.run, args.judge_model)
    else:
        list_all(args.case)
