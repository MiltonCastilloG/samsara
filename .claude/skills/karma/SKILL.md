---
name: karma
description: Record a finished Claude Code session with Karma, close a record after corrections, or list open ones.
argument-hint: save <worktree> | close <karma-id> | list-active
disable-model-invocation: true
---

The user typed: $ARGUMENTS

Run `python3 src/karma.py` from this repo's root for everything. It does the work; never commit, edit or measure anything yourself. If it stops with an error, show the message and what to do about it.

**save**
1. Find the full path of the worktree or repo the user named. It is usually under the folder that holds this repo, or in `lagann/worktrees/`. Ask if more than one fits.
2. Run `sessions <folder>` and ask which session or sessions to record. If there is only one, use it and say so.
3. Build the ID: `karma-<project>-<feature>`. Drop a leading `project-` from the project, so worktree `project-shop-5.2` gives `karma-shop-5.2`. On a plain branch, use the repo's name and the branch name without a prefix like `feature/`.
4. Run `save <karma-id> <folder> <session-id>...`. If it can't find the starting point, ask which commit or branch the work started from and add `--base`.
5. Tell the user the karma ID, the starting point and the numbers.

**close**
1. Without an ID, run `list-active` and ask which one.
2. Run `sessions <folder>` and ask which sessions were used for corrections. The saved one counts only if they continued it. None is fine if they edited by hand.
3. Ask what they corrected and why, in one question. Keep their words.
4. Run `close <karma-id> <session-id>... --note "<their words>"` and show the numbers.

**list-active**: run it and show the result.

Show the data. Don't judge the session or suggest improvements.
