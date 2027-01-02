# Karma — Design

Date: 2026-12-24  
Status: **Built; first test on a real session pending**  
Related: [`SAMSARA_DESIGN.md`](SAMSARA_DESIGN.md)

## Purpose

Karma is the part of Samsara that records real sessions. Its input is a Claude Code or Antigravity session (`--agent claude|agy`) and its diff, on a worktree or a plain branch. It answers: *"What did this session leave behind, what did it cost, and what did I change afterwards?"* It shows data and never names a winner.

It knows nothing about the workflow or skill that was used.

## How you use it

1. Work in a session until you consider it done, then **archive it**.
2. `/karma save`: records everything up to that point.
3. Correct what you want, in the same session (unarchive it) or a new one, then archive that.
4. `/karma close`: records what changed since `save`, and asks you what you corrected and why.

Archive first for Claude Code because it writes a session's totals only when the session ends. If they are missing, Karma says so and stops. Antigravity writes token counts per turn, so it only needs to be idle.

## Karma ID

`karma-<project>-<feature>`, such as `karma-shop-5.2` or `karma-website-dark-mode`. The CLI receives it; `/karma` works it out from the project and the worktree or branch name. An ID can be saved only once.

## Commands

The CLI does all the work:

| Command | Does |
|---|---|
| `python3 src/karma.py sessions <folder> [--agent claude\|agy]` | Lists the sessions that worked in the folder: session ID, last activity, how many of their tool calls were there, title |
| `python3 src/karma.py save <karma-id> <folder> <session-id>... [--agent claude\|agy]` | Records the session |
| `python3 src/karma.py close <karma-id> [<session-id>...] [--agent claude\|agy] [--note <text>]` | Records what changed since `save`. No session is needed if you only edited by hand |
| `python3 src/karma.py case <karma-id> [--setup <command>] [--check <command>]...` | Drafts a private Samsara case from the record |
| `python3 src/karma.py list-active` | Lists what is saved but not closed: karma ID, folder, save date |

`/karma` is a thin command on top, in this repo's `.claude/skills/karma/`. It lists the sessions, asks which one, builds the ID, runs the CLI and asks for the note at `close`. It starts only when you type it, in its own session opened in this repo, so its cost never reaches the measured session.

## Finding sessions

A session belongs to a folder if it worked there, wherever it was opened. Most are opened in Lagann and work in `worktrees/<name>`. Karma counts the tool calls that ran from the folder or name its path, and lists the sessions with the most first. Sessions that only looked at the folder show up too, with a low count, so you still choose.

The cost is always the whole session's. If it also worked elsewhere, that work is included, and the count shows it.

## Cutoffs

`save` and `close` each commit everything in the folder, skipping commit hooks. No commit is made if nothing changed. After `close` you can squash them, because Karma keeps its own copies.

- **Session's diff:** from the starting point to the `save` commit. The starting point is the commit the branch was created from, whichever branch that was, read from git's reflog. `save` prints it, and `--base <commit>` replaces it. It is needed after a rebase, or if git no longer remembers the start.
- **Changes after save:** from the `save` commit to the `close` commit. This mixes your fixes, the agent's rework and changes of mind. Only your note tells them apart.

## Output

One folder per ID, `samsara-runs/karma/<karma-id>/`:

| File | From | Contents |
|---|---|---|
| `report.md`, `karma.json` | both | Start and cutoff commits, session IDs, and the numbers below, with `save` and `close` kept apart |
| `diff.patch` | `save` | The session's diff, whole functions shown (`-W`) |
| `messages.md` | `save` | Your messages up to `save` |
| `after.patch` | `close` | Changes after save |
| `after-messages.md` | `close` | Your messages after save |
| `note.md` | `close` | What you corrected and why |
| `transcripts/` | both | Copies of the sessions, subagents included |

## From Karma to a Samsara case

Most records stay records. For one worth repeating, `/karma case <karma-id>` drafts `private-cases/<id without karma->/`:

| Case field | Comes from |
|---|---|
| `repo`, `base_commit` | The record: the repo behind the worktree, so the worktree can be gone, and the commit the work started from |
| `task.md` | Your messages up to `save`, plus a line telling the agent not to ask questions |
| `judge_notes` | Your note from `close`, if there is one |
| `setup`, `checks` | The flags. `/karma` finds the commands in the repo |

The draft needs one read: messages from a conversation rarely work as a single task. `/karma` proposes a cleaner `task.md` and changes it only when you agree. Corrections after `save` never go into the task, because they would give away what the first try got wrong. Nothing is run.

## Numbers

- **Cost, tokens and models:** from the totals Claude Code writes in the transcript (its `cost-state` entry). Karma calculates no prices. Tokens are split into input, cache read, cache write and output; `input_tokens` leaves out the cached part.
- **Working time:** model time plus tool time, from the same entry. Waiting for you isn't included.
- **Subagents, tool calls and errors:** counted from the transcripts.
- **Diff size:** from git.

The totals keep growing when a session is resumed, so for a session already in `save`, `close` subtracts the saved ones. A new session counts in full. If the `save` is from before input and cache tokens were recorded, `close` leaves those out for a resumed session.

## Rules

- Standard library only. The CLI makes no model calls and sends nothing anywhere.
- Apart from the two commits, never change the folder.
- Never feed a result back into the measured session.
- Transcripts can hold secrets and private data, so the copies stay on this computer.
- Sessions run with permissions bypassed. Karma doesn't record approvals.
- Supports Claude Code (`--agent claude`, default) and Antigravity (`--agent agy`). Antigravity sessions omit `cost_usd`, `cache_write_tokens`, and `working_seconds` because Antigravity does not record them.

## Non-goals

Judging, running tests or lint, hooks, automatic saving, comparison tables, bugs found after `close`, and mocking env files.

## Done when

On a clean session in a new Lagann worktree:

- `save` records the session, and its cost matches the total in the transcript.
- `list-active` shows it.
- After one correction by message in the unarchived session and one by hand, `close` shows both, with only the cost added since `save`.
- `list-active` no longer shows it.
