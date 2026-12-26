"""Record a real Claude Code session: what it left behind, what it cost, and what changed afterwards."""
import argparse, json, re, shutil, sys, time
from datetime import datetime
from pathlib import Path

from samsara import ROOT, RUNS, git, token_counts

KARMA = RUNS / "karma"
PROJECTS = Path.home() / ".claude" / "projects"
# Ends every task made from a session, because nobody is there to answer in a test run.
HEADLESS = ("Work only in this checkout. Don't ask questions: decide, and list your decisions at the end. "
            "Don't push.")


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def session_files(folder):
    """Find the sessions that worked in this folder, wherever they were opened.

    Returns {path: (tool calls in the folder, all tool calls)}, the most calls in the folder first.
    A call counts if it ran from the folder or names it. Paths may start with ~, so home is left out.
    """
    home = f"{Path.home()}/"
    inside = re.compile(re.escape(str(folder).removeprefix(home)) + r"(?![\w.-])")
    # Claude Code names a folder's transcripts after its path, with - for every other character.
    own = PROJECTS / re.sub(r"[^a-zA-Z0-9]", "-", str(folder))
    found = {}
    for path in PROJECTS.glob("*/*.jsonl"):
        if path.parent != own and not inside.search(path.read_text(errors="replace")):
            continue
        calls = {}
        for entry in read(path):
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
    for entry in entries + [entry for agent in agents for entry in read(agent)]:
        content = (entry.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block["type"] == "tool_use":
                calls.add(block["id"])
            elif block["type"] == "tool_result" and block.get("is_error"):
                errors.add(block["tool_use_id"])
    used = totals["modelUsage"]
    return {
        "cost_usd": totals["totalCostUSD"],
        **token_counts(used),
        "working_seconds": (totals["totalAPIDuration"] + totals["totalToolDuration"]) / 1000,
        "subagents": len(agents), "tool_calls": len(calls), "tool_errors": len(errors),
        **{f"cost of {name}": model["costUSD"] for name, model in used.items()},
    }


def add_up(sessions, saved):
    """Sum the sessions, minus what `save` already counted for them."""
    # Older records have only output tokens. Without a count to subtract, leave that number out.
    unknown = {name for session, values in sessions.items() if session in saved
               for name in values if name.endswith("_tokens") and name not in saved[session]}
    total = {}
    for session, values in sessions.items():
        for name, value in values.items():
            if name in unknown:
                continue
            total[name] = total.get(name, 0) + value - saved.get(session, {}).get(name, 0)
    return {name: round(value, 3) for name, value in total.items() if value or not name.startswith("cost of")}


def load_sessions(folder, ids):
    files = {path.stem: path for path in session_files(folder)}
    if missing := [session for session in ids if session not in files]:
        sys.exit(f"No work in {folder} by: {', '.join(missing)}")
    return {session: (files[session], read(files[session])) for session in ids}


def commit(folder, message):
    git(folder, "add", "-A")
    if git(folder, "diff", "--cached", "--name-only"):
        git(folder, "commit", "-q", "--no-verify", "-m", message)
    return git(folder, "rev-parse", "HEAD").strip()


def starting_point(folder):
    branch = git(folder, "branch", "--show-current").strip()
    log = git(folder, "reflog", "show", "--format=%H %gs", branch).splitlines() if branch else []
    if not log or "branch: Created from" not in log[-1]:
        sys.exit("Git doesn't remember where this branch started. Pass --base <commit>.")
    print("Started at", git(folder, "log", "-1", "--format=%h %s", log[-1].split()[0]).strip(),
          f"({log[-1].split(': ')[-1]})")
    return log[-1].split()[0]


def record(out, karma, part, before, sessions, since=0):
    """Commit, then write one part (`save` or `close`) of the record."""
    folder = karma["folder"]
    prefix = "" if part == "save" else "after-"
    values = {session: numbers(*loaded) for session, loaded in sessions.items()}
    texts = [text for session, (_, entries) in sessions.items()
             for text in messages(entries, since if session in karma.get("save", {}).get("sessions", {}) else 0)]
    after = commit(folder, f"{out.name} {part}")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    git(folder, "diff", "-W", f"--output={out / ('diff.patch' if part == 'save' else 'after.patch')}", before, after)
    (out / f"{prefix}messages.md").write_text("\n".join(texts))
    for session, (path, _) in sessions.items():
        (out / "transcripts").mkdir(exist_ok=True)
        shutil.copy2(path, out / "transcripts")
        if path.with_suffix("").is_dir():
            shutil.copytree(path.with_suffix(""), out / "transcripts" / session, dirs_exist_ok=True)
    karma[part] = {
        "time": time.time(), "from": before, "to": after,
        "diff": git(folder, "diff", "--shortstat", before, after).strip() or "no changes",
        "messages": len(texts),
        "total": add_up(values, karma.get("save", {}).get("sessions", {})), "sessions": values,
    }
    (out / "karma.json").write_text(json.dumps(karma, indent=2))
    report = [f"# {out.name}", "", f"Folder: {folder}"]
    for key, title in (("save", "The session"), ("close", "Changes after save")):
        if key in karma:
            data = karma[key]
            report += ["", f"## {title}", "", f"- commits: {data['from'][:9]} to {data['to'][:9]}",
                       f"- sessions: {', '.join(data['sessions']) or 'none'}", f"- diff: {data['diff']}",
                       f"- messages from you: {data['messages']}",
                       *(f"- {name}: {value}" for name, value in data["total"].items())]
    if (out / "note.md").exists():
        report += ["", "## Your note", "", (out / "note.md").read_text()]
    (out / "report.md").write_text("\n".join(report) + "\n")
    print(out / "report.md")


def sessions(args):
    for path, (here, calls) in session_files(args.folder).items():
        titles = {entry["type"]: entry for entry in read(path) if entry["type"] in ("ai-title", "custom-title")}
        title = titles.get("custom-title", {}).get("customTitle") or titles.get("ai-title", {}).get("aiTitle")
        print(path.stem, time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime)),
              f"{here} of {calls} tool calls here:", title or "(no title)")


