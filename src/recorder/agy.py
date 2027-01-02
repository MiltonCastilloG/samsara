"""Discover and parse real Antigravity sessions."""
import contextlib, json, re, sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from common import streams
from recorder.claude import folder_pattern

AGY_DIR = Path.home() / ".gemini" / "antigravity"
AGY_BRAIN = AGY_DIR / "brain"
AGY_DB = AGY_DIR / "conversation_summaries.db"


def agy_summaries():
    """Read Antigravity conversation metadata from its SQLite summary DB (read-only)."""
    if not AGY_DB.exists():
        return {}
    with contextlib.closing(sqlite3.connect(f"file:{AGY_DB}?mode=ro", uri=True)) as con:
        rows = con.execute(
            "SELECT conversation_id, title, workspace_uris, parent_conversation_id FROM conversation_summaries"
        ).fetchall()
    summaries = {}
    for cid, title, uris, parent in rows:
        workspaces = [Path(unquote(urlparse(u).path)).resolve()
                      for u in json.loads(uris or "[]") if isinstance(u, str) and u.startswith("file://")]
        summaries[cid] = {"title": title or "", "workspaces": workspaces, "parent": parent or ""}
    return summaries


def agy_descendants(cid, summaries):
    """Return all descendant subagent conversation IDs for a top-level Antigravity conversation."""
    children = {}
    for sub_id, meta in summaries.items():
        if meta["parent"]:
            children.setdefault(meta["parent"], []).append(sub_id)
    found, queue = [], list(children.get(cid, []))
    while queue:
        sub_id = queue.pop(0)
        if sub_id not in found:
            found.append(sub_id)
            queue.extend(children.get(sub_id, []))
    return found


def agy_session_files(folder):
    """Find top-level Antigravity sessions that worked in this folder."""
    inside = folder_pattern(folder)
    summaries = agy_summaries()
    found = {}
    for path in AGY_BRAIN.glob("*/.system_generated/logs/transcript_full.jsonl"):
        cid = path.parents[2].name
        meta = summaries.get(cid, {"title": "", "workspaces": [], "parent": ""})
        if meta["parent"]:
            continue
        in_workspace = folder in meta["workspaces"]
        if not in_workspace and not inside.search(path.read_text(errors="replace")):
            continue
        here = total = 0
        for entry in streams.read_events(path):
            if entry.get("type") != "PLANNER_RESPONSE":
                continue
            for call in entry.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                total += 1
                if in_workspace or inside.search(json.dumps(call.get("args") or {}, ensure_ascii=False)):
                    here += 1
        if in_workspace or here:
            found[cid] = (path, here, total, meta["title"])
    return dict(sorted(found.items(), key=lambda item: item[1][1], reverse=True))


def agy_user_text(entry):
    """Return what the user typed in an Antigravity transcript entry, or None."""
    if entry.get("type") != "USER_INPUT" or entry.get("source") != "USER_EXPLICIT":
        return None
    content = entry.get("content") or ""
    if match := re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, flags=re.S):
        return match.group(1).strip() or None
    content = re.sub(r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
                     "", content, flags=re.S).strip()
    return content or None


def agy_messages(entries, since=0):
    found = []
    for entry in entries:
        text = agy_user_text(entry)
        when = entry.get("created_at")
        if text and when and datetime.fromisoformat(when).timestamp() > since:
            found.append((when, text))
    return [f"## {when}\n\n{text}\n" for when, text in sorted(found)]


def agy_numbers(cid, entries, summaries):
    sub_ids = agy_descendants(cid, summaries)
    all_entries = list(entries)
    for sub_id in sub_ids:
        sub_path = AGY_BRAIN / sub_id / ".system_generated" / "logs" / "transcript_full.jsonl"
        if sub_path.exists():
            all_entries.extend(streams.read_events(sub_path))
    return {**streams.agy_log_numbers(all_entries), "subagents": len(sub_ids)}
