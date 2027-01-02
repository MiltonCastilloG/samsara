"""Discover and parse real Claude Code sessions."""
import json, re, sys
from datetime import datetime
from pathlib import Path

from common import streams

PROJECTS = Path.home() / ".claude" / "projects"


def folder_pattern(folder):
    home = f"{Path.home()}/"
    return re.compile(re.escape(str(folder).removeprefix(home)) + r"(?![\w.-])")


def session_files(folder):
    """Find the sessions that worked in this folder, wherever they were opened.

    Returns {path: (tool calls in the folder, all tool calls)}, the most calls in the folder first.
    A call counts if it ran from the folder or names it. Paths may start with ~, so home is left out.
    """
    inside = folder_pattern(folder)
    # Claude Code names a folder's transcripts after its path, with - for every other character.
    own = PROJECTS / re.sub(r"[^a-zA-Z0-9]", "-", str(folder))
    found = {}
    for path in PROJECTS.glob("*/*.jsonl"):
        if path.parent != own and not inside.search(path.read_text(errors="replace")):
            continue
        calls = {}
        for entry in streams.read_events(path):
            content = (entry.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block["type"] == "tool_use":
                    calls[block["id"]] = bool(inside.search(entry.get("cwd") or "")
                                              or inside.search(json.dumps(block["input"], ensure_ascii=False)))
        if path.parent == own or any(calls.values()):
            found[path] = sum(calls.values()), len(calls)
    return dict(sorted(found.items(), key=lambda item: item[1][0], reverse=True))


def user_text(entry):
    """Return what the user typed in this entry, or None."""
    human = (entry.get("origin") or {}).get("kind", "human") == "human"
    if entry["type"] == "attachment":  # sent while Claude was working
        queued = entry["attachment"]
        human = (queued.get("origin") or {}).get("kind") == "human"
        content = queued.get("prompt") if queued.get("type") == "queued_command" else None
    elif entry["type"] == "user" and not entry.get("isMeta") and not entry.get("isCompactSummary"):
        content = entry["message"]["content"]
    else:
        return None
    if isinstance(content, list):
        if any(block["type"] == "tool_result" for block in content):
            return None
        content = "\n".join(block.get("text", f"[{block['type']}]") for block in content)
    if not human or not content:
        return None
    content = re.sub(r"<system-reminder>.*?</system-reminder>", "", content, flags=re.S).strip()
    if content.startswith(("<command-name>", "<command-message>")):
        content = " ".join(re.findall(r"<command-(?:name|args)>(.*?)</command-", content, re.S)).strip()
    if content.startswith(("<local-command", "<task-notification", "[Request interrupted")):
        return None
    return content or None


def messages(entries, since=0):
    found = []
    for entry in sorted(entries, key=lambda e: e["type"] == "attachment"):
        text = user_text(entry)
        # A message sent while Claude was working can appear a second time, as an attachment.
        if text and not (entry["type"] == "attachment" and any(text == other for _, other in found)):
            found.append((entry["timestamp"], text))
    return [f"## {when}\n\n{text}\n" for when, text in sorted(found)
            if datetime.fromisoformat(when).timestamp() > since]


def numbers(path, entries):
    totals = None
    for entry in entries:
        if entry["type"] == "cost-state":
            totals = entry
        elif entry["type"] in ("user", "assistant"):
            totals = None  # the session went on, so these totals are old
    if not totals:
        sys.exit(f"Session {path.stem} has no final totals. Archive or exit it first, then try again.")
    agents = list(path.with_suffix("").glob("subagents/**/*.jsonl"))
    calls, errors = set(), set()
    for entry in entries + [entry for agent in agents for entry in streams.read_events(agent)]:
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block["type"] == "tool_use":
                calls.add(block["id"])
            elif block["type"] == "tool_result" and block.get("is_error"):
                errors.add(block["tool_use_id"])
    used = totals["modelUsage"]
    return {
        "cost_usd": totals["totalCostUSD"],
        **streams.token_counts(used),
        "working_seconds": (totals["totalAPIDuration"] + totals["totalToolDuration"]) / 1000,
        "subagents": len(agents), "tool_calls": len(calls), "tool_errors": len(errors),
        **{f"cost of {name}": model["costUSD"] for name, model in used.items()},
    }
