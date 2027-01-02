"""Stands in for `claude -p` in the tests: a small test-first workflow that keeps a transcript and runs hooks."""
import json, os, subprocess, sys, uuid
from pathlib import Path

message, options = sys.argv[1], dict(zip(sys.argv[2::2], sys.argv[3::2]))
home = Path(os.environ["FAKE_HOME"])
with (home / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps([message, sorted(options)]) + "\n")
hooks = json.loads(options["--settings"])["hooks"]
session = options.get("--resume") or str(uuid.uuid4())
transcript = home / "projects" / f"{session}.jsonl"
transcript.parent.mkdir(exist_ok=True)
past = [json.loads(line) for line in transcript.read_text().splitlines()] if transcript.exists() else []
cost = sum(event["cost"] for event in past if event["type"] == "cost-state")


def write(event, show=True):
    with transcript.open("a") as file:
        file.write(json.dumps({**event, "sessionId": session}) + "\n")
    if show:
        print(json.dumps(event), flush=True)


def reply(**block):
    write({"type": "assistant", "message": {"id": uuid.uuid4().hex, "content": [block]}})


def allowed(name, tool, tool_input, tool_id):
    event = {"hook_event_name": name, "session_id": session, "transcript_path": str(transcript),
             "tool_name": tool, "tool_input": tool_input, "tool_use_id": tool_id}
    for group in hooks.get(name, []):
        if tool in group.get("matcher", tool).split("|"):
            for hook in group["hooks"]:
                said = subprocess.run(hook["command"], shell=True, input=json.dumps(event), text=True, check=True,
                                      stdout=subprocess.PIPE).stdout
                if said and not json.loads(said)["continue"]:
                    return False
    return True


def work(step):
    global cost
    cost += 1
    tool_id = uuid.uuid4().hex
    if step == "plan":
        reply(type="text", text="THE PLAN: paint it red, and say so when saving fails")
    elif step == "red":
        reply(type="tool_use", id=tool_id, name="Bash", input={"command": "write tests"})
        Path("red.txt").write_text("test\n")
        return allowed("PostToolUse", "Bash", {}, tool_id)
    else:
        called = {"description": f"{step} step", "prompt": f"Follow the `flow-{step}` skill. Later comes flow-review."}
        reply(type="tool_use", id=tool_id, name="Agent", input=called)
        if not allowed("PreToolUse", "Agent", called, tool_id):
            return False
        Path(f"{step}.txt").write_text(Path(".claude/skills/flow.md").read_text())
    return True


if os.environ.get("FAKE_ASKS") and not past:
    todo, last = [], "Which color?"
else:
    steps, last = ["plan", "red", "green", "refactor", "review"], "done"
    # The transcript holds one tool call for each step after the plan.
    done = sum(event["type"] == "assistant" and event["message"]["content"][0]["type"] == "tool_use" for event in past)
    todo = steps[1:] if "Settled plan" in message else steps[1 + done:] if done else steps
write({"type": "user", "message": {"content": message}}, show=False)
for step in todo:
    if not work(step):
        last = ""
        if step == "red":  # as the real one does when a hook stops it after a tool call
            reply(type="text", text="A hook ended the run. " + "Nothing is built yet, so this is what is left. " * 5)
        break
if last:
    reply(type="text", text=last)
write({"type": "cost-state", "cost": cost}, show=False)
used = dict.fromkeys(["inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens"], cost)
print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": cost, "modelUsage": {"m": used},
                  "session_id": session, "result": last}))
