"""Run a coding agent on a fixed task, check and judge the result, write a short report."""
import argparse, hashlib, json, os, re, shlex, shutil, subprocess, sys, tempfile, time, uuid
from pathlib import Path
from string import Template
from urllib.parse import unquote, urlparse

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
RUNS = ROOT.parent / "samsara-runs"
CLONES = ROOT.parent / "samsara-clones"
FREEZES = ROOT.parent / "samsara-freezes"  # one per case

AGENTS = ("claude", "agy")
AGY_HOOKS = ".agents/hooks.json"

# Scores from different judges or rubrics can't be compared, so every run records both.
JUDGES = {  # the first is the default
    "opus": ("claude", "claude-opus-5-6"),
    "neon": ("agy", "gemini-4-neon-medium"),
}

# Yes/no checks the judge answers. A score is 1 plus a point for each yes.
CHECKS = {"judge-code.md": {
    "fit": ["right_layer", "reuses_helpers", "only_needed_edits", "follows_conventions"],
    "clarity": ["one_job", "no_repetition", "no_extras", "flat"],
}}

# What a plan should cover besides the answers. Explained in judge-plan.md.
FAILURES = ["failed_load", "failed_save", "corrupt_data"]
# Yes/no checks for the red-phase judge. Explained in judge-red.md.
RED_CHECKS = ["tests_only", "right_failure", "updates_broken_tests", "behavior_focused", "isolated"]
TEXT, YES_NO, TEXTS = {"type": "string"}, {"type": "boolean"}, {"type": "array", "items": {"type": "string"}}
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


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


