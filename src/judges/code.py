"""Code and test review judge."""
from judges import ask

# Yes/no checks the judge answers. A score is 1 plus a point for each yes.
CHECKS = {"code.md": {
    "fit": ["right_layer", "reuses_helpers", "only_needed_edits", "follows_conventions"],
    "clarity": ["one_job", "no_repetition", "no_extras", "flat"],
}}


def judge(model, rubric, *sections):
    checks = CHECKS.get(rubric, {})
    schema = ask.fields({  # Findings come first so the scores follow from them.
        "findings": ask.TEXTS,
        "checks": ask.fields({score: ask.fields({name: ask.YES_NO for name in names}) for score, names in checks.items()}),
        "scores": {"type": "object", "additionalProperties": {"type": "integer"}},
        "summary": ask.TEXT,
    })
    verdict = ask.ask_judge(model, schema, rubric, *sections)
    verdict["failed"] = []
    for score in checks:
        answers = verdict["checks"][score]
        verdict["scores"][score] = 1 + sum(answers.values())
        verdict["failed"] += [f"{score}: {name}" for name, yes in answers.items() if not yes]
    return verdict


def judge_code(model, task, notes, checks, diff):
    return judge(model, "code.md", f"# Task\n\n{task}", f"# Notes\n\n{notes}",
                 f"# Check results\n\n{checks}", f"# Diff\n\n{diff}")
