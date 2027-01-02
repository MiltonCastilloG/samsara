# Samsara v1 — Implementation

Date: 2026-12-22  
Runtime: Python 3.11+ (stdlib only)  
Related: [`SAMSARA_DESIGN.md`](SAMSARA_DESIGN.md) · [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md)

---

## 1. Repository Layout

```text
samsara/
├── README.md                    # Overview, prerequisites, usage
├── golden.json                  # Human scores for judge calibration
├── src/
│   ├── samsara.py               # Thin CLI: run, freeze, rejudge, list
│   ├── karma.py                 # Thin CLI: sessions, save, close, case, list-active
│   ├── golden.py                # Thin CLI: tests the code judge against golden.json
│   ├── common/                  # Shared paths, git/shell helpers, and stream parsers
│   ├── judges/                  # LLM judges (ask, code, plan, red) and their rubrics (.md)
│   ├── harness/                 # Samsara runner: arms, checks, freezes (+ freeze_hook), reports, workflow
│   └── recorder/                # Karma recorder: claude, agy, commands
├── docs/                        # Design, this doc, possible upgrades, Karma design
├── cases/                       # Public cases (one folder per case)
├── private-cases/               # Git-ignored private cases (same layout)
├── arms/                        # Arm definitions (<arm>.json)
└── tests/
    ├── test_samsara.py          # Offline stdlib unittest suite
    ├── fake_claude.py           # Stands in for `claude` in whole runs
    └── fake_agy.py              # Stands in for `agy` in whole runs
```

Created beside this repo on demand:

```text
../samsara-clones/<time>/              # Throwaway clone, deleted after run
../samsara-runs/<case>/<arm>--<time>/  # Kept
├── report.md                          # Short human-readable summary
├── run.json                           # Same numbers for scripts
├── diff.patch                         # git diff --cached -W from start
├── trace.md                           # One line per agent/subagent event
├── checks.txt                         # Full output of every check
└── stream.jsonl                       # Raw Claude Code stream-json
```

An arm with steps adds to its run folder:

