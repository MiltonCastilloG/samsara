# Samsara

A small command-line tool for testing agentic workflows. It answers: *"I changed a skill or prompt. Did it help, hurt, or make no difference?"*

It runs a coding agent on a fixed task, runs the repo's checks, has an LLM judge review the result, and writes one short report. You make the decision.

> **Status:** planned, not built yet. This describes v1. See the [design](docs/SAMSARA_DESIGN.md), the [implementation plan](docs/SAMSARA_IMPLEMENTATION.md) and [possible upgrades](docs/SAMSARA_POSSIBLE_UPGRADES.md).

## Dependencies

To run Samsara:

| Dependency | Used for |
|---|---|
| Python 3.11+ | Samsara itself; standard library only, nothing to `pip install` |
| Git | Cloning the target repo and capturing the diff |
| [Claude Code](https://code.claude.com) (`claude`) | Running the agent. Sign in from a terminal with `claude auth login` |
| Antigravity CLI (`agy`) | The two judge calls, on Gemini. Sign in with `agy login` |

Depending on what you test:

| Dependency | Used for |
|---|---|
| Node.js and pnpm | Installing and checking the sample app in the first case |
| Shinobu 3.0 | The `shinobu` arm only. Expected at `shinobu-3.0`, beside this repo |

To work on Samsara:

| Dependency | Used for |
|---|---|
| pytest | The tests. On Fedora: `sudo dnf install python3-pytest` |

## Setup

Tell Samsara where the sample app's repo is, as a local path or URL:

```bash
export SAMPLE_APP=<path or URL of the sample app>
```

## Usage

```bash
python3 samsara.py run patient-list-sort direct
```

```bash
python3 samsara.py list
```

Reports are saved in `samsara-runs`, beside this repo. The agent runs with its permission prompts turned off and is not sandboxed, so only run cases and arms you trust.

## Tests

```bash
python3 -m pytest
```
