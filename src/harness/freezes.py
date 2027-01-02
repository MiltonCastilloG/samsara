"""Step hooks, freeze capture, restore, and freeze acceptance."""
import hashlib, json, shlex, shutil, subprocess, sys, uuid
from pathlib import Path

from common import paths, streams
from harness import arms

HOOK_SCRIPT = Path(__file__).resolve().with_name("freeze_hook.py")


def write_hook_config(out, clone, steps, last, freeze, session=None):
    """Write hook.json and return (hook entry list, needs_post_tool)."""
    stop_at = last + 1 if last + 1 < len(steps) else None
    config = out / "hook.json"
    config.write_text(json.dumps({
        "out": str(out), "clone": str(clone), "steps": steps, "stop_at": stop_at, "freeze": freeze,
        **({"conversation": session} if session else {}),
    }))
    hook = [{"type": "command", "timeout": 600, "command": shlex.join([sys.executable, str(HOOK_SCRIPT), str(config)])}]
    # Nothing announces a step without `starts` except its first change.
    return hook, stop_at is not None and "starts" not in steps[stop_at]


def hook_settings(out, clone, steps, last, freeze):
    """Write the hook's config. Return Claude Code settings that freeze each step, or stop the run after `last`."""
    hook, needs_post = write_hook_config(out, clone, steps, last, freeze)
    hooks = {"PreToolUse": [{"matcher": "Agent|Task", "hooks": hook}]}
    if needs_post:
        hooks["PostToolUse"] = [{"hooks": hook}]
    return json.dumps({"hooks": hooks})


def install_agy_hooks(out, clone, steps, last, freeze, session=None):
    """Write the hook's config and `.agents/hooks.json`, hidden from git."""
    hooks_file = clone / paths.AGY_HOOKS
    if hooks_file.exists():
        sys.exit(f"Steps need {paths.AGY_HOOKS} on Antigravity, but this repo or arm already has one (clone in {clone})")
    hook, needs_post = write_hook_config(out, clone, steps, last, freeze, session)
    hooks = {"PreToolUse": [{"matcher": "invoke_subagent", "hooks": hook}], "PostInvocation": hook}
    if needs_post:
        hooks["PostToolUse"] = [{"matcher": "*", "hooks": hook}]
    hooks_file.parent.mkdir(parents=True, exist_ok=True)
    hooks_file.write_text(json.dumps({"samsara-freeze": hooks}, indent=2))
    with (clone / ".git/info/exclude").open("a") as hidden:
        hidden.write(f"/{paths.AGY_HOOKS}\n")


def read_signals(out):
    log = out / "signals.jsonl"
    return streams.read_events(log) if log.exists() else []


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
    return {"base_commit": case.base_commit, "task": hashlib.sha256(task.encode()).hexdigest()[:12]}


def finish_freezes(out, run_id, clone, start, steps, version, plan, agent, run_streams):
    """Complete what the hook copied during a full run, so that `freeze` can accept it."""
    folder = out / "freezes"
    for signal in read_signals(out):
        frozen = folder / str(signal.get("step"))
        if signal["signal"] != "start" or (frozen / "session.json").exists():
            continue
        if agent == "agy":
            (frozen / "session.json").write_text(json.dumps({**signal, "usage": streams.agy_usage_before(run_streams, signal.get("step_idx"))}))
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
        "agent": agent, "agent_version": arms.agent_version(agent), **version}, indent=2))


def load_freeze(case_name, version, agent, resumed):
    """Return (folder, freeze.json) of the case's accepted freeze."""
    folder = paths.FREEZES / case_name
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
        now_ver = arms.agent_version(agent)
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
        (clone / paths.AGY_HOOKS).unlink(missing_ok=True)  # of the full run
    arms.install_arm(clone, arm, agent, env)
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
    out = paths.find_run(run_ref)
    if not (out / "freezes/freeze.json").exists():
        sys.exit(f"{run_ref} has nothing to freeze: it must be a full run of an arm with steps, not accepted before")
    target = paths.FREEZES / out.parent.name
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        print("Replacing", json.loads((target / "freeze.json").read_text())["run"])
        shutil.rmtree(target)
    shutil.move(out / "freezes", target)
    print("Frozen:", target)
