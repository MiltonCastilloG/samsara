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
│   ├── samsara.py               # Main CLI: run, rejudge, list
│   ├── karma.py                 # Real-session recorder
│   ├── golden.py                # Tests the code judge against golden.json
│   └── judge-code.md            # Code judge rubric
├── docs/                        # Design, this doc, possible upgrades, Karma design
├── cases/                       # Public cases (one folder per case)
├── private-cases/               # Git-ignored private cases (same layout)
├── arms/                        # Arm definitions (<arm>.json)
└── tests/
    └── test_samsara.py          # Offline stdlib unittest suite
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

### `arms/<name>.json`

```json
{
  "setup": "mkdir -p .claude && cp -r \"$WORKSPACE/phos/skills\" .claude/",
  "run_cmd": "CLAUDE_CODE_SUBAGENT_MODEL=claude-sonnet-5-5 CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1 claude -p \"Use phos to do the task below. Stop at review: pass with changes uncommitted.\n\n$PROMPT\" --model claude-opus-5-6 --effort medium --setting-sources project --strict-mcp-config --dangerously-skip-permissions --output-format stream-json --verbose --forward-subagent-text"
}
```

`setup` is optional. Samsara sets `$PROMPT` to `task.md`, `$WORKSPACE` to the parent folder, and `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`.

### `run.json`

```json
{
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

`input_tokens` counts only input that was neither read from nor written to the cache. Total input is the first three token counts together.

Before the judge runs (or if the judge fails), `run.json` is written with everything up to `checks`.

---

## 3. Commands

| Command | Behavior |
|---|---|
| `run <case> <arm> [--judge-model opus\|neon]` | Clones `base_commit`, runs setup, agent, diff, checks, writes pre-judge report, judges, updates report, deletes clone. |
| `rejudge <run> [--judge-model opus\|neon]` | Re-runs the code judge on an existing run folder (or `<case>/<arm>--<time>`) and updates `run.json` and `report.md`. |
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

## 5. Tests

Run offline tests with:

```bash
python3 -m unittest discover -s tests
```
