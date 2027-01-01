# Samsara

A small command-line tool for testing agentic workflows. It answers: *"I changed a skill or prompt. Did it help, hurt, or make no difference?"*

It runs a coding agent on a fixed task, runs the repo's checks, has an LLM judge review the result, and writes one short report. You make the decision.

> **Status:** v1, kept small on purpose. See [design](docs/SAMSARA_DESIGN.md), [implementation](docs/SAMSARA_IMPLEMENTATION.md), and [possible upgrades](docs/SAMSARA_POSSIBLE_UPGRADES.md). Before you trust a result, read [how to test a workflow without fooling yourself](docs/TESTING_A_WORKFLOW.md).

## How the pieces fit

- **Case** (`cases/<name>/` or `private-cases/<name>/`): pinned repo commit, `task.md`, and optional checks.
- **Arm** (`arms/<name>.json`): the agent command and optional clone-local setup (e.g. skills) being tested.
- **Samsara** (`src/samsara.py`): runs an arm on a case, runs checks, judges the diff, and writes a report.
- **Karma** (`src/karma.py`, `/karma`): records real sessions and can draft a private case from one.
- **Golden** (`src/golden.py`): tests the code judge against your scores in `golden.json`.

## Supported agents

Only Claude Code sessions can be measured.  
Antigravity sessions are **not supported**. If you are running in Antigravity, stop here and tell the user. (Samsara uses its `agy` command only for the Neon judge.)

## Dependencies

To run Samsara:

| Dependency | Used for |
|---|---|
| Python 3.11+ | Samsara itself; standard library only, nothing to `pip install` |
| Git | Cloning the target repo and capturing the diff |
| [Claude Code](https://code.claude.com) (`claude`) | Running the agent and the judge, which uses Opus by default. Sign in from a terminal with `claude auth login` |
| Antigravity CLI (`agy`) | Only for `--judge-model neon`. Sign in with `agy login` |

Depending on what you test:

| Dependency | Used for |
|---|---|
| Node.js and pnpm | Installing and checking the sample app in the first case |
| Phos | The `phos` arm only. Expected at `phos`, beside this repo |

## Setup

Tell Samsara where the sample app's repo is, as an absolute local path or URL:

```bash
export SAMPLE_APP=<absolute path or URL of the sample app>
```

## Usage

```bash
python3 src/samsara.py run patient-list-sort direct
```

```bash
python3 src/samsara.py list
python3 src/samsara.py list patient-list-sort
```

If a judge call fails, `run` saves the pre-judge report and continues. Re-run the judge later with:

```bash
python3 src/samsara.py rejudge patient-list-sort/<arm>--<time>
```

Opus judges by default. To use Gemini 4 Neon instead, which uses no Claude quota:

```bash
python3 src/samsara.py run patient-list-sort direct --judge-model neon
```

Scores from different judges can't be compared. Each run records its judge.

After changing the code judge's rubric or model, compare its scores with your own on old results (needs the saved results in `private-cases/golden/`). It takes `--judge-model` too:

```bash
python3 src/golden.py
```

To record a real session instead of a test case, use [Karma](docs/KARMA_DESIGN.md): archive the session, open Claude Code in this repo and type `/karma save <worktree>`. After your corrections, archive again and type `/karma close <karma-id>`. `/karma list-active` shows what isn't closed yet.

If a recorded session would make a good test, type `/karma case <karma-id>`. It drafts a private case from the record: same repo, same starting commit, your messages as the task. You approve the wording, then run it like any other case.

Each case is a folder with a `case.json` and a `task.md`. Public ones go in `cases/`. Put private ones in `private-cases/`, which git ignores, so back it up yourself. Both run the same way, by name; if a name is in both, the private one is used.

Reports are saved beside this repo, grouped by case: `samsara-runs/<case>/<arm>--<time>/report.md`. The agent runs with its permission prompts turned off and is not sandboxed, so only run cases and arms you trust.
