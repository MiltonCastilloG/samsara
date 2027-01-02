"""Stands in for `agy -p` in the tests: a small test-first workflow with SQLite state and `.agents/hooks.json`."""
import json, os, sqlite3, subprocess, sys, uuid
from pathlib import Path

args = sys.argv[1:]
opts = {}
i = 0
while i < len(args):
    if args[i].startswith("--") and i + 1 < len(args) and not args[i + 1].startswith("-"):
        opts[args[i]] = args[i + 1]
        i += 2
    elif args[i] == "-p" and i + 1 < len(args):
        opts["-p"] = args[i + 1]
        i += 2
    else:
        opts[args[i]] = True
        i += 1

prompt_arg = opts.get("-p", "")
add_dir = opts.get("--add-dir")
message = (Path(add_dir) / "task.md").read_text() if add_dir and (Path(add_dir) / "task.md").exists() else prompt_arg

home = Path(os.environ["FAKE_HOME"])
agy_home = Path(os.environ["AGY_HOME"])
with (home / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps([message, sorted(opts)]) + "\n")

cid = opts.get("--conversation") or str(uuid.uuid4())
model = opts.get("--model") or "gemini-4-neon-medium"

db_path = agy_home / "conversations" / f"{cid}.db"
db_path.parent.mkdir(parents=True, exist_ok=True)
brain_dir = agy_home / "brain" / cid
brain_dir.mkdir(parents=True, exist_ok=True)
(brain_dir / "note.txt").write_text(f"brain:{cid}")

con = sqlite3.connect(db_path)
con.execute("CREATE TABLE IF NOT EXISTS steps (idx INTEGER PRIMARY KEY, name TEXT, tokens INTEGER)")
con.commit()
past = list(con.execute("SELECT idx, name, tokens FROM steps ORDER BY idx"))
next_idx = (past[-1][0] + 1) if past else 0
total_tokens = sum(row[2] for row in past)

hooks_file = Path(".agents/hooks.json")
all_hooks = json.loads(hooks_file.read_text()) if hooks_file.exists() else {}


def emit(event):
    print(json.dumps(event), flush=True)


def run_hooks(event_name, payload, tool=None):
    results = []
    for spec in all_hooks.values():
        if not isinstance(spec, dict) or spec.get("enabled") is False:
            continue
        entries = spec.get(event_name, [])
        handlers = []
        if event_name in ("PreToolUse", "PostToolUse"):
            for group in entries:
                matcher = group.get("matcher", "*")
                if matcher in ("*", ".*", "") or tool in matcher.split("|"):
                    handlers.extend(group.get("hooks", []))
        else:
            handlers.extend(entries)
        for h in handlers:
            said = subprocess.run(h["command"], shell=True, input=json.dumps(payload), text=True, check=True,
                                  stdout=subprocess.PIPE).stdout.strip()
            if said:
                results.append(json.loads(said))
    return results


def record_step(name, tokens):
    global next_idx, total_tokens
    idx = next_idx
    next_idx += 1
    total_tokens += tokens
    con.execute("INSERT INTO steps (idx, name, tokens) VALUES (?, ?, ?)", (idx, name, tokens))
    con.commit()
    return idx


def usage(tokens):
    return {"input_tokens": tokens * 10, "cache_read_tokens": tokens * 5, "output_tokens": tokens * 2, "thinking_tokens": tokens}


emit({"event": "init", "conversation_id": cid, "init": {"model": model}})


