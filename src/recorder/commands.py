"""Karma commands: record real sessions, close records, and draft private cases."""
import json, re, shutil, sys, time
from pathlib import Path

from common import paths, streams
from recorder import agy, claude

# Ends every task made from a session, because nobody is there to answer in a test run.
HEADLESS = ("Work only in this checkout. Don't ask questions: decide, and list your decisions at the end. "
            "Don't push.")


def karma_dir():
    return paths.RUNS / "karma"


def add_up(sessions_map, saved):
    """Sum the sessions, minus what `save` already counted for them."""
    # Older records have only output tokens. Without a count to subtract, leave that number out.
    unknown = {name for session, values in sessions_map.items() if session in saved
               for name in values if name.endswith("_tokens") and name not in saved[session]}
    total = {}
    for session, values in sessions_map.items():
        for name, value in values.items():
            if name in unknown:
                continue
            total[name] = total.get(name, 0) + value - saved.get(session, {}).get(name, 0)
    return {name: round(value, 3) for name, value in total.items() if value or not name.startswith("cost of")}


def load_sessions(folder, ids, agent="claude"):
    if agent == "agy":
        files = {cid: path for cid, (path, *_) in agy.agy_session_files(folder).items()}
    else:
        files = {path.stem: path for path in claude.session_files(folder)}
    if missing := [session for session in ids if session not in files]:
        sys.exit(f"No {agent} work in {folder} by: {', '.join(missing)}")
    return {session: (files[session], streams.read_events(files[session])) for session in ids}


def copy_transcripts(agent, session, path, dest, summaries):
    dest.mkdir(exist_ok=True)
    if agent == "agy":
        shutil.copy2(path, dest / f"{session}.jsonl")
        for sub_id in agy.agy_descendants(session, summaries):
            sub_path = agy.AGY_BRAIN / sub_id / ".system_generated" / "logs" / "transcript_full.jsonl"
            if sub_path.exists():
                (dest / session / "subagents").mkdir(parents=True, exist_ok=True)
                shutil.copy2(sub_path, dest / session / "subagents" / f"{sub_id}.jsonl")
    else:
        shutil.copy2(path, dest)
        if path.with_suffix("").is_dir():
            shutil.copytree(path.with_suffix(""), dest / session, dirs_exist_ok=True)


def commit(folder, message):
    paths.git(folder, "add", "-A")
    if paths.git(folder, "diff", "--cached", "--name-only"):
        paths.git(folder, "commit", "-q", "--no-verify", "-m", message)
    return paths.git(folder, "rev-parse", "HEAD").strip()


def starting_point(folder):
    branch = paths.git(folder, "branch", "--show-current").strip()
    log = paths.git(folder, "reflog", "show", "--format=%H %gs", branch).splitlines() if branch else []
    if not log or "branch: Created from" not in log[-1]:
        sys.exit("Git doesn't remember where this branch started. Pass --base <commit>.")
    print("Started at", paths.git(folder, "log", "-1", "--format=%h %s", log[-1].split()[0]).strip(),
          f"({log[-1].split(': ')[-1]})")
    return log[-1].split()[0]


