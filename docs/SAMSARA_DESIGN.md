# Samsara v1 — Design

Date: 2026-12-22  
Status: **Design spec**  
Related: [`KARMA_DESIGN.md`](KARMA_DESIGN.md) · [`SAMSARA_IMPLEMENTATION.md`](SAMSARA_IMPLEMENTATION.md) · [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md)

---

## Purpose

**Samsara** is a standalone, minimalistic evaluation runner split out of Shinobu. Its primary job is fast **iteration and regression checks** for a solo developer: *"I changed a skill or prompt — did it help, hurt, or make no difference?"* Samsara shows the data; the decision stays with you, because most changes are trade-offs.

It starts with Shinobu and Direct baselines, while structuring workflows as lightweight data so other workflows fit naturally later without an adapter framework.

---

## Design Principles

1. **Minimalistic & pure CLI:** Runs from the command line (`python3 samsara.py <command>`). Zero runtime dependencies — Python 3.11+ standard library only (`pytest` for tests only).
2. **One command, headless end-to-end:** A single `run` command handles the entire lifecycle — clone, arm setup, headless agent execution, repo checks, trace/metric extraction, automated judging, and report generation. No manual prompt pasting or `wait` polling.
3. **Read as little as possible:** Every run ends with one compact `report.md` (plus `run.json`) backed by two automated post-run LLM judge calls with tunable rubrics: one reads the diff (`judge-code.md`), the other the execution trace (`judge-process.md`).
4. **High-signal, zero academic ceremony:** Spend model calls only on what changes decisions, and record any metric that is free to collect — repo checks, cost & time, agent and tool activity, the agent's reasoning/line of execution, and the automated judge verdict. Drop brittle hidden unit probes, regex mutation scripts, and cross-host blind judging.
5. **Clean separation:** Case definitions, arm definitions, and the judge rubrics live in the Samsara repo; throwaway clones, raw traces, and run reports live beside it in the parent folder (e.g. `samsara-runs/`).
6. **Workflow-agnostic by data, single-CLI parser first:** Cases and arms are small JSON files. Swapping workflows on the same CLI is config-only; v1 parses one headless CLI output format (e.g. Claude Code `stream-json`).

---

## Core Structure & Capabilities (v1)

- **Repo skeleton:**
  - `samsara.py` — single-entry CLI.
  - `cases/<name>/case.json` — target repo URL/path, pinned `base_commit`, optional `setup` (e.g. `pnpm install`), optional repo `checks` (build/lint/typecheck/tests), and optional short `judge_notes`. The task prompt sits beside it in `task.md`.
  - `arms/<name>.json` — optional clone-local `setup` command (e.g. installing skills), optional `version_cmd` (to record exact workflow commit), and headless `run_cmd`.
  - `judge-code.md` and `judge-process.md` — tunable rubrics for the automated post-run review: code and test quality, and the sanity of the execution trace.
- **End-to-end run (`run <case> <arm>`):**
  1. Fetches only `base_commit` and its history into a fresh throwaway directory outside the workspace (a full clone would contain the finished solution).
  2. Runs the case's `setup`, then the arm's, inside the throwaway clone and records `base_commit`, arm version, Samsara commit, and hashes of the case files, arm file and judge rubrics.
  3. Invokes the arm headlessly, capturing wall-clock time and raw CLI stream output.
  4. Captures `git diff`, then runs the case's repo `checks`.
  5. Extracts every metric the CLI output already carries (cost, time, tokens, turns, subagent invocations, tool calls and errors, skills used, file reads) and a readable execution trace (steps, subagents, tool calls, visible text) from the CLI output.
  6. Runs two separate post-run LLM judge calls (Claude Opus 5.6 through `claude -p` by default, or Gemini 4 Neon through `agy -p` with `--judge-model neon`, which uses no Claude quota). The code judge gets the diff and never the trace or arm name, so it isn't told which workflow it is scoring. The process judge gets the trace.
  7. Writes `run.json` and a compact `report.md` (archiving raw diff and trace beside them) and removes the throwaway clone (unless `--keep-clone` is passed).
- **Discovery (`list`):** Lists cases, arms, and recent runs with their numbers, one row per run. `report.md` shows the same rows for its case. No verdict or winner is computed.

---

## Guardrails

Keep guardrails **disaster-only**:

- **Separation, not a sandbox:** Throwaway clones and run artifacts always live outside the Samsara repo, so running agents don't come across the judge rubrics, case notes or old runs by accident. Agents run with permissions bypassed, so nothing stops one that goes looking. Accepted for v1; a real sandbox is a possible upgrade.
- **Clone-local arm setup:** Arm `setup` must scope skills/config to the throwaway clone — never mutate global host configs or leak skills between arms.
- **Traceable runs:** Every `run.json` pins `base_commit`, arm version, Samsara commit, and hashes of the case files, arm file and judge rubrics, so uncommitted edits to a prompt, model or command still show up.
- **Failed runs are recorded:** A run that stops on an error still leaves a minimal `run.json` and `report.md`, and appears in `list`.
- **Clean teardown:** Throwaway clones are removed after archiving artifacts unless `--keep-clone` is explicitly set.

---

## Explicit Non-Goals (v1)

- No separate probe harness or regex mutation (`breaks.py`). A case may have one hidden test script, run as an ordinary check. It uses only what the spec fixes or what existed before the task.
- No manual interactive mode, prompt copy-pasting, or `wait` mtime polling. Real sessions are recorded separately, by [Karma](KARMA_DESIGN.md).
- No cross-host or multi-sample blind judging.
- No E2E Playwright/API verification harness yet.
- No `compare` command, HTML report viewer, or multi-CLI output parsers yet.
- No coupling to the internals of any workflow or other tool.

---

## Deferred Backlog

See [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md) for intentionally deferred ideas (`compare`, HTML viewer, E2E verification, judge calibration, additional CLI parsers, and real-work case capture).