def emit_text(text, tokens=10):
    idx = record_step("text", tokens)
    half = max(1, len(text) // 2)
    emit({"event": "step_update", "step_update": {
        "conversation_id": cid, "step_index": idx, "state": "ACTIVE", "step_type": "agent_response", "text_delta": text[:half],
    }})
    emit({"event": "step_update", "step_update": {
        "conversation_id": cid, "step_index": idx, "state": "DONE", "step_type": "agent_response",
        "text_delta": text[half:], "usage": usage(tokens),
    }})
    return idx


def work(step):
    if step == "plan":
        emit_text("THE PLAN: paint it red, and say so when saving fails", tokens=10)
        return True
    if step == "red":
        idx = record_step("red", 10)
        emit({"event": "step_update", "step_update": {
            "conversation_id": cid, "step_index": idx, "state": "DONE", "step_type": "tool",
            "tool_name": "run_command", "tool_info": {"name": "run_command", "parameters": {"CommandLine": "write tests"}},
            "usage": usage(10),
        }})
        Path("red.txt").write_text("test\n")
        run_hooks("PostToolUse", {
            "hookEventName": "PostToolUse", "conversationId": cid, "stepIdx": idx,
            "toolCall": {"id": f"call_{idx}", "name": "run_command", "args": {"CommandLine": "write tests"}},
        }, tool="run_command")
        post = run_hooks("PostInvocation", {"hookEventName": "PostInvocation", "conversationId": cid, "invocationNum": idx})
        return not any(r.get("terminationBehavior") == "terminate" for r in post)

    # Subagent step: green, refactor, review
    idx = next_idx
    called = {"Role": f"{step} step", "Prompt": f"Follow the `flow-{step}` skill. Later comes flow-review."}
    pre = run_hooks("PreToolUse", {
        "hookEventName": "PreToolUse", "conversationId": cid, "stepIdx": idx,
        "toolCall": {"id": f"call_{idx}", "name": "invoke_subagent", "args": called},
    }, tool="invoke_subagent")
    if any(r.get("decision") == "deny" for r in pre):
        emit({"event": "step_update", "step_update": {
            "conversation_id": cid, "step_index": idx, "state": "ERROR", "step_type": "subagent",
            "tool_name": "invoke_subagent", "subagent_info": {"subagents": []},
        }})
        post = run_hooks("PostInvocation", {"hookEventName": "PostInvocation", "conversationId": cid, "invocationNum": idx})
        if any(r.get("terminationBehavior") == "terminate" for r in post):
            return False
        return False

    idx = record_step(step, 10)
    # Simulate a tool call inside the subagent (different conversationId) to verify the hook ignores it.
    run_hooks("PreToolUse", {
        "hookEventName": "PreToolUse", "conversationId": f"sub-{uuid.uuid4().hex[:8]}", "stepIdx": 1,
        "toolCall": {"id": "sub_call", "name": "invoke_subagent", "args": {"Role": "nested", "Prompt": "flow-review"}},
    }, tool="invoke_subagent")
    log = agy_home / "brain" / f"{cid}-{idx}" / "transcript.jsonl"  # a subagent's tokens are only in its own log
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 7, "output_tokens": 3, "tool_calls": [{}, {}]}) + "\n")
    emit({"event": "step_update", "step_update": {
        "conversation_id": cid, "step_index": idx, "state": "DONE", "step_type": "subagent",
        "tool_name": "invoke_subagent", "subagent_info": {"subagents": [{"role": called["Role"], "log_uri": log.as_uri()}]},
        "usage": usage(10),
    }})
    Path(f"{step}.txt").write_text(Path(".agents/skills/flow.md").read_text())
    post = run_hooks("PostInvocation", {"hookEventName": "PostInvocation", "conversationId": cid, "invocationNum": idx})
    return not any(r.get("terminationBehavior") == "terminate" for r in post)


if os.environ.get("FAKE_ASKS") and not past:
    todo, last = [], "Which color?"
else:
    steps, last = ["plan", "red", "green", "refactor", "review"], "done"
    done_steps = {row[1] for row in past if row[1] in steps}
    if "Settled plan" in message:
        todo = steps[1:]
    elif done_steps:
        todo = [s for s in steps[1:] if s not in done_steps]
    else:
        todo = steps

for step in todo:
    if step == os.environ.get("FAKE_QUITS_BEFORE"):
        break
    if not work(step):
        last = ""
        break
if last:
    emit_text(last, tokens=5)

con.close()
emit({"event": "result", "result": {
    "conversation_id": cid, "status": "SUCCESS", "response": last, "usage": usage(total_tokens),
}})
