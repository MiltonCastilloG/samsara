# Samsara v1 — Design

Date: 2026-12-22  
Status: **Built (v1)**  
Related: [`KARMA_DESIGN.md`](KARMA_DESIGN.md) · [`SAMSARA_IMPLEMENTATION.md`](SAMSARA_IMPLEMENTATION.md) · [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md)

---

## Purpose

**Samsara** is a standalone, minimalistic evaluation runner split out of Shinobu. Its primary job is fast **iteration and regression checks** for a solo developer: *"I changed a skill or prompt — did it help, hurt, or make no difference?"* Samsara shows the data; the decision stays with you, because most changes are trade-offs.

---

## Design Principles

1. **Minimalistic & pure CLI:** Runs from the command line (`python3 src/samsara.py <command>`). Python 3.11+ standard library only.
2. **One command, headless end-to-end:** `run` handles clone, arm setup, headless agent execution, repo checks, metric/trace extraction, automated judging, and report generation.
3. **Read as little as possible:** Every run ends with one short `report.md` (plus `run.json`) backed by one automated post-run LLM judge call (`judge-code.md`). The execution trace is saved for you to read, not judged.
4. **High-signal, zero ceremony:** Spend model calls only on what changes decisions, and record what the CLI stream and git already carry.
5. **Clean separation:** Cases, arms, and the rubric live in the Samsara repo; throwaway clones, raw traces, and reports live beside it in the parent folder (`samsara-runs/`, `samsara-clones/`).
6. **Workflow-agnostic by data, single-CLI parser first:** Cases and arms are small JSON files; v1 parses Claude Code `stream-json`.

---

## Core Structure & Capabilities (v1)

- **Repo skeleton:**
  - `src/samsara.py` — single-entry CLI (`run`, `rejudge`, `list`).
  - `src/golden.py` — calibrates the code judge against human scores in `golden.json`.
  - `src/judge-code.md` — tunable rubric for code and test review.
  - `cases/<name>/` & `private-cases/<name>/` — `case.json` (repo, `base_commit`, optional `setup`, `checks`, `judge_notes`) and `task.md`.
  - `arms/<name>.json` — optional clone-local `setup` and headless `run_cmd`.
- **End-to-end run (`run <case> <arm>`):**
  1. Fetches only `base_commit` into a fresh throwaway directory outside the workspace (so the finished solution is absent).
  2. Runs case `setup`, then arm `setup`, and commits the starting point so installed skills never appear in the diff.
  3. Runs the arm headlessly, capturing wall-clock time and `stream.jsonl`, then extracts metrics and `trace.md`.
  4. Captures `git diff --cached -W` (whole functions) and runs the case's `checks`.
  5. Writes an initial `run.json` and `report.md` before calling the judge.
  6. Runs one blind code-judge call (Opus by default via `claude -p`, or `--judge-model neon` via `agy -p`), without the trace or arm name. If the judge fails, the error is recorded in `report.md` and the run continues without retrying; re-run later with `rejudge`.
  7. Updates `run.json` and `report.md`, and deletes the throwaway clone.
- **Discovery (`list [case]`):** Lists cases, arms, and recent runs, or an aligned table for one case. No winner is computed.

---

## Guardrails

- **Separation, not a sandbox:** Clones and run artifacts live outside the Samsara repo so agents don't stumble onto rubrics or old runs. Agents run with permissions bypassed.
- **Clone-local arm setup:** Arm `setup` must scope skills/config to the throwaway clone and never mutate global host configs.
- **Judge comparability:** Every judged `run.json` records the judge model and a hash of `judge-code.md`.
- **Failure behavior:** Setup or agent errors stop the run and leave the clone in `samsara-clones/` for inspection. Judge errors are reported in `report.md` without retrying.

---

## Explicit Non-Goals (v1)

- No manual interactive mode or mtime polling. Real sessions are recorded separately by [Karma](KARMA_DESIGN.md).
- No cross-host or multi-sample blind judging.
- No coupling to the internals of any workflow.

Deferred ideas live as one-liners in [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md).
