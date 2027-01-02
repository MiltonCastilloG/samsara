"""Shared paths, constants, and shell/git helpers."""
import subprocess, sys
from pathlib import Path
from string import Template

SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
RUNS = ROOT.parent / "samsara-runs"
CLONES = ROOT.parent / "samsara-clones"
FREEZES = ROOT.parent / "samsara-freezes"  # one per case

AGENTS = ("claude", "agy")
AGY_HOOKS = ".agents/hooks.json"


def sh(cmd, cwd, **kw):
    return subprocess.run(cmd, shell=True, cwd=cwd, text=True, **kw)


def git(clone, *args):
    return subprocess.run(["git", *args], cwd=clone, text=True, check=True, stdout=subprocess.PIPE).stdout


def case_folder(case_name):
    folder = ROOT / "private-cases" / case_name
    return folder if folder.exists() else ROOT / "cases" / case_name


def expand_repo(repo, env, case_name):
    try:
        return Template(repo).substitute(env)
    except KeyError as missing:
        sys.exit(f"Environment variable {missing.args[0]} is not set (needed by {case_name}/case.json)")


def find_run(run_ref):
    out = Path(run_ref)
    return (out if out.exists() else RUNS / run_ref).resolve()
