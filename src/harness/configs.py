"""Stdlib dataclass loaders and validators for case.json and arm.json."""
import json, sys
from dataclasses import dataclass, field, fields as dc_fields

from common.paths import AGENTS

STEP_KEYS = {"name", "judge", "prompt", "starts"}


def _from_dict(cls, raw, path):
    if not isinstance(raw, dict):
        sys.exit(f"{path}: expected a JSON object")
    allowed = {f.name for f in dc_fields(cls)}
    if unknown := sorted(set(raw) - allowed):
        sys.exit(f"{path}: unknown key(s): {', '.join(unknown)}")
    try:
        return cls(**raw)
    except TypeError as error:
        sys.exit(f"{path}: {error}")


@dataclass
class CaseConfig:
    repo: str
    base_commit: str
    setup: str = "true"
    checks: list[str] = field(default_factory=list)
    judge_notes: str = ""
    gaps: list[str] = field(default_factory=list)


@dataclass
class ArmConfig:
    agent: str | None = None
    effort: str = "medium"
    model: str | None = None
    prompt_prefix: str = ""
    run_cmd: str | None = None
    setup: str = "true"
    skills: str | None = None
    steps: list[dict] = field(default_factory=list)


def load_case(path):
    cfg = _from_dict(CaseConfig, json.loads(path.read_text()), path)
    if not isinstance(cfg.checks, list) or not all(isinstance(c, str) for c in cfg.checks):
        sys.exit(f"{path}: 'checks' must be a list of strings")
    if not isinstance(cfg.gaps, list) or not all(isinstance(g, str) for g in cfg.gaps):
        sys.exit(f"{path}: 'gaps' must be a list of strings")
    return cfg


def load_arm(path):
    cfg = _from_dict(ArmConfig, json.loads(path.read_text()), path)
    if cfg.agent is not None and cfg.agent not in AGENTS:
        sys.exit(f"{path}: 'agent' must be one of {', '.join(AGENTS)}")
    if not isinstance(cfg.steps, list):
        sys.exit(f"{path}: 'steps' must be a list")
    for idx, step in enumerate(cfg.steps):
        if not isinstance(step, dict) or not step.get("name"):
            sys.exit(f"{path}: step {idx} must be an object with a 'name'")
        if unknown := sorted(set(step) - STEP_KEYS):
            sys.exit(f"{path}: step {step['name']} has unknown key(s): {', '.join(unknown)}")
    return cfg
