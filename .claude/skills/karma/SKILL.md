---
name: karma
description: Record a finished Claude Code or Antigravity session with Karma, close a record after corrections, turn a record into a Samsara case, or list open ones.
argument-hint: save <worktree> | close <karma-id> | case <karma-id> | list-active
disable-model-invocation: true
---

The user typed: $ARGUMENTS

Run `python3 src/karma.py` from this repo's root for everything. It does the work; never commit, edit or measure anything yourself, except `task.md` in **case**. If it stops with an error, show the message and what to do about it. Pass `--agent agy` when recording Antigravity sessions (they don't need to be archived first, just idle); omit it (or pass `--agent claude`) for Claude Code sessions.

**save**
1. Find the full path of the worktree or repo the user named. It is usually under the folder that holds this repo, or in `lagann/worktrees/`. Ask if more than one fits.
2. Run `sessions <folder>`. It lists every session that worked in the folder, wherever it was opened, the one with the most tool calls there first. A low count usually means it only looked. Suggest the likely one and ask which session or sessions to record. If there is only one, use it and say so. If much of its work was elsewhere, say that the cost includes it.
3. Build the ID: `karma-<project>-<feature>`. Drop a leading `project-` from the project, so worktree `project-shop-5.2` gives `karma-shop-5.2`. On a plain branch, use the repo's name and the branch name without a prefix like `feature/`.
4. Run `save <karma-id> <folder> <session-id>...`. If it can't find the starting point, ask which commit or branch the work started from and add `--base`.
5. Tell the user the karma ID, the starting point and the numbers.

**close**
1. Without an ID, run `list-active` and ask which one.
2. Run `sessions <folder>` and ask which sessions were used for corrections. The saved one counts only if they continued it. None is fine if they edited by hand.
3. Ask what they corrected and why, in one question. Keep their words.
4. Run `close <karma-id> <session-id>... --note "<their words>"` and show the numbers.

**case**
1. Read the repo's `package.json`, `AGENTS.md` or similar for its install, test, lint and typecheck commands. Reuse the commands of an existing case for the same repo.
2. Run `case <karma-id> --setup "<install>" --check "<command>" --check "<command>"...`. It drafts `private-cases/<name>/` from the record.
3. `task.md` starts as all the user's messages up to `save`. Propose a version that reads as one request: drop small talk and any mention of a workflow or skill, because the arm decides that. If it points to a file that isn't in the starting commit, put the file's text in, because the test clone won't have it. Keep their words otherwise, and never add what only their corrections or note revealed.
4. Show the task, checks and `judge_notes` (their note from `close`). Change `task.md` only after they agree. Tell them to take changes of mind out of `judge_notes`, since no agent could know those.
5. Give the command to run it, `python3 src/samsara.py run <name> direct`, but don't run it: it uses quota.

**list-active**: run it and show the result.

Show the data. Don't judge the session or suggest improvements.
