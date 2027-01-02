"""Red-phase test diff judge."""
from judges import ask

# Yes/no checks for the red-phase judge. Explained in red.md.
RED_CHECKS = ["tests_only", "right_failure", "updates_broken_tests", "behavior_focused", "isolated"]


def red_notes(judge_notes, folder, plan):
    parts = [judge_notes]
    answers = folder / "answers.md"
    if not plan and answers.exists():
        parts.append(f"## Answers\n\n{answers.read_text()}")
    return "\n\n".join(part for part in parts if part.strip())


def judge_red(model, task, plan, notes, checks, diff):
    """Judge the red-phase test diff and check output against the task (and settled plan, if any)."""
    schema = ask.fields({  # Findings come first so checks and misses follow from them.
        "findings": ask.TEXTS,
        "checks": ask.fields({name: ask.YES_NO for name in RED_CHECKS}),
        "misses": ask.TEXTS,
        "summary": ask.TEXT,
    })
    sections = [f"# Task\n\n{task}"]
    if plan:
        sections.append(f"# Settled plan\n\n{plan}")
    if notes:
        sections.append(f"# Notes\n\n{notes}")
    sections += [f"# Check results\n\n{checks}", f"# Diff\n\n{diff}"]
    verdict = ask.ask_judge(model, schema, "red.md", *sections)
    numbers = {
        **verdict["checks"],
        "red_misses": len(verdict["misses"]),
        "judge": ask.JUDGES[model][1],
        "red_rubric": ask.rubric_hash("red.md"),
    }
    failed = [name for name, yes in verdict["checks"].items() if not yes]
    details = [
        "## Red", "", verdict["summary"], "",
        *(f"- no to {name}" for name in failed),
        *(f"- misses: {miss}" for miss in verdict["misses"]),
        *(f"- {finding}" for finding in verdict["findings"]),
    ]
    return numbers, details
