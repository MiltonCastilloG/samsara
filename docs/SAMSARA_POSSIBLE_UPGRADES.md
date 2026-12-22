# Samsara — Possible Upgrades (Post-v1)

Date: 2026-12-22  
Status: **Backlog / ideas** (intentionally excluded from v1 to keep [`SAMSARA_DESIGN.md`](SAMSARA_DESIGN.md) minimal)

---

## 1. Side-by-Side Comparison (`samsara compare`)

- Compare two or more saved `run.json` records (e.g. `shinobu@before` vs. `shinobu@after`, or `shinobu` vs. `direct`).
- Print a compact delta table: repo checks, tokens, `$`, wall-clock time, turns/stops, and judge score/verdict summary.

## 2. Visual HTML Report Viewer

- Generate a lightweight standalone HTML report per run (or comparison) so you can scan the scorecard, judge bullets, execution timeline, and any future E2E recordings in one browser tab.

## 3. Real Black-Box E2E Verification (UX Video & Backend API)

- **Idea:** Replace the old fragile hidden unit probes and regex `breaks.py` with real black-box checks — Playwright scripts recording video for UX tasks (so your eyes can quickly verify behavior) and real HTTP calls for backend tasks.
- **Open trade-offs to resolve before building:**
  - *Case-owned E2E scripts:* Deterministic and cost zero agent tokens, but require specifying exact element names/selectors or API shapes — which risks false failures *and* may distort tasks away from realistic, open-ended usage by forcing an artificial contract.
  - *Agent-driven demos:* Zero upfront scripting and no forced contract, but non-deterministic across runs and burns extra agent tokens.

## 4. Judge Rubric Calibration

- Periodic lightweight workflow to audit the judge rubrics against your own judgment on a few recent runs and adjust them (or small reference examples) when the automated judge drifts.

## 5. Additional CLI Parsers & Interactive Fallback

- Add small output parsers for other headless agent CLIs (e.g. Codex, Gemini CLI) beyond v1's initial CLI parser so cross-CLI comparisons capture full token/cost/trace metrics.
- Optional manual/attach wrap-up mode if you ever need to evaluate IDE-only workflows (e.g. Cursor or Antigravity UI) that cannot run headlessly.

## 6. Fast Real-Work Case Capture

- Helper to turn a real commit from one of your repos into a `cases/<name>.json` entry in a couple of minutes (pinning parent commit, repo checks, and your original prompt).

## 7. Extra Guardrails & Repeats

- Per-run time and dollar caps (e.g. Claude Code's `--max-budget-usd`), once a headless run has actually run away.
- **Repeat runs:** `run --repeat N`, reporting the mean and range of each number. The same arm on the same task gives different results each time, so with one run per arm a small difference may be chance. Likely the first upgrade needed. Until then, run the same command again by hand and compare the columns in `report.md`.
- **Real sandbox:** run the agent in a container or under a separate user that cannot read the Samsara repo, old runs or other checkouts of the target project.