def read_events(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def last_result(path):
    """The final `result` event of a stream-json file, or an empty dict."""
    for event in reversed(read_events(path)):
        if event.get("type") == "result":
            return event
        if event.get("event") == "result":
            return event.get("result") or {}
    return {}


def stream_session(path):
    """The session or conversation ID from a Claude Code or Antigravity stream-json file."""
    result = last_result(path)
    if result.get("session_id"):
        return result["session_id"]
    if result.get("conversation_id"):
        return result["conversation_id"]
    return next((event["conversation_id"] for event in read_events(path) if event.get("conversation_id")), None)


def longest_message(path, before=None):
    """The main session's longest message, which is its plan. Stop looking at `before` (tool_use id or step_index)."""
    events = read_events(path)
    if events and "event" in events[0]:
        texts = {}
        for event in events:
            if event.get("event") != "step_update":
                continue
            update = event.get("step_update") or {}
            idx = update.get("step_index")
            if before is not None and idx is not None and idx >= before:
                continue
            if update.get("step_type") == "agent_response" and update.get("text_delta"):
                key = idx if idx is not None else len(texts)
                texts[key] = texts.get(key, "") + update["text_delta"]
        return max(texts.values(), key=len, default="")
    longest = ""
    for event in events:
        if event.get("type") != "assistant" or event.get("parent_tool_use_id"):
            continue
        for block in event["message"]["content"]:
            if block["type"] == "text":
                longest = max(longest, block["text"], key=len)
            elif before and block.get("id") == before:
                return longest
    return longest


def read_claude_stream(events, path):
    result, trace, names = {}, [], {None: "main"}
    calls = errors = 0
    for event in events:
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


def read_agy_stream(events, path):
    result, trace, texts = {}, [], {}
    calls = errors = subagents = 0
    for event in events:
        kind = event.get("event")
        if kind == "result":
            result = event.get("result") or {}
        if kind != "step_update":
            continue
        update = event.get("step_update") or {}
        state, step_type = update.get("state"), update.get("step_type")
        idx = update.get("step_index")
        if step_type == "agent_response" and idx is not None and update.get("text_delta"):
            texts[idx] = texts.get(idx, "") + update["text_delta"]
        if state == "ERROR" and step_type == "subagent":
            calls += 1
            subagents += 1
            errors += 1
            name = update.get("tool_name") or "invoke_subagent"
            trace.append(f"main: {name} {{}}")
            trace.append("main: ERROR denied")
            continue
        if state != "DONE":
            continue
        if step_type == "agent_response":
            msg = texts.get(idx, "") if idx is not None else (update.get("text_delta") or "")
            if msg:
                trace.append(f"main: TEXT {msg[:500]}")
        elif step_type == "subagent":
            calls += 1
            subagents += 1
            name = update.get("tool_name") or "invoke_subagent"
            subs = (update.get("subagent_info") or {}).get("subagents") or []
            trace.append(f"main: {name} {json.dumps(subs[0] if subs else {})[:200]}")
        elif step_type == "tool":
            calls += 1
            info = update.get("tool_info") or {}
            name = update.get("tool_name") or info.get("name", "tool")
            params = info.get("parameters") or {}
            if name in ("invoke_subagent", "Agent", "Task"):
                subagents += 1
            trace.append(f"main: {name} {json.dumps(params)[:200]}")
            err = update.get("error") or info.get("error") or (info.get("output") if info.get("is_error") else None)
            if err:
                errors += 1
                trace.append(f"main: ERROR {str(err)[:300]}")
    if result.get("status") != "SUCCESS":
        sys.exit(f"Agent failed: {result.get('status', 'no result line')} (see {path})")
    usage = result.get("usage") or {}
    metrics = {
        "input_tokens": usage.get("input_tokens", 0),
        "cache_read_tokens": usage.get("cache_read_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        **({"thinking_tokens": usage["thinking_tokens"]} if "thinking_tokens" in usage else {}),
        "subagents": subagents,
        "tool_calls": calls,
        "tool_errors": errors,
    }
    return metrics, "\n".join(trace)


def agy_log_numbers(entries):
    """Count tokens and tool calls in the log of one or more Antigravity conversations."""
    replies = [entry for entry in entries if entry.get("type") == "PLANNER_RESPONSE"]
    return {
        **{name: sum(reply.get(name) or 0 for reply in replies) for name in ("input_tokens", "cache_read_tokens", "output_tokens")},
        "tool_calls": sum(isinstance(call, dict) for reply in replies for call in reply.get("tool_calls") or []),
        "tool_errors": sum(bool(entry.get("type") == "GENERIC" and entry.get("error")) for entry in entries),
    }


def agy_subagent_numbers(streams):
    """Count what the subagents used: an Antigravity stream covers only the main conversation."""
    updates = [event.get("step_update") or {} for path in streams for event in read_events(path)]
    logs = [Path(unquote(urlparse(sub["log_uri"]).path)) for update in updates if update.get("state") == "DONE"
            for sub in (update.get("subagent_info") or {}).get("subagents") or [] if sub.get("log_uri")]
    return agy_log_numbers([entry for log in logs for entry in read_events(log)])


def agy_usage_before(streams, before_idx):
    """Sum token counts of DONE steps before `before_idx` across Antigravity streams."""
    keys = ("input_tokens", "cache_read_tokens", "output_tokens", "thinking_tokens")
    totals, seen_thinking = {key: 0 for key in keys}, False
    for path in streams:
        for event in read_events(path):
            if event.get("event") != "step_update":
                continue
            update = event.get("step_update") or {}
            idx = update.get("step_index")
            if update.get("state") != "DONE" or not update.get("usage"):
                continue
            if before_idx is not None and idx is not None and idx >= before_idx:
                continue
            for key in keys:
                if key in update["usage"]:
                    totals[key] += update["usage"][key]
                    if key == "thinking_tokens":
                        seen_thinking = True
    if not seen_thinking:
        totals.pop("thinking_tokens", None)
    return totals


def read_stream(path):
    """Return (metrics, trace) from a Claude Code or Antigravity stream-json file."""
    events = read_events(path)
    if events and "event" in events[0]:
        return read_agy_stream(events, path)
    return read_claude_stream(events, path)


def failure_output(output):
    """The part of a failed check's output that the report and the judge get."""
    if not output.strip():
        return "(No output. The check itself may be broken, so this failure is not proof of a bug.)"
    lines = output.splitlines()
    tests = [line for line in lines if line.lstrip(" ").startswith(("✓", "×"))]
    # Without a failed test, the reason is elsewhere, such as a test file that doesn't load.
    failed = any(line.lstrip(" ").startswith("×") for line in tests)
    return "\n".join(tests if failed else lines[-50:])


def strip_dom_dumps(output):
    """Strip ANSI codes and Testing Library DOM dumps so failure reasons stay readable."""
    kept, in_dom = [], False
    dom_starts = ("Here are the accessible roles:", "Ignored nodes:", "<body>")
    dom_ends = ("❯", "at ", "⎯", "FAIL ", "Test Files", "Tests ", "✓", "×", "✔", "✖", "$ ")
    for raw in output.splitlines():
        line = ANSI_RE.sub("", raw)
        stripped = line.lstrip()
        if not in_dom and stripped.startswith(dom_starts):
            in_dom = True
            kept.append("[DOM dump omitted]")
            continue
        if in_dom:
            if stripped.startswith(dom_ends):
                in_dom = False
            else:
                continue
        kept.append(line)
    return kept


def red_failure_output(output, max_lines=350):
    """Extract per-test failure reasons (and typecheck/lint errors) from a failed check's output."""
    if not output.strip():
        return "(No output. The check itself may be broken, so this failure is not proof of a bug.)"
    lines = strip_dom_dumps(output)
    # Vitest prints a Failed Tests / Failed Suites section with per-test errors and diffs.
    headers = [i for i, line in enumerate(lines) if "Failed Tests" in line or "Failed Suites" in line]
    if headers:
        start = headers[-1]
        # Keep the failing test list right above the last Failed Tests header too.
        summary = [line for line in lines[max(0, start - 60):start] if line.lstrip().startswith(("✓", "×", "✔", "✖", "❯"))]
        excerpt = [*summary, *lines[start:]]
    else:
        first_fail = next((i for i, line in enumerate(lines) if line.lstrip().startswith(("×", "✖", "FAIL "))), None)
        excerpt = lines[first_fail:] if first_fail is not None else lines[-120:]
    if len(excerpt) > max_lines:
        excerpt = [*excerpt[:max_lines - 20], f"... ({len(excerpt) - max_lines} lines omitted) ...", *excerpt[-20:]]
    return "\n".join(excerpt)


def read_red_checks(run_dir):
    """Extract red-aware check summaries from checks.txt, falling back to report.md."""
    checks_file = run_dir / "checks.txt"
    if not checks_file.exists():
        return read_checks(run_dir)
    lines = checks_file.read_text().splitlines()
    blocks, i = [], 0
    while i < len(lines):
        if lines[i].startswith("$ ") and i + 1 < len(lines) and re.fullmatch(r"exit -?\d+", lines[i + 1]):
            cmd_line, exit_line = lines[i], lines[i + 1]
            i += 2
            body = []
            while i < len(lines) and not (lines[i].startswith("$ ") and i + 1 < len(lines) and re.fullmatch(r"exit -?\d+", lines[i + 1])):
                body.append(lines[i])
                i += 1
            blocks.append((cmd_line, exit_line, "\n".join(body)))
        else:
            i += 1
    if not blocks:
        return checks_file.read_text() or "This case has no checks.\n"
    out = []
    for cmd_line, exit_line, body in blocks:
        out.append(f"{cmd_line}\n{exit_line}\n")
        if exit_line != "exit 0":
            out.append(red_failure_output(body) + "\n")
    return "".join(out)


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


def ask_judge(model, schema, rubric, *sections):
    """Send a rubric and its sections to the judge. Return its answer, shaped by schema."""
    text = "\n\n".join([(SRC / rubric).read_text(), *sections])
    agent, model_id = JUDGES[model]
    # A folder of its own, so the judge sees only its input and never the arm name.
    with tempfile.TemporaryDirectory() as tmp:
        if agent == "agy":  # Through a file: agy silently cuts long messages.
            Path(tmp, "judge-input.md").write_text(text)
            text = None
            cmd = ["agy", "-p", "Read all of judge-input.md in this folder and do what it says.", "--add-dir", tmp]
        else:
            cmd = ["claude", "-p", "--effort", "medium", "--tools", "", "--setting-sources", "project",
                   "--strict-mcp-config", "--dangerously-skip-permissions"]
        cmd += ["--model", model_id, "--output-format", "json", "--json-schema", json.dumps(schema)]
        done = subprocess.run(cmd, cwd=tmp, text=True, input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip()[:400]
        raise RuntimeError(f"exit {done.returncode}: {detail or 'no output'}")
    try:
        return json.loads(done.stdout)["structured_output"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"bad judge output ({error}): {done.stdout.strip()[:300]}") from error


def judge(model, rubric, *sections):
    checks = CHECKS.get(rubric, {})
    schema = fields({  # Findings come first so the scores follow from them.
        "findings": {"type": "array", "items": {"type": "string"}},
        "checks": fields({score: fields({name: {"type": "boolean"} for name in names})
                          for score, names in checks.items()}),
        "scores": {"type": "object", "additionalProperties": {"type": "integer"}},
        "summary": {"type": "string"},
    })
    verdict = ask_judge(model, schema, rubric, *sections)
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


def install_skills(arm, agent, clone, env):
    if "skills" not in arm:
        return
    src = Path(Template(arm["skills"]).substitute(env))
    dst = clone / (".agents/skills" if agent == "agy" else ".claude/skills")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)


def build_agent_cmd(arm, agent, model, prompt, prompt_dir=None):
    prefix = arm.get("prompt_prefix", "")
    full_prompt = f"{prefix}\n\n{prompt}" if prefix else prompt
    effort = arm.get("effort", "medium")
    if agent == "agy":
        if prompt_dir is not None:
            # Through a file: agy silently cuts long messages.
            Path(prompt_dir, "task.md").write_text(full_prompt)
            cmd = ["agy", "-p", "Read all of task.md in the added directory and do what it says.",
                   "--add-dir", str(prompt_dir)]
        else:
            cmd = ["agy", "-p", full_prompt]
        cmd += ["--effort", effort, "--dangerously-skip-permissions", "--output-format", "stream-json", "--no-server"]
    else:
        cmd = ["claude", "-p", full_prompt, "--effort", effort, "--setting-sources", "project",
               "--strict-mcp-config", "--dangerously-skip-permissions",
               "--output-format", "stream-json", "--verbose", "--forward-subagent-text"]
    if model:
        cmd += ["--model", model]
    return cmd


def stream_model(path):
    events = read_events(path)
    return (events[0].get("init") or {}).get("model") if events else None


def install_arm(clone, arm, agent, env):
    """Run the arm's setup and copy its skills, and hide the files it adds from git, so that they never show up in a diff."""
    ours, hidden = clone / ".git/info/arm-files", clone / ".git/info/exclude"
    for name in ours.read_text().splitlines() if ours.exists() else []:  # an older version, in a frozen clone
        (clone / name).unlink(missing_ok=True)
    before = set(git(clone, "ls-files", "-z", "--others").split("\0"))
    sh(arm.get("setup", "true"), clone, env=env, check=True)
    install_skills(arm, agent, clone, env)
    added = sorted(set(git(clone, "ls-files", "-z", "--others").split("\0")) - before)
    ours.parent.mkdir(exist_ok=True)
    ours.write_text("\n".join(added))
    hidden.write_text("".join(f"/{name}\n" for name in added))


def set_up(clone, case_name, case, arm, agent, env):
    """Create the clone, ready for the agent. Return the starting commit."""
    repo = expand_repo(case["repo"], env, case_name)
    clone.mkdir(parents=True)
    print("Setting up", clone)
    git(clone, "init", "-q")
    # Fetch only the base commit: a full clone would contain the finished solution.
    git(clone, "fetch", "-q", repo, case["base_commit"])
    git(clone, "checkout", "-q", "--detach", "FETCH_HEAD")
    sh(case.get("setup", "true"), clone, env=env, check=True)
    install_arm(clone, arm, agent, env)
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "--no-verify", "--allow-empty", "-m", "start")
    return git(clone, "rev-parse", "HEAD").strip()


def run_agent(arm, agent, model, message, clone, env, stream, *options):
    """Send the agent one message, saving its output to stream. Return how many seconds it took."""
    began = time.time()
    with stream.open("w") as file, tempfile.TemporaryDirectory() as prompt_dir:
        if "run_cmd" in arm:
            cmd = ["/bin/sh", "-c", arm["run_cmd"], "sh", *options]
        else:
            cmd = [*build_agent_cmd(arm, agent, model, message, None if agent == "agy" and message == "Continue." else prompt_dir), *options]
        code = subprocess.run(cmd, cwd=clone, env={**env, "PROMPT": message}, stdin=subprocess.DEVNULL, stdout=file).returncode
    # The stream can't tell: it gets a success line each time the main session waits for a subagent.
    if code:
        sys.exit(f"Agent stopped with exit code {code} (see {stream})")
    return round(time.time() - began)


# --- Steps and freezes ---

def step_position(steps, wanted):
    """Turn a step's name or number into its position."""
    for position, step in enumerate(steps):
        if wanted in (step["name"], str(position)):
            return position
    sys.exit(f"No step {wanted}. This arm has: " + ", ".join(f"{n} {step['name']}" for n, step in enumerate(steps)))


def hook_settings(out, clone, steps, last, freeze):
    """Write the hook's config. Return Claude Code settings that freeze each step, or stop the run after `last`."""
    stop_at = last + 1 if last + 1 < len(steps) else None
    config = out / "hook.json"
    config.write_text(json.dumps({"out": str(out), "clone": str(clone), "steps": steps, "stop_at": stop_at, "freeze": freeze}))
    hook = [{"type": "command", "timeout": 600,
             "command": shlex.join([sys.executable, str(SRC / "freeze_hook.py"), str(config)])}]
    hooks = {"PreToolUse": [{"matcher": "Agent|Task", "hooks": hook}]}
    if stop_at is not None and "starts" not in steps[stop_at]:  # nothing announces that step but its first change
        hooks["PostToolUse"] = [{"hooks": hook}]
    return json.dumps({"hooks": hooks})


def install_agy_hooks(out, clone, steps, last, freeze, session=None):
    """Write the hook's config and `.agents/hooks.json`, hidden from git."""
    hooks_file = clone / AGY_HOOKS
    if hooks_file.exists():
        sys.exit(f"Steps need {AGY_HOOKS} on Antigravity, but this repo or arm already has one (clone in {clone})")
    stop_at = last + 1 if last + 1 < len(steps) else None
    config = out / "hook.json"
    config.write_text(json.dumps({
        "out": str(out), "clone": str(clone), "steps": steps, "stop_at": stop_at, "freeze": freeze,
        **({"conversation": session} if session else {}),
    }))
    hook = [{"type": "command", "timeout": 600,
             "command": shlex.join([sys.executable, str(SRC / "freeze_hook.py"), str(config)])}]
    hooks = {
        "PreToolUse": [{"matcher": "invoke_subagent", "hooks": hook}],
        "PostInvocation": hook,
    }
    if stop_at is not None and "starts" not in steps[stop_at]:
        hooks["PostToolUse"] = [{"matcher": "*", "hooks": hook}]
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(json.dumps({"samsara-freeze": hooks}, indent=2))
    with (clone / ".git/info/exclude").open("a") as hidden:
        hidden.write(f"/{AGY_HOOKS}\n")


def read_signals(out):
    log = out / "signals.jsonl"
    return read_events(log) if log.exists() else []


def cut_transcript(signal):
    """Return the session's transcript up to the reply that called the subagent, without its running cost."""
    lines = Path(signal["transcript"]).read_text().splitlines()
    replies = {}  # the first line of each reply: one reply can span several lines
    for number, line in enumerate(lines):
        event = json.loads(line)
        if event["type"] != "assistant":
            continue
        first = replies.setdefault(event["message"]["id"], number)
        if any(block.get("id") == signal["tool_use"] for block in event["message"]["content"]):
            # Without the cost line, a resumed session counts only its own cost.
            return [kept for kept in lines[:first] if json.loads(kept)["type"] != "cost-state"]
    raise RuntimeError(f"no call {signal['tool_use']} in {signal['transcript']}")


def case_version(case, task):
    return {"base_commit": case["base_commit"], "task": hashlib.sha256(task.encode()).hexdigest()[:12]}


def claude_version():
    return subprocess.run(["claude", "--version"], text=True, stdout=subprocess.PIPE).stdout.strip()


def agy_version():
    return subprocess.run(["agy", "--version"], text=True, stdout=subprocess.PIPE).stdout.strip()


def agent_version(agent):
    return agy_version() if agent == "agy" else claude_version()


def finish_freezes(out, run_id, clone, start, steps, version, plan, agent, streams):
    """Complete what the hook copied during a full run, so that `freeze` can accept it."""
    folder = out / "freezes"
    for signal in read_signals(out):
        frozen = folder / str(signal.get("step"))
        if signal["signal"] != "start" or (frozen / "session.json").exists():
            continue
        if agent == "agy":
            (frozen / "session.json").write_text(json.dumps({**signal, "usage": agy_usage_before(streams, signal.get("step_idx"))}))
        else:
            (frozen / "session.jsonl").write_text("\n".join(cut_transcript(signal)) + "\n")
            (frozen / "session.json").write_text(json.dumps(signal))
    marker = "conv.db" if agent == "agy" else "session.jsonl"
    missing = [step["name"] for position, step in enumerate(steps)
               if "starts" in step and not (folder / str(position) / marker).exists()]
    if missing:
        print("Not frozen, because these steps never started:", ", ".join(missing), file=sys.stderr)
        return
    folder.mkdir(exist_ok=True)
    (folder / "plan.md").write_text(plan)
    (folder / "freeze.json").write_text(json.dumps({  # last: it marks the freeze as complete
        "run": run_id, "clone": str(clone), "start": start, "steps": [step["name"] for step in steps],
        "agent": agent, "agent_version": agent_version(agent), **version}, indent=2))


def load_freeze(case_name, version, agent, resumed):
    """Return (folder, freeze.json) of the case's accepted freeze."""
    folder = FREEZES / case_name
    if not (folder / "freeze.json").exists():
        sys.exit(f"{case_name} has no freeze. Do a full run, then accept it: samsara.py freeze <run>")
    frozen = json.loads((folder / "freeze.json").read_text())
    if any(frozen[key] != value for key, value in version.items()):
        sys.exit(f"The task or base commit of {case_name} changed since its freeze ({frozen['run']}). Redo the freeze.")
    frozen_agent = frozen.get("agent", "claude")
    if resumed:
        if frozen_agent != agent:
            sys.exit(f"{case_name} was frozen with {frozen_agent}, not {agent}. Redo the freeze with {agent}.")
        frozen_ver = frozen.get("agent_version", frozen.get("claude"))
        now_ver = agent_version(agent)
        if frozen_ver != now_ver:
            print(f"Warning: frozen with {agent} {frozen_ver}, now {now_ver}", file=sys.stderr)
    return folder, frozen


def restore(folder, frozen, position, arm, agent, env):
    """Put a frozen step back where it was, with the arm's current setup. Return (clone, session id, frozen usage)."""
    step = folder / str(position)
    if not step.exists():
        sys.exit(f"The freeze has no step {position}. It has: {', '.join(frozen['steps'])}")
    # The same path as before, because the session is full of it. So only one run at a time can use it.
    clone = Path(frozen["clone"])
    if clone.exists():
        sys.exit(f"{clone} is in use by another run from this freeze. If that run failed, delete the folder.")
    print("Restoring", clone)
    clone.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=auto", step / "files", clone], check=True)
    if agent == "agy":
        (clone / AGY_HOOKS).unlink()  # of the full run
    install_arm(clone, arm, agent, env)
    signal = json.loads((step / "session.json").read_text())
    if agent == "agy":
        cid = signal["session"]
        agy_home = Path(env.get("AGY_HOME", Path.home() / ".gemini/antigravity-cli"))
        live_db = agy_home / "conversations" / f"{cid}.db"
        live_db.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            Path(f"{live_db}{suffix}").unlink(missing_ok=True)
        shutil.copy2(step / "conv.db", live_db)
        live_brain = agy_home / "brain" / cid
        if live_brain.exists():
            shutil.rmtree(live_brain)
        if (step / "brain").exists():
            live_brain.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cp", "-a", "--reflink=auto", step / "brain", live_brain], check=True)
        return clone, cid, signal.get("usage", {})
    session = str(uuid.uuid4())
    transcript = Path(signal["transcript"]).with_name(f"{session}.jsonl")
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text((step / "session.jsonl").read_text().replace(signal["session"], session))
    if (step / "tool-results").exists():
        shutil.copytree(step / "tool-results", transcript.with_suffix("") / "tool-results")
    return clone, session, {}


def accept_freeze(run_ref):
    """Make a full run the case's freeze, in place of the old one."""
    out = find_run(run_ref)
    if not (out / "freezes/freeze.json").exists():
        sys.exit(f"{run_ref} has nothing to freeze: it must be a full run of an arm with steps, not accepted before")
    target = FREEZES / out.parent.name
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        print("Replacing", json.loads((target / "freeze.json").read_text())["run"])
        shutil.rmtree(target)
    shutil.move(out / "freezes", target)
    print("Frozen:", target)


# --- Runs ---

def run(case_name, arm_name, judge_model, agent=None, model=None, first=None, last=None):
    folder = case_folder(case_name)
    case = json.loads((folder / "case.json").read_text())
    task = (folder / "task.md").read_text()
    answers = (folder / "answers.md").read_text() if (folder / "answers.md").exists() else None
    arm = json.loads((ROOT / "arms" / f"{arm_name}.json").read_text())
    if "run_cmd" in arm:
        if agent or model:
            sys.exit(f"Arm {arm_name} defines run_cmd and cannot take --agent or --model.")
        agent = "agy" if arm["run_cmd"].lstrip().startswith("agy ") else "claude"
    else:
        own_agent = arm.get("agent", "claude")
        agent = agent or own_agent
        model = model or (arm.get("model") if agent == own_agent else None)
    steps, version = arm.get("steps", []), case_version(case, task)
    if (first or last) and not steps:
        sys.exit(f"Arm {arm_name} has no steps")
    if steps and "prompt_prefix" in arm:
        sys.exit(f"Arm {arm_name} has steps, so its opening words belong in their prompt, not in prompt_prefix")
    if steps and "run_cmd" in arm and '"$@"' not in arm["run_cmd"]:
        sys.exit(f'Arm {arm_name} has steps, so its run_cmd must pass "$@" to the agent')
    if case.get("gaps") and not answers:
        sys.exit(f"{case_name} lists gaps, so it needs answers.md")
    begin = step_position(steps, first) if first else 0
    end = step_position(steps, last) if last else len(steps) - 1
    if steps and begin > end:
        sys.exit(f"{steps[begin]['name']} comes after {steps[end]['name']}")
    full = begin == 0 and end == len(steps) - 1
    resumed = begin > 0 and "starts" in steps[begin]
    kind = steps[end].get("judge", "code") if steps else "code"  # what the last step leaves to judge

    run_id = f"{case_name}/{arm_name}--{time.strftime('%Y%m%d-%H%M%S')}"
    # The clone path can show up in check output, which the code judge reads, so it leaves out the arm.
    out, clone = RUNS / run_id, CLONES / run_id.split("--")[-1]
    env = {**os.environ, "PROMPT": task, "WORKSPACE": str(ROOT.parent),
           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}  # wait for background subagents, however long
    freeze_folder, frozen = load_freeze(case_name, version, agent, resumed) if begin else (None, None)
    session, frozen_usage = None, {}
    if resumed:
        clone, session, frozen_usage = restore(freeze_folder, frozen, begin, arm, agent, env)
        start, messages = frozen["start"], ["Continue."]
    else:
        start, messages = set_up(clone, case_name, case, arm, agent, env), [task]
        if steps:
            plan = (freeze_folder / "plan.md").read_text() if begin else ""
            messages = [Template(steps[begin]["prompt"]).substitute(TASK=task, PLAN=plan)]
            if begin == 0 and answers:
                # A message that starts with "-", as a list of answers does, would be read as a command-line option.
                messages.append(f"My answers:\n\n{answers}")
    out.mkdir(parents=True)

    settings = []
    if steps:
        if agent == "agy":
            install_agy_hooks(out, clone, steps, end, full, session)
        else:
            settings = ["--settings", hook_settings(out, clone, steps, end, full)]
    seconds, turns, streams, traces = 0, [], [], []
    for turn, message in enumerate(messages, 1):
        print(f"Running {arm_name} ({agent})" + (f", message {turn}" if len(messages) > 1 else ""))
        streams.append(out / ("stream.jsonl" if turn == 1 else f"stream{turn}.jsonl"))
        resume = (["--conversation", session] if agent == "agy" else ["--resume", session]) if session else []
        seconds += run_agent(arm, agent, model, message, clone, env, streams[-1], *resume, *settings)
        metrics, trace = read_stream(streams[-1])
        turns.append(metrics)
        traces.append(trace)
        session = stream_session(streams[-1]) if steps else None
        if any(signal["signal"] == "stop" for signal in read_signals(out)):
            break
    if steps and agent == "agy":
        (clone / AGY_HOOKS).unlink(missing_ok=True)  # the project's checks may read every file
    (out / "trace.md").write_text("\n\n".join(traces))
    # After a resume, cost and tokens already include the earlier messages. The rest is counted from each stream.
    metrics = {**turns[-1], **{name: sum(turn[name] for turn in turns) for name in ("subagents", "tool_calls", "tool_errors")}}
    for key, value in frozen_usage.items():
        if key in metrics:
            metrics[key] = max(0, metrics[key] - value)
    if agent == "agy":
        metrics.update({name: metrics[name] + value for name, value in agy_subagent_numbers(streams).items()})

    signals = read_signals(out)
    started = [signal["step"] for signal in signals if signal["signal"] == "start"]
    if resumed and begin not in started:
        sys.exit(f"The agent never started {steps[begin]['name']} (see {out / 'trace.md'}, clone in {clone})")
    used_model = model or stream_model(streams[0])
    about = {"agent": agent, **({"model": used_model} if used_model else {})}
    if steps and not full:
        about["steps"] = steps[begin]["name"] + (f" to {steps[end]['name']}" if end > begin else "")
        if begin:
            about["freeze"] = frozen["run"].split("/")[-1]
        stopped = any(signal["signal"] == "stop" for signal in signals)
        if end < len(steps) - 1 and not stopped:
            about["stopped"] = f"no: {steps[end + 1]['name']} never started"
        if stopped and "starts" in steps[end + 1]:  # the refused call isn't the agent's work or its mistake
            metrics.update({name: metrics[name] - 1 for name in ("subagents", "tool_calls", "tool_errors")})
    missing = [step["name"] for position, step in enumerate(steps[begin:end + 1], begin)
               if "starts" in step and position not in started]
    if missing:
        about["incomplete"] = f"{', '.join(missing)} never started"
    plan = ""
    if steps and begin == 0:
        # Up to the first step or the stop: a stopped agent may add a closing message.
        before = (signals[0].get("step_idx") if agent == "agy" else signals[0]["tool_use"]) if signals else None
        plan = longest_message(streams[-1], before)
        (out / "plan.md").write_text(plan)
    elif freeze_folder and (freeze_folder / "plan.md").exists():
        plan = (freeze_folder / "plan.md").read_text()
        (out / "plan.md").write_text(plan)

    git(clone, "add", "-A")
    # -W shows whole functions: the judge misses bugs in code it cannot see.
    diff = git(clone, "diff", "--cached", "-W", start)
    (out / "diff.patch").write_text(diff)
    numbers = {**about, "seconds": seconds, **metrics,
               "diff": git(clone, "diff", "--cached", "--shortstat", start).strip()}

    if kind == "plan":
        first_res = last_result(streams[0])
        questions = first_res.get("result") or first_res.get("response") or longest_message(streams[0])
        (out / "questions.md").write_text(questions)
        numbers = {"mode": "plan", **numbers, "plan_words": len(plan.split())}
        write_plan_report(out, run_id, numbers, ["Not judged yet."])
        print("Judging")
        try:
            verdict, details = judge_plan(judge_model, task, answers, case.get("gaps", []), questions, plan)
        except Exception as error:
            print(f"Judge failed: {error}", file=sys.stderr)
            write_plan_report(out, run_id, numbers, [f"Judge failed: {error}"])
        else:
            write_plan_report(out, run_id, {**numbers, **verdict}, details)
    elif kind == "red":
        print("Checking")
        commands = case.get("checks", [])
        passed, _ = run_checks(commands, clone, env, out / "checks.txt")
        checks = read_red_checks(out)
        numbers = {"mode": "red", **numbers, "checks": f"{passed}/{len(commands)}"}
        write_red_report(out, run_id, numbers, checks)
        print("Judging")
        try:
            verdict, details = judge_red(judge_model, task, plan, red_notes(case, folder, plan), checks, diff)
        except Exception as error:
            print(f"Judge failed: {error}", file=sys.stderr)
            write_red_report(out, run_id, numbers, checks, judge_error=error)
        else:
            write_red_report(out, run_id, {**numbers, **verdict}, checks, details=details)
    else:
        print("Checking")
        commands = case.get("checks", [])
        passed, checks = run_checks(commands, clone, env, out / "checks.txt")
        numbers["checks"] = f"{passed}/{len(commands)}"
        if kind == "none":
            numbers = {"mode": "none", **numbers}
        write_report(out, run_id, numbers, checks)
        if kind == "code":
            print("Judging")
            try:
                verdict = judge_code(judge_model, task, case.get("judge_notes", ""), checks, diff)
            except Exception as error:
                print(f"Judge failed: {error}", file=sys.stderr)
                write_report(out, run_id, numbers, checks, judge_error=error)
            else:
                numbers.update({
                    **verdict["scores"],
                    "judge": JUDGES[judge_model][1],
                    "code_rubric": hashlib.sha256((SRC / "judge-code.md").read_bytes()).hexdigest()[:12],
                })
                write_report(out, run_id, numbers, checks, verdict=verdict)
    if full and any("starts" in step for step in steps):
        finish_freezes(out, run_id, clone, start, steps, version, plan, agent, streams)
    shutil.rmtree(clone)
    print(out / "report.md")


def judge_plan(model, task, answers, gaps, questions, plan):
    """Judge the two replies apart: the answers and the plan reveal gaps the agent never asked about."""
    names = [f"gap_{number}" for number in range(1, len(gaps) + 1)]
    task, listed = f"# Task\n\n{task}", "# Open decisions\n\n" + "\n".join(map("- {}: {}".format, names, gaps))
    asked = ask_judge(model, fields({
        "gaps": fields({name: fields({"quote": TEXT, "status": {"enum": ["asked", "assumed", "missed"]}})
                        for name in names}),
        "unnecessary_questions": TEXTS,
    }), "judge-questions.md", task, listed, f"# Reply\n\n{questions}") if gaps else None
    planned = ask_judge(model, fields({
        "plan_shown": YES_NO,
        "gaps": fields({name: fields({"note": TEXT, "followed": YES_NO}) for name in names}),
        "failures": fields({name: fields({"note": TEXT, "status": {"enum": ["covered", "missing", "not_applicable"]}})
                            for name in FAILURES}),
        "misses": TEXTS,
        "summary": TEXT,
    }), "judge-plan.md", task, *([listed, f"# Answers\n\n{answers}"] if gaps else []), f"# Reply\n\n{plan}")

    followed = [planned["gaps"][name] for name in names]
    failures = [failure["status"] for failure in planned["failures"].values()]
    rubrics = b"".join((SRC / name).read_bytes() for name in ("judge-questions.md", "judge-plan.md"))
    numbers = {
        **({"gaps_asked": f"{sum(asked['gaps'][name]['status'] == 'asked' for name in names)}/{len(gaps)}",
            "unnecessary_questions": len(asked["unnecessary_questions"])} if gaps else {}),
        "plan_shown": planned["plan_shown"],
        **({"answers_followed": f"{sum(gap['followed'] for gap in followed)}/{len(gaps)}"} if gaps else {}),
        "failures_covered": f"{failures.count('covered')}/{len(failures) - failures.count('not_applicable')}",
        "plan_misses": len(planned["misses"]),
        "judge": JUDGES[model][1],
        "plan_rubric": hashlib.sha256(rubrics).hexdigest()[:12],
    }
    details = [*(["## Questions", "",
                  *(f"- {asked['gaps'][name]['status']}: {gap}" for gap, name in zip(gaps, names)),
                  *(f"- unnecessary: {question}" for question in asked["unnecessary_questions"]), ""] if gaps else []),
               "## Plan", "", planned["summary"], "",
               *(f"- answer followed: {gap}" if found["followed"] else f"- answer NOT followed: {gap} ({found['note']})"
                 for gap, found in zip(gaps, followed)),
               *(f"- {name} {found['status']}: {found['note']}" for name, found in planned["failures"].items()),
               *(f"- misses: {miss}" for miss in planned["misses"])]
    return numbers, details


def write_plan_report(out, run_id, numbers, details):
    (out / "run.json").write_text(json.dumps(numbers, indent=2))
    report = [f"# {run_id}", "", *(f"- {k}: {v}" for k, v in numbers.items()), "", *details, ""]
    (out / "report.md").write_text("\n".join(report))


def red_notes(case, folder, plan):
    parts = [case.get("judge_notes", "")]
    answers = folder / "answers.md"
    if not plan and answers.exists():
        parts.append(f"## Answers\n\n{answers.read_text()}")
    return "\n\n".join(part for part in parts if part.strip())


def judge_red(model, task, plan, notes, checks, diff):
    """Judge the red-phase test diff and check output against the task (and settled plan, if any)."""
    schema = fields({  # Findings come first so checks and misses follow from them.
        "findings": TEXTS,
        "checks": fields({name: YES_NO for name in RED_CHECKS}),
        "misses": TEXTS,
        "summary": TEXT,
    })
    sections = [f"# Task\n\n{task}"]
    if plan:
        sections.append(f"# Settled plan\n\n{plan}")
    if notes:
        sections.append(f"# Notes\n\n{notes}")
    sections += [f"# Check results\n\n{checks}", f"# Diff\n\n{diff}"]
    verdict = ask_judge(model, schema, "judge-red.md", *sections)
    numbers = {
        **verdict["checks"],
        "red_misses": len(verdict["misses"]),
        "judge": JUDGES[model][1],
        "red_rubric": hashlib.sha256((SRC / "judge-red.md").read_bytes()).hexdigest()[:12],
    }
    failed = [name for name, yes in verdict["checks"].items() if not yes]
    details = [
        "## Red", "", verdict["summary"], "",
        *(f"- no to {name}" for name in failed),
        *(f"- misses: {miss}" for miss in verdict["misses"]),
        *(f"- {finding}" for finding in verdict["findings"]),
    ]
    return numbers, details


def write_red_report(out, run_id, numbers, checks, details=None, judge_error=None):
    (out / "run.json").write_text(json.dumps(numbers, indent=2))
    report = [f"# {run_id}", "", *(f"- {k}: {v}" for k, v in numbers.items())]
    if details:
        report += ["", *details]
    elif judge_error:
        report += ["", "## Red", "", f"Judge failed: {judge_error}"]
    report += ["", "## Checks", "", "```", checks + "```", ""]
    (out / "report.md").write_text("\n".join(report))


def find_run(run_ref):
    out = Path(run_ref)
    return (out if out.exists() else RUNS / run_ref).resolve()


def rejudge(run_ref, judge_model):
    out = find_run(run_ref)
    if not (out / "run.json").exists() or not (out / "diff.patch").exists():
        sys.exit(f"Not a run folder: {run_ref}")
    case_name = out.parent.name
    numbers = json.loads((out / "run.json").read_text())
    folder = case_folder(case_name)
    case = json.loads((folder / "case.json").read_text())
    prompt = (folder / "task.md").read_text()
    if numbers.get("mode") == "none":
        sys.exit(f"{run_ref} stopped at a step that isn't judged")
    if numbers.get("mode") == "plan":
        run_id = f"{case_name}/{out.name}"
        print("Judging", run_id)
        answers = (folder / "answers.md").read_text() if case.get("gaps") else None
        verdict, details = judge_plan(judge_model, prompt, answers, case.get("gaps", []),
                                      (out / "questions.md").read_text(), (out / "plan.md").read_text())
        write_plan_report(out, run_id, {**numbers, **verdict}, details)
        print(out / "report.md")
        return
    if numbers.get("mode") == "red":
        run_id = f"{case_name}/{out.name}"
        print("Judging", run_id)
        plan = (out / "plan.md").read_text() if (out / "plan.md").exists() else ""
        checks = read_red_checks(out)
        diff = (out / "diff.patch").read_text()
        verdict, details = judge_red(judge_model, prompt, plan, red_notes(case, folder, plan), checks, diff)
        write_red_report(out, run_id, {**numbers, **verdict}, checks, details=details)
        print(out / "report.md")
        return
    checks = read_checks(out)
    diff = (out / "diff.patch").read_text()
    run_id = f"{case_name}/{out.name}"
    print("Judging", run_id)
    verdict = judge_code(judge_model, prompt, case.get("judge_notes", ""), checks, diff)
    numbers.update({
        **verdict["scores"],
        "judge": JUDGES[judge_model][1],
        "code_rubric": hashlib.sha256((SRC / "judge-code.md").read_bytes()).hexdigest()[:12],
    })
    write_report(out, run_id, numbers, checks, verdict=verdict)
    print(out / "report.md")


# What `list <case>` shows for each kind of run: column title and key in run.json.
COLUMNS = {
    "code": [("steps", "steps"), ("checks", "checks"), ("corr", "correctness"), ("tests", "tests"), ("fit", "fit"), ("clar", "clarity"),
             ("judge", "judge"), ("incomplete", "incomplete")],
    "plan": [("gaps", "gaps_asked"), ("unneeded", "unnecessary_questions"), ("shown", "plan_shown"),
             ("answers", "answers_followed"), ("failures", "failures_covered"), ("misses", "plan_misses"),
             ("words", "plan_words"), ("judge", "judge")],
    "red": [("steps", "steps"), ("checks", "checks"), ("tests_only", "tests_only"), ("right_fail", "right_failure"),
            ("broken", "updates_broken_tests"), ("behavior", "behavior_focused"), ("isolated", "isolated"),
            ("misses", "red_misses"), ("judge", "judge")],
}


def list_all(case_name=None):
    if case_name:
        paths = sorted((RUNS / case_name).glob("*/run.json"), key=lambda p: p.stat().st_mtime)
        if not paths:
            sys.exit(f"No runs for {case_name}")
        rows = {"code": [], "plan": [], "red": []}
        for path in paths:
            d = json.loads(path.read_text())
            sec = d.get("seconds")
            mode = d.get("mode") if d.get("mode") in rows else "code"
            rows[mode].append([
                path.parent.name,
                f"{sec // 60}m{sec % 60:02d}s" if isinstance(sec, int) else "-",
                f"${d['cost_usd']:.2f}" if "cost_usd" in d else "-",
                *(str(d.get(key, "-")) for _, key in COLUMNS[mode])])
        # Separate tables, because code, plan and red results can't be compared.
        for mode, found in rows.items():
            if found:
                table = [["run", "time", "cost", *(name for name, _ in COLUMNS[mode])], *found]
                widths = [max(map(len, column)) for column in zip(*table)]
                print(*("  ".join(map(str.ljust, row, widths)).rstrip() for row in table), sep="\n", end="\n\n")
        return
    for kind in ("cases", "private-cases"):
        print(f"{kind}:", *sorted(p.parent.name for p in ROOT.glob(f"{kind}/*/case.json")))
    for path in sorted(FREEZES.glob("*/freeze.json")):
        print("freeze:", json.loads(path.read_text())["run"])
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
    run_parser.add_argument("--from", dest="first", metavar="STEP", help="start at this step, from the case's freeze")
    run_parser.add_argument("--to", dest="last", metavar="STEP", help="stop when this step is done")
    run_parser.add_argument("--agent", choices=AGENTS, help="agent for declarative arms (default: claude)")
    run_parser.add_argument("--model", help="model override for declarative arms")
    add_judge_flag(run_parser)
    rejudge_parser = commands.add_parser("rejudge", help="re-run the judge on a saved run")
    rejudge_parser.add_argument("run", help="run folder path or <case>/<arm>--<time>")
    add_judge_flag(rejudge_parser)
    freeze_parser = commands.add_parser("freeze", help="accept a full run as its case's freeze, replacing the old one")
    freeze_parser.add_argument("run", help="run folder path or <case>/<arm>--<time>")
    list_parser = commands.add_parser("list", help="show cases, arms and recent runs")
    list_parser.add_argument("case", nargs="?", help="show a table of runs for one case")
    args = parser.parse_args()
    if args.command == "run":
        run(args.case, args.arm, args.judge_model, args.agent, args.model, args.first, args.last)
    elif args.command == "freeze":
        accept_freeze(args.run)
    elif args.command == "rejudge":
        rejudge(args.run, args.judge_model)
    else:
        list_all(args.case)