def save(args):
    out = KARMA / args.karma_id
    if not re.fullmatch(r"karma-[\w.-]+", args.karma_id):
        sys.exit("A karma ID looks like karma-<project>-<feature>.")
    if out.exists():
        sys.exit(f"{args.karma_id} is already saved.")
    base = git(args.folder, "rev-parse", args.base).strip() if args.base else starting_point(args.folder)
    # The repo itself, because a worktree may be gone by the time this becomes a case.
    repo = git(args.folder, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    record(out, {"folder": str(args.folder), "repo": repo}, "save", base, load_sessions(args.folder, args.session))


def close(args):
    out = KARMA / args.karma_id
    if not (out / "karma.json").exists():
        sys.exit(f"{args.karma_id} is not saved. See list-active.")
    karma = json.loads((out / "karma.json").read_text())
    if "close" in karma:
        sys.exit(f"{args.karma_id} is already closed.")
    loaded = load_sessions(Path(karma["folder"]), args.session)
    if args.note:
        (out / "note.md").write_text(args.note)
    record(out, karma, "close", karma["save"]["to"], loaded, karma["save"]["time"])


def case(args):
    """Draft a private case: same repo, same starting commit, your messages as the task."""
    saved = KARMA / args.karma_id
    if not (saved / "karma.json").exists():
        sys.exit(f"{args.karma_id} is not saved.")
    name = args.karma_id.removeprefix("karma-")
    for kind in ("private-cases", "cases"):
        if (ROOT / kind / name).exists():
            sys.exit(f"{kind}/{name} already exists.")
    karma = json.loads((saved / "karma.json").read_text())
    draft = {"repo": karma["repo"], "base_commit": karma["save"]["from"]}
    if args.setup:
        draft["setup"] = args.setup
    draft["checks"] = args.check
    if (saved / "note.md").exists():
        draft["judge_notes"] = (saved / "note.md").read_text()
    task = re.sub(r"^## \d{4}-\d\d-\d\dT\S+\n\n", "", (saved / "messages.md").read_text(), flags=re.M)
    out = ROOT / "private-cases" / name
    out.mkdir(parents=True)
    (out / "case.json").write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n")
    (out / "task.md").write_text(f"{task.strip()}\n\n{HEADLESS}\n")
    print(out / "case.json", out / "task.md", sep="\n")


def list_active(args):
    for path in sorted(KARMA.glob("*/karma.json")):
        karma = json.loads(path.read_text())
        if "close" not in karma:
            saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(karma["save"]["time"]))
            print(path.parent.name, karma["folder"], "saved", saved)


if __name__ == "__main__":
    folder = lambda text: Path(text).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser("sessions", help="list the sessions that worked in a folder")
    p.add_argument("folder", type=folder)
    p.set_defaults(run=sessions)
    p = commands.add_parser("save", help="record finished sessions")
    p.add_argument("karma_id")
    p.add_argument("folder", type=folder)
    p.add_argument("session", nargs="+")
    p.add_argument("--base", help="commit the work started from")
    p.set_defaults(run=save)
    p = commands.add_parser("close", help="record what changed since save")
    p.add_argument("karma_id")
    p.add_argument("session", nargs="*", help="leave out if you only edited by hand")
    p.add_argument("--note", help="what was corrected, and why")
    p.set_defaults(run=close)
    p = commands.add_parser("case", help="draft a private Samsara case from a saved record")
    p.add_argument("karma_id")
    p.add_argument("--setup", help="command that prepares a fresh clone")
    p.add_argument("--check", action="append", default=[], help="command that must pass; repeat for more")
    p.set_defaults(run=case)
    p = commands.add_parser("list-active", help="list what is saved but not closed")
    p.set_defaults(run=list_active)
    args = parser.parse_args()
    args.run(args)
