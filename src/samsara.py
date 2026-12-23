"""Run a coding agent on a fixed task, check and judge the result, write a short report."""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
RUNS = ROOT.parent / "samsara-runs"
CLONES = ROOT.parent / "samsara-clones"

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


def read_stream(path):
    """Return (metrics, trace) from a Claude Code stream-json file."""
    result, trace, names = {}, [], {None: "main"}
    calls = errors = 0
    for line in path.open():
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
        "output_tokens": sum(m["outputTokens"] for m in result["modelUsage"].values()),
        "subagents": len(names) - 1,
        "tool_calls": calls,
        "tool_errors": errors,
    }
    return metrics, "\n".join(trace)


def judge(rubric, *sections):
    checks = CHECKS.get(rubric, {})
    schema = fields({  # Findings come first so the scores follow from them.
        "findings": {"type": "array", "items": {"type": "string"}},
        "checks": fields({score: fields({name: {"type": "boolean"} for name in names})
                          for score, names in checks.items()}),
        "scores": {"type": "object", "additionalProperties": {"type": "integer"}},
        "summary": {"type": "string"},
    })
    # A folder of its own, so the judge sees only its input and never the arm name.
    with tempfile.TemporaryDirectory() as tmp:
        text = "\n\n".join([(SRC / rubric).read_text(), *sections])
        Path(tmp, "judge-input.md").write_text(text)
        out = subprocess.run(
            ["agy", "-p", "Read all of judge-input.md in this folder and do what it says.",
             "--add-dir", tmp, "--model", "gemini-4-neon-medium",
             "--output-format", "json", "--json-schema", json.dumps(schema)],
            cwd=tmp, text=True, check=True, stdout=subprocess.PIPE).stdout
    verdict = json.loads(out)["structured_output"]
    verdict["failed"] = []
    for score in checks:
        answers = verdict["checks"][score]
        verdict["scores"][score] = 1 + sum(answers.values())
        verdict["failed"] += [f"{score}: {name}" for name, yes in answers.items() if not yes]
    return verdict


def run(case_name, arm_name):
    folder = ROOT / "private-cases" / case_name
    if not folder.exists():
        folder = ROOT / "cases" / case_name
    case = json.loads((folder / "case.json").read_text())
    prompt = (folder / "task.md").read_text()
    arm = json.loads((ROOT / "arms" / f"{arm_name}.json").read_text())
    run_id = f"{case_name}/{arm_name}--{time.strftime('%Y%m%d-%H%M%S')}"
    # The clone path can show up in check output, which the code judge reads, so it leaves out the arm.
    out, clone = RUNS / run_id, CLONES / run_id.split("--")[-1]
    out.mkdir(parents=True)
    clone.mkdir(parents=True)
    env = {**os.environ, "PROMPT": prompt, "WORKSPACE": str(ROOT.parent),
           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}  # wait for background subagents, however long

    print("Setting up", clone)
    git(clone, "init", "-q")
    # Fetch only the base commit: a full clone would contain the finished solution.
    git(clone, "fetch", "-q", os.path.expandvars(case["repo"]), case["base_commit"])
    git(clone, "checkout", "-q", "--detach", "FETCH_HEAD")
    for step in (case, arm):
        sh(step.get("setup", "true"), clone, env=env, check=True)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "--no-verify", "--allow-empty", "-m", "start")
    start = git(clone, "rev-parse", "HEAD").strip()

    print("Running", arm_name)
    began = time.time()
    with open(out / "stream.jsonl", "w") as stream:
        sh(arm["run_cmd"], clone, env=env, stdin=subprocess.DEVNULL, stdout=stream)
    seconds = round(time.time() - began)
    metrics, trace = read_stream(out / "stream.jsonl")
    (out / "trace.md").write_text(trace)

    git(clone, "add", "-A")
    # -W shows whole functions: the judge misses bugs in code it cannot see.
    diff = git(clone, "diff", "--cached", "-W", start)
    (out / "diff.patch").write_text(diff)

    print("Checking")
    commands = case.get("checks", [])
    passed, checks = 0, "" if commands else "This case has no checks.\n"
    for cmd in commands:
        done = sh(cmd, clone, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        passed += done.returncode == 0
        checks += f"$ {cmd}\nexit {done.returncode}\n"
        if done.returncode:
            checks += "\n".join(done.stdout.splitlines()[-50:]) + "\n"

    print("Judging")
    task = f"# Task\n\n{prompt}"
    results = f"# Check results\n\n{checks}"
    code = judge("judge-code.md", task, f"# Notes\n\n{case.get('judge_notes', '')}", results, f"# Diff\n\n{diff}")
    process = judge("judge-process.md", task, results, f"# Trace\n\n{trace}")

    numbers = {
        "seconds": seconds, **metrics,
        "diff": git(clone, "diff", "--cached", "--shortstat", start).strip(),
        "checks": f"{passed}/{len(commands)}",
        **code["scores"], **process["scores"],
    }
    (out / "run.json").write_text(json.dumps(numbers, indent=2))
    report = [f"# {run_id}", "", *(f"- {k}: {v}" for k, v in numbers.items())]
    for title, verdict in (("Code", code), ("Process", process)):
        report += ["", f"## {title}", "", verdict["summary"], "",
                   *(f"- no to {name}" for name in verdict["failed"]), *(f"- {f}" for f in verdict["findings"])]
    report += ["", "## Checks", "", "```", checks + "```", ""]
    (out / "report.md").write_text("\n".join(report))
    shutil.rmtree(clone)
    print(out / "report.md")


def list_all():
    for kind in ("cases", "private-cases"):
        print(f"{kind}:", *sorted(p.parent.name for p in ROOT.glob(f"{kind}/*/case.json")))
    print("arms:", *sorted(p.stem for p in ROOT.glob("arms/*.json")))
    for path in sorted(RUNS.glob("*/*/run.json"), key=lambda p: p.stat().st_mtime)[-10:]:
        print(f"\n{path.parent.relative_to(RUNS)}\n  " + "  ".join(f"{k}={v}" for k, v in json.loads(path.read_text()).items()))


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["run", case_name, arm_name]:
            run(case_name, arm_name)
        case ["list"]:
            list_all()
        case _:
            sys.exit("usage: samsara.py run <case> <arm> | list")
