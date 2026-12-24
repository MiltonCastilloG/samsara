# Samsara — Possible Upgrades

Intentionally left out of v1 to keep Samsara small.

- `samsara compare`: side-by-side delta table across selected runs.
- `--keep-clone`: keep the throwaway clone after a run for inspection.
- Run provenance in `run.json`: record `base_commit`, Samsara commit, case/arm file hashes, and optional `version_cmd` output.
- Failed-run records: write a `status: failed` `run.json`/`report.md` and clean up the clone when setup or the agent fails.
- Richer stream metrics: API time, turns, input/thinking/cache tokens, per-agent and per-tool breakdowns, skills used, repeat reads, and tool output size.
- Richer `report.md`: multi-column table of recent runs for the same case, per-file diff stats, and links to `diff.patch`, `trace.md`, and `checks.txt`.
- Repeat runs (`--repeat N`): run an arm multiple times and report mean and range.
- Run caps: `--max-budget-usd` or wall-clock timeout to stop runaway runs.
- Real sandbox: run agents in a container or separate user isolated from this repo and host files.
- Black-box E2E checks: Playwright video recordings for UX tasks and real HTTP calls for backend tasks.
- Visual HTML report viewer: standalone browser view for scorecards, findings, traces, and E2E recordings.
- Additional CLI parsers & interactive fallback: support other headless CLIs (Codex, Gemini CLI) or IDE-only workflows.
- Fast commit-to-case helper: turn any git commit directly into a `cases/<name>/` folder.