- `plan.md`, when the run starts at the first step (the main session's longest message before the first subagent step) or starts from a freeze that has `plan.md`.
- `questions.md`, when the plan is judged: the first reply.
- `stream2.jsonl`, when the case's answers were sent.
- `hook.json` and `signals.jsonl`: what the hook was told, and which steps it saw.
- `freezes/`, in a full run, until `freeze` accepts it.

```text
../samsara-freezes/<case>/   # The accepted freeze
├── freeze.json              # Run, clone path, starting commit, step names, task, agent and version
├── plan.md
└── <position>/              # One per step that has `starts`
    ├── files/               # The whole clone just before the step, dependencies included
    ├── session.json         # Where the session came from (and pre-freeze usage for Antigravity)
    ├── session.jsonl        # Claude Code: transcript up to the reply that called the subagent
    ├── tool-results/        # Claude Code: long tool results the session may read again
    ├── conv.db              # Antigravity: SQLite backup of the conversation database
    └── brain/               # Antigravity: copy of the conversation's brain folder
```

Copies use `cp --reflink=auto` (GNU), so on btrfs or XFS they share their unchanged data.

**Prerequisites:** `claude` signed in (`claude auth login`). `--judge-model neon` also needs `agy` signed in.

---

## 2. Data Shapes

### `cases/<name>/case.json`

```json
{
  "repo": "$SAMPLE_APP",
  "base_commit": "9e7f6d98e894413009890e199e924592edd44927",
  "setup": "pnpm install --frozen-lockfile",
  "checks": ["pnpm test:all || pnpm test:all", "pnpm check", "pnpm typecheck"],
  "judge_notes": "Default order is last session received, most recent first."
}
```

`setup`, `checks`, and `judge_notes` are optional. Environment variables in `repo` are expanded (`$WORKSPACE` is set to the parent folder of this repo); missing variables exit with a clear error. Task prompt lives beside it in `task.md`.

#### Plan cases

To judge an agent's questions, the case needs `answers.md` beside `task.md`, and `gaps` in `case.json`:

```json
{
  "gaps": ["What happens to X when Y is removed", "What Z is when it is left out"]
}
```

- `gaps` lists the decisions the task leaves open. Only the judge sees it.
- `answers.md` answers every gap. Samsara sends it as a second message when a run starts at the first step. It puts "My answers:" above it, because a message that starts with `-` would be read as a command-line option.
- The task must not say "don't ask questions" or "the spec is settled".

### `arms/<name>.json`

An arm can leave the command to Samsara, which then works with both agents:

```json
{
  "skills": "$WORKSPACE/my-workflow/skills",
  "prompt_prefix": "Use my-workflow to do the task below.",
  "model": "claude-opus-5-6",
  "effort": "medium"
}
```

Every key is optional. `skills` is copied to `.claude/skills`, or to `.agents/skills` for Antigravity. `agent` (optional, default `claude`) sets the arm's default agent; `--agent claude|agy` and `--model` override `agent` and `model`. With another agent than the arm's own, the arm's `model` is ignored. Without a model, the agent uses its own default.

Or it can give the whole command, for example to set environment variables. Then `--agent` and `--model` don't apply:

```json
{
  "setup": "mkdir -p .claude && cp -r \"$WORKSPACE/my-workflow/skills\" .claude/",
  "run_cmd": "claude -p \"$PROMPT\" --model claude-sonnet-5-5 --effort medium --setting-sources project --strict-mcp-config --dangerously-skip-permissions --output-format stream-json --verbose --forward-subagent-text"
}
```

`setup` is optional, in either kind of arm. The files that `setup` and `skills` add are hidden from git in the clone, so they never show up in a diff; it shouldn't change files the repo already has. Samsara sets `$PROMPT` to `task.md`, `$WORKSPACE` to the parent folder, and `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`.

An arm with steps moves the opening words into its first step, in place of `prompt_prefix`. Steps work with both Claude Code (via `--settings`) and Antigravity (via `.agents/hooks.json`, hidden from git; a repo that already has this file is refused):

```json
{
  "run_cmd": "claude -p \"$PROMPT\" \"$@\" --model claude-opus-5-6 ...",
  "steps": [
    {"name": "plan", "judge": "plan", "prompt": "Use phos to do the task below. ...\n\n$TASK"},
    {"name": "red", "judge": "red", "prompt": "Use phos to do the task below. ... start with red.\n\n$TASK\n\n# Settled plan\n\n$PLAN"},
    {"name": "green", "starts": "phos-green"},
    {"name": "refactor", "starts": "phos-refactor"},
    {"name": "review", "starts": "phos-review"}
  ]
}
```

- `run_cmd`, if there is one, must pass `"$@"`: Samsara adds `--settings` for its hook, and `--resume`. The model and flags are the same for every message.
- `starts` is text that appears in the description or prompt of the subagent call that begins the step. If a call names several steps, the first one counts.
- `prompt` opens a new session at that step. `$TASK` is `task.md` and `$PLAN` is the frozen plan. The first step needs it, and so does any step without `starts`.
- `judge` says what to judge when a run ends at that step: `code` (the default), `plan`, `red`, or `none` (checks only, no judge).
- What the main session does between two subagents, such as repairs, belongs to the earlier step.

### `run.json`

```json
{
  "agent": "claude",
  "model": "claude-opus-5-6",
  "seconds": 220,
  "cost_usd": 0.64,
  "input_tokens": 46,
  "cache_read_tokens": 812400,
  "cache_write_tokens": 64300,
  "output_tokens": 12450,
  "subagents": 2,
  "tool_calls": 31,
  "tool_errors": 1,
  "diff": "4 files changed, 98 insertions(+), 12 deletions(-)",
  "checks": "3/3",
  "correctness": 5,
  "tests": 4,
  "fit": 5,
  "clarity": 5,
  "judge": "claude-opus-5-6",
  "code_rubric": "8a0d1850ce78"
}
```

`model` is there only if Samsara chose it or Antigravity reported it. Antigravity runs have no `cost_usd` or `cache_write_tokens`, and their `thinking_tokens` leave out subagents.

`input_tokens` counts only input that was neither read from nor written to the cache. Total input is the first three token counts together.

A run of some steps adds `steps` (such as `green` or `refactor to review`) and `freeze`, the run it started from. If the agent never reached the step where it should stop, `stopped` says so.

`incomplete` names the steps that should have run but never started. Leave such a run out of an average of scores.

A run judged on its plan has `"mode": "plan"` and no `checks` or code scores. It adds:

| Key | Meaning |
|---|---|
| `plan_words` | Words in the plan |
| `gaps_asked` | Gaps the agent asked about. The report also tells `assumed` from `missed`. Only if the case lists gaps |
| `unnecessary_questions` | Questions the task already answers, or with one obvious answer. Only if the case lists gaps |
| `plan_shown` | Whether the plan itself was posted |
| `answers_followed` | Gaps where the plan does what the answer says. Only if the case lists gaps |
| `failures_covered` | Of a failed load, a failed save and corrupt stored data: how many the plan handles, out of those that apply |
| `plan_misses` | Other things the plan gets wrong or leaves out |
| `plan_rubric` | Hash of both plan rubrics |

A run judged on its red-phase tests has `"mode": "red"` and no code scores. It adds:

| Key | Meaning |
|---|---|
| `tests_only` | Only test files/helpers were modified; no production code or manifests |
| `right_failure` | New/updated tests run and fail on assertions/contracts, not syntax/import/setup crashes |
| `updates_broken_tests` | Existing tests broken by the planned change are updated without weakening unrelated assertions |
| `behavior_focused` | Drives public entry points rather than private helpers or over-mocking |
| `isolated` | No mid-test state resets or real-time sleeps; focused cases following repo conventions |
| `red_misses` | Count of missing or contradicted task/plan requirements, edge cases, or failure paths |
| `red_rubric` | Hash of `judge-red.md` |

`"mode": "none"` marks a run that ended at a step that isn't judged.

When answers were sent, cost and tokens come from the last message's `result` line, which already includes the first. Time and tool counts are added up. A run from a freeze counts only its own cost, which includes loading the frozen conversation again.

Before the judge runs (or if the judge fails), `run.json` is written with everything up to `checks`.

---

## 3. Commands

| Command | Behavior |
|---|---|
| `run <case> <arm> [--agent claude\|agy] [--model <id>] [--judge-model opus\|neon]` | Clones `base_commit`, runs setup, agent, diff, checks, writes pre-judge report, judges, updates report, deletes clone. |
| `run ... --from <step> --to <step>` | Runs part of an arm with steps, by name or number. Anything but the first step needs the case's freeze. |
| `freeze <run>` | Makes a full run the case's freeze, and deletes the old one. |
| `rejudge <run> [--judge-model opus\|neon]` | Re-runs the judge (code, plan, or red) on an existing run folder (or `<case>/<arm>--<time>`) and updates `run.json` and `report.md`. |
| `list [case]` | Shows cases, arms, and the last 10 runs; with `<case>`, prints an aligned table of all runs for that case. |

### Checks and Trace

- Checks run with `NO_COLOR=1` and `FORCE_COLOR` unset. Full output goes to `checks.txt`; failed checks pass their `✓`/`×` lines (or last 50 lines) to `report.md` and the judge.
- `trace.md` logs assistant text (max 500 chars), tool calls (input max 200 chars), and error tool results (max 300 chars), prefixed by `main` or the subagent's description.

---

## 4. Judge

- **Models:** `opus` (`claude-opus-5-6` via `claude -p`, stdin, `--tools ""`) by default, or `neon` (`gemini-4-neon-medium` via `agy -p`, reading `judge-input.md` in an isolated temp folder because `agy` truncates long messages).
- **Input order:** `judge-code.md`, `# Task`, `# Notes`, `# Check results`, `# Diff`. Never receives the trace or arm name.
- **Scoring:** `correctness` and `tests` are 1–5 integers from the judge. `fit` and `clarity` are computed by `samsara.py` as `1 + sum(yes)` from four boolean checks each; any `false` is listed as `- no to <score>: <check>` in `report.md`.
- **No process judge:** Removed on 2026-12-24 because it gave uniform scores and mostly repeated check/code findings.
- **Calibration:** `python3 src/golden.py [--judge-model neon]` scores the saved runs in `private-cases/golden/` and prints average distance from `golden.json`.

---

### Plans

- **Questions:** `judge-questions.md`, `# Task`, `# Open decisions`, `# Reply` (the questions). Only if the case lists gaps.
- **Plan:** `judge-plan.md`, `# Task`, `# Open decisions` and `# Answers` if the case lists gaps, `# Reply` (the plan).
- `golden.py` doesn't cover these rubrics.

### Red

- **Input order:** `judge-red.md`, `# Task`, `# Settled plan` (if `plan.md` exists), `# Notes` (plus `# Answers` if there is no `plan.md`), `# Check results` (red-aware failure-reason excerpt from `checks.txt` with Testing Library DOM dumps stripped), `# Diff`.
- **Rejudge:** reads `checks.txt` directly rather than the truncated `## Checks` block in `report.md`.

---

## 5. Tests

Run offline tests with:

```bash
python3 -m unittest discover -s tests
```