def record(out, karma, part, before, loaded_sessions, agent="claude", since=0):
    """Commit, then write one part (`save` or `close`) of the record."""
    folder = karma["folder"]
    prefix = "" if part == "save" else "after-"
    summaries = agy.agy_summaries() if agent == "agy" else {}
    if agent == "agy":
        values = {session: agy.agy_numbers(session, entries, summaries) for session, (_, entries) in loaded_sessions.items()}
        msg_fn = agy.agy_messages
    else:
        values = {session: claude.numbers(*loaded) for session, loaded in loaded_sessions.items()}
        msg_fn = claude.messages
    texts = [text for session, (_, entries) in loaded_sessions.items()
             for text in msg_fn(entries, since if session in karma.get("save", {}).get("sessions", {}) else 0)]
    after = commit(folder, f"{out.name} {part}")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.git(folder, "diff", "-W", f"--output={out / ('diff.patch' if part == 'save' else 'after.patch')}", before, after)
    (out / f"{prefix}messages.md").write_text("\n".join(texts))
    for session, (path, _) in loaded_sessions.items():
        copy_transcripts(agent, session, path, out / "transcripts", summaries)
    karma[part] = {
        "time": time.time(), "from": before, "to": after,
        "diff": paths.git(folder, "diff", "--shortstat", before, after).strip() or "no changes",
        "messages": len(texts),
        "total": add_up(values, karma.get("save", {}).get("sessions", {})), "sessions": values,
    }
    (out / "karma.json").write_text(json.dumps(karma, indent=2))
    report = [f"# {out.name}", "", f"Folder: {folder}", f"Agent: {karma.get('agent', 'claude')}"]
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
    if args.agent == "agy":
        for cid, (path, here, calls, title) in agy.agy_session_files(args.folder).items():
            print(cid, time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime)),
                  f"{here} of {calls} tool calls here:", title or "(no title)")
        return
    for path, (here, calls) in claude.session_files(args.folder).items():
        titles = {entry["type"]: entry for entry in streams.read_events(path) if entry["type"] in ("ai-title", "custom-title")}
        title = titles.get("custom-title", {}).get("customTitle") or titles.get("ai-title", {}).get("aiTitle")
        print(path.stem, time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime)),
              f"{here} of {calls} tool calls here:", title or "(no title)")


def save(args):
    out = karma_dir() / args.karma_id
    if not re.fullmatch(r"karma-[\w.-]+", args.karma_id):
        sys.exit("A karma ID looks like karma-<project>-<feature>.")
    if out.exists():
        sys.exit(f"{args.karma_id} is already saved.")
    base = paths.git(args.folder, "rev-parse", args.base).strip() if args.base else starting_point(args.folder)
    # The repo itself, because a worktree may be gone by the time this becomes a case.
    repo = paths.git(args.folder, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    karma = {"folder": str(args.folder), "repo": repo, "agent": args.agent}
    record(out, karma, "save", base, load_sessions(args.folder, args.session, args.agent), args.agent)


def close(args):
    out = karma_dir() / args.karma_id
    if not (out / "karma.json").exists():
        sys.exit(f"{args.karma_id} is not saved. See list-active.")
    karma = json.loads((out / "karma.json").read_text())
    if "close" in karma:
        sys.exit(f"{args.karma_id} is already closed.")
    agent = args.agent or karma.get("agent", "claude")
    loaded = load_sessions(Path(karma["folder"]), args.session, agent)
    if args.note:
        (out / "note.md").write_text(args.note)
    record(out, karma, "close", karma["save"]["to"], loaded, agent, karma["save"]["time"])


def case(args):
    """Draft a private case: same repo, same starting commit, your messages as the task."""
    saved = karma_dir() / args.karma_id
    if not (saved / "karma.json").exists():
        sys.exit(f"{args.karma_id} is not saved.")
    name = args.karma_id.removeprefix("karma-")
    for kind in ("private-cases", "cases"):
        if (paths.ROOT / kind / name).exists():
            sys.exit(f"{kind}/{name} already exists.")
    karma = json.loads((saved / "karma.json").read_text())
    draft = {"repo": karma["repo"], "base_commit": karma["save"]["from"]}
    if args.setup:
        draft["setup"] = args.setup
    draft["checks"] = args.check
    if (saved / "note.md").exists():
        draft["judge_notes"] = (saved / "note.md").read_text()
    task = re.sub(r"^## \d{4}-\d\d-\d\dT\S+\n\n", "", (saved / "messages.md").read_text(), flags=re.M)
    out = paths.ROOT / "private-cases" / name
    out.mkdir(parents=True)
    (out / "case.json").write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n")
    (out / "task.md").write_text(f"{task.strip()}\n\n{HEADLESS}\n")
    print(out / "case.json", out / "task.md", sep="\n")


def list_active(args):
    for path in sorted(karma_dir().glob("*/karma.json")):
        karma = json.loads(path.read_text())
        if "close" not in karma:
            saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(karma["save"]["time"]))
            print(path.parent.name, karma["folder"], "saved", saved)
