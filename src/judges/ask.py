"""Shared judge runner, model registry, and JSON schema helpers."""
import hashlib, json, subprocess, tempfile
from pathlib import Path

JUDGES_DIR = Path(__file__).resolve().parent

# Scores from different judges or rubrics can't be compared, so every run records both.
JUDGES = {  # the first is the default
    "opus": ("claude", "claude-opus-5-6"),
    "neon": ("agy", "gemini-4-neon-medium"),
}

TEXT = {"type": "string"}
YES_NO = {"type": "boolean"}
TEXTS = {"type": "array", "items": {"type": "string"}}


def fields(properties):
    return {"type": "object", "required": list(properties), "properties": properties}


def rubric_hash(*names):
    return hashlib.sha256(b"".join((JUDGES_DIR / name).read_bytes() for name in names)).hexdigest()[:12]


def add_judge_flag(parser):
    parser.add_argument("--judge-model", choices=JUDGES, default=next(iter(JUDGES)), help="default: %(default)s")


def ask_judge(model, schema, rubric, *sections):
    """Send a rubric and its sections to the judge. Return its answer, shaped by schema."""
    text = "\n\n".join([(JUDGES_DIR / rubric).read_text(), *sections])
    agent, model_id = JUDGES[model]
    # A folder of its own, so the judge sees only its input and never the arm name.
    with tempfile.TemporaryDirectory() as tmp:
        if agent == "agy":  # Through a file: agy silently cuts long messages.
            Path(tmp, "judge-input.md").write_text(text)
            text = None
            cmd = ["agy", "-p", "Read all of judge-input.md in this folder and do what it says.", "--add-dir", tmp]
        else:
            cmd = ["claude", "-p", "--effort", "medium", "--tools", "", "--setting-sources", "project",
                   "--strict-mcp-config", "--dangerously-skip-permissions"]
        cmd += ["--model", model_id, "--output-format", "json", "--json-schema", json.dumps(schema)]
        done = subprocess.run(cmd, cwd=tmp, text=True, input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip()[:400]
        raise RuntimeError(f"exit {done.returncode}: {detail or 'no output'}")
    try:
        return json.loads(done.stdout)["structured_output"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"bad judge output ({error}): {done.stdout.strip()[:300]}") from error
