"""Questions and plan judge."""
from judges import ask

# What a plan should cover besides the answers. Explained in plan.md.
FAILURES = ["failed_load", "failed_save", "corrupt_data"]


def judge_plan(model, task, answers, gaps, questions, plan):
    """Judge the two replies apart: the answers and the plan reveal gaps the agent never asked about."""
    names = [f"gap_{number}" for number in range(1, len(gaps) + 1)]
    task, listed = f"# Task\n\n{task}", "# Open decisions\n\n" + "\n".join(map("- {}: {}".format, names, gaps))
    asked = ask.ask_judge(model, ask.fields({
        "gaps": ask.fields({name: ask.fields({"quote": ask.TEXT, "status": {"enum": ["asked", "assumed", "missed"]}})
                            for name in names}),
        "unnecessary_questions": ask.TEXTS,
    }), "questions.md", task, listed, f"# Reply\n\n{questions}") if gaps else None
    planned = ask.ask_judge(model, ask.fields({
        "plan_shown": ask.YES_NO,
        "gaps": ask.fields({name: ask.fields({"note": ask.TEXT, "followed": ask.YES_NO}) for name in names}),
        "failures": ask.fields({name: ask.fields({"note": ask.TEXT, "status": {"enum": ["covered", "missing", "not_applicable"]}})
                                for name in FAILURES}),
        "misses": ask.TEXTS,
        "summary": ask.TEXT,
    }), "plan.md", task, *([listed, f"# Answers\n\n{answers}"] if gaps else []), f"# Reply\n\n{plan}")

    followed = [planned["gaps"][name] for name in names]
    failures = [failure["status"] for failure in planned["failures"].values()]
    numbers = {
        **({"gaps_asked": f"{sum(asked['gaps'][name]['status'] == 'asked' for name in names)}/{len(gaps)}",
            "unnecessary_questions": len(asked["unnecessary_questions"])} if gaps else {}),
        "plan_shown": planned["plan_shown"],
        **({"answers_followed": f"{sum(gap['followed'] for gap in followed)}/{len(gaps)}"} if gaps else {}),
        "failures_covered": f"{failures.count('covered')}/{len(failures) - failures.count('not_applicable')}",
        "plan_misses": len(planned["misses"]),
        "judge": ask.JUDGES[model][1],
        "plan_rubric": ask.rubric_hash("questions.md", "plan.md"),
    }
    details = [*(["## Questions", "",
                  *(f"- {asked['gaps'][name]['status']}: {gap}" for gap, name in zip(gaps, names)),
                  *(f"- unnecessary: {question}" for question in asked["unnecessary_questions"]), ""] if gaps else []),
               "## Plan", "", planned["summary"], "",
               *(f"- answer followed: {gap}" if found["followed"] else f"- answer NOT followed: {gap} ({found['note']})"
                 for gap, found in zip(gaps, followed)),
               *(f"- {name} {found['status']}: {found['note']}" for name, found in planned["failures"].items()),
               *(f"- misses: {miss}" for miss in planned["misses"])]
    return numbers, details
