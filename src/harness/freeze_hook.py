"""Claude Code or Antigravity runs this before each subagent starts and, if asked, after each tool call.

The agent waits for this script, so the files can't change while they are copied.
Usage: freeze_hook.py <config.json>, with the hook event on stdin. `hook_settings` / `install_agy_hooks` in samsara.py writes the config.
"""
import json, os, sqlite3, subprocess, sys
from pathlib import Path


def step_called(steps, text):
    """Position of the step whose `starts` comes first in text, or None."""
    found = [(text.find(step["starts"]), position) for position, step in enumerate(steps)
             if step.get("starts") and step["starts"] in text]
    return min(found)[1] if found else None


def stop(**extra):
    print(json.dumps({"continue": False, "stopReason": "Samsara stopped the run here", **extra}))


def copy_clone(clone, dst):
    subprocess.run(["cp", "-a", "--reflink=auto", clone, dst], check=True)


def handle_agy(config, event):
    out, clone = Path(config["out"]), config["clone"]
    ev, cid = event["hookEventName"], event["conversationId"]
    main_file = out / "conversation_id"
    main_cid = config.get("conversation") or (main_file.read_text().strip() if main_file.exists() else None)
    if main_cid is None:
        main_file.write_text(cid)
        main_cid = cid
    if cid != main_cid:  # a tool call or invocation inside a subagent
        print(json.dumps({"decision": "allow"} if ev == "PreToolUse" else {}))
        return

    log, stop_flag = out / "signals.jsonl", out / "stopped"

    def record(name, **extra):
        with log.open("a") as file:
            file.write(json.dumps({"signal": name, "session": cid, "step_idx": event.get("stepIdx"),
                                   "tool_use": (event.get("toolCall") or {}).get("id"), **extra}) + "\n")

    if ev == "PostInvocation":
        print(json.dumps({"terminationBehavior": "terminate"} if stop_flag.exists() else {}))
        return

    if ev == "PostToolUse":
        changed = subprocess.run(["git", "status", "--porcelain"], cwd=clone, text=True, check=True, stdout=subprocess.PIPE)
        if changed.stdout.strip():
            record("stop")
            stop_flag.write_text("1")
        print("{}")
        return

    args = (event.get("toolCall") or {}).get("args") or {}
    step = step_called(config["steps"], f"{args.get('Role', '')}\n{args.get('Prompt', '')}")
    if step is None:
        print(json.dumps({"decision": "allow"}))
        return
    if step == config["stop_at"]:
        record("stop")
        stop_flag.write_text("1")
        print(json.dumps({"decision": "deny", "reason": "Samsara stopped the run here"}))
        return
    frozen = out / "freezes" / str(step)
    if config["freeze"] and not frozen.exists():  # a step that runs again keeps its first freeze
        agy_home = Path(os.environ.get("AGY_HOME", Path.home() / ".gemini/antigravity-cli"))
        partial = frozen.with_suffix(".partial")
        partial.mkdir(parents=True)
        copy_clone(clone, partial / "files")
        db = agy_home / "conversations" / f"{cid}.db"
        src_con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        dst_con = sqlite3.connect(partial / "conv.db")
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
            src_con.close()
        brain = agy_home / "brain" / cid
        if brain.exists():
            copy_clone(brain, partial / "brain")
        partial.rename(frozen)
    record("start", step=step)
    print(json.dumps({"decision": "allow"}))


def main():
    config, event = json.loads(Path(sys.argv[1]).read_text()), json.load(sys.stdin)
    if "hookEventName" in event:
        handle_agy(config, event)
        return
    if event.get("agent_id"):  # a tool call inside a subagent
        return
    out, clone = Path(config["out"]), config["clone"]
    log = out / "signals.jsonl"

    def record(name, **extra):
        with log.open("a") as file:
            file.write(json.dumps({"signal": name, "session": event["session_id"],
                                   "transcript": event["transcript_path"], "tool_use": event["tool_use_id"], **extra}) + "\n")

    if event["hook_event_name"] == "PostToolUse":
        changed = subprocess.run(["git", "status", "--porcelain"], cwd=clone, text=True, check=True, stdout=subprocess.PIPE)
        if changed.stdout.strip():
            record("stop")
            stop()
        return

    called = event["tool_input"]
    step = step_called(config["steps"], f"{called.get('description', '')}\n{called.get('prompt', '')}")
    if step is None:
        return
    if step == config["stop_at"]:
        record("stop")
        stop(hookSpecificOutput={"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                 "permissionDecisionReason": "Samsara stopped the run here"})
        return
    frozen = out / "freezes" / str(step)
    if config["freeze"] and not frozen.exists():  # a step that runs again keeps its first freeze
        partial = frozen.with_suffix(".partial")
        partial.mkdir(parents=True)
        copy_clone(clone, partial / "files")
        # Long tool results live beside the transcript, and the session may read them again.
        session = Path(event["transcript_path"]).with_suffix("")
        if (session / "tool-results").exists():
            subprocess.run(["cp", "-a", session / "tool-results", partial / "tool-results"], check=True)
        partial.rename(frozen)
    record("start", step=step)


if __name__ == "__main__":
    main()
