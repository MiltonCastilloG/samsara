# Samsara v1 — Design

Date: 2026-12-22  
Status: **Built (v1)**  
Related: [`KARMA_DESIGN.md`](KARMA_DESIGN.md) · [`SAMSARA_IMPLEMENTATION.md`](SAMSARA_IMPLEMENTATION.md) · [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md)

---

## Purpose

**Samsara** is a standalone, minimalistic evaluation runner. Its primary job is fast **iteration and regression checks** for a solo developer: *"I changed a skill or prompt — did it help, hurt, or make no difference?"* Samsara shows the data; the decision stays with you, because most changes are trade-offs.

---

## Design Principles

1. **Minimalistic & pure CLI:** Runs from the command line (`python3 src/samsara.py <command>`). Python 3.11+ standard library only.
2. **One command, headless end-to-end:** `run` handles clone, arm setup, headless agent execution, repo checks, metric/trace extraction, automated judging, and report generation.
3. **Read as little as possible:** Every run ends with one short `report.md` (plus `run.json`) backed by one automated post-run LLM judge call (`judge-code.md`). The execution trace is saved for you to read, not judged.
4. **High-signal, zero ceremony:** Spend model calls only on what changes decisions, and record what the CLI stream and git already carry.
5. **Clean separation:** Cases, arms, and the rubric live in the Samsara repo; throwaway clones, raw traces, and reports live beside it in the parent folder (`samsara-runs/`, `samsara-clones/`).
6. **Workflow-agnostic by data:** Cases and arms are small JSON files. Samsara reads the `stream-json` and hooks of both Claude Code and Antigravity.

---

## Core Structure & Capabilities (v1)

- **Repo skeleton:**
  - `src/samsara.py` — single-entry CLI (`run`, `rejudge`, `list`).
  - `src/golden.py` — calibrates the code judge against human scores in `golden.json`.
  - `src/judge-code.md`, `src/judge-plan.md`, `src/judge-questions.md`, `src/judge-red.md` — tunable rubrics for code, plan, and red-phase test review.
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
- **Steps:** An arm can list the steps of its workflow. Samsara uses only their positions: names are labels.
  - **Freeze:** In a full run, a hook copies the clone (and for Antigravity, the conversation database and `brain/` folder) just before each step's subagent starts. The agent waits for the hook, so nothing changes meanwhile, and the workflow isn't interrupted. For Claude Code, the transcript is cut at the same point after the run.
  - **Accept (`freeze <run>`):** You decide which full run becomes the case's freeze. There is one per case, shared by all arms.
  - **Part of a workflow (`run --from <step> --to <step>`):** Restores the files at their original path, because the session is full of it, installs the arm's current setup, and resumes the session with "Continue.". A step without a subagent, such as Phos's red, starts a new session with the frozen plan. The run stops when the next step starts, or at the first file change if nothing announces that step.
  - **One freeze per case, several cases:** For the same number of runs, more cases give a better average than repeats. With five or six cases, only large differences mean anything.
- **Plan and questions:** A run that ends at a plan is judged on the plan, without checks or the code judge. If the case lists the decisions its task leaves open, Samsara also sends the case's fixed answers as a second message, and judges the questions in a separate call, because the answers and the plan reveal gaps the agent never asked about.
- **Red-phase tests:** A run that ends at a red step (`"judge": "red"`) runs checks, extracts per-test failure reasons from `checks.txt` (stripping DOM dumps), and judges the test diff against the task (with the settled plan as reference) using booleans and a miss count.
- **Discovery (`list [case]`):** Lists cases, arms, and recent runs, or an aligned table for one case. No winner is computed.

---

## Guardrails

- **Separation, not a sandbox:** Clones and run artifacts live outside the Samsara repo so agents don't stumble onto rubrics or old runs. Agents run with permissions bypassed.
- **Clone-local arm setup:** Arm `setup` must scope skills/config to the throwaway clone and never mutate global host configs.
- **Judge comparability:** Every judged `run.json` records the judge model and a hash of `judge-code.md`.
- **Plan and red results stay apart:** Both use booleans/counts rather than 1–5 scores. Each run records its rubric hash, and `list <case>` shows code, plan, and red runs in separate tables.
- **Plan judging is not fully blind:** The judge never gets the arm name, but a plan's format can show which arm wrote it. The rubric says to ignore format.
- **Old instructions in a freeze:** A frozen session has already read the workflow's main skill, and maybe others. Subagents read their skill from disk, so testing those steps is sound. Testing the main skill needs full runs.
- **Stale freezes:** A freeze is refused if the case's task or base commit changed, or if you resume it with the other agent (except `--from red`, which only needs the plan). Samsara warns if the agent version changed. Whether an accepted change makes it stale is for you to decide.
- **Not frozen:** Anything outside the clone, such as files in `/tmp` and running processes.
- **Failure behavior:** Setup or agent errors stop the run and leave the clone in `samsara-clones/` for inspection. Judge errors are reported in `report.md` without retrying.

---

## Explicit Non-Goals (v1)

- No manual interactive mode or mtime polling. Real sessions are recorded separately by [Karma](KARMA_DESIGN.md).
- No simulated user: fixed answers only.
- No cross-host or multi-sample blind judging.
- No coupling to the internals of any workflow.

Deferred ideas live as one-liners in [`SAMSARA_POSSIBLE_UPGRADES.md`](SAMSARA_POSSIBLE_UPGRADES.md).
