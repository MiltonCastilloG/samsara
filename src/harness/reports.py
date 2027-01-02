"""Write run reports and print summary tables."""
import json, sys

from common import paths

# What `list <case>` shows for each kind of run: column title and key in run.json.
COLUMNS = {
    "code": [("steps", "steps"), ("checks", "checks"), ("corr", "correctness"), ("tests", "tests"), ("fit", "fit"), ("clar", "clarity"),
             ("judge", "judge"), ("incomplete", "incomplete")],
    "plan": [("gaps", "gaps_asked"), ("unneeded", "unnecessary_questions"), ("shown", "plan_shown"),
             ("answers", "answers_followed"), ("failures", "failures_covered"), ("misses", "plan_misses"),
             ("words", "plan_words"), ("judge", "judge")],
    "red": [("steps", "steps"), ("checks", "checks"), ("tests_only", "tests_only"), ("right_fail", "right_failure"),
            ("broken", "updates_broken_tests"), ("behavior", "behavior_focused"), ("isolated", "isolated"),
            ("misses", "red_misses"), ("judge", "judge")],
}


def write_report(out, run_id, numbers, checks=None, verdict=None, details=None, judge_error=None, section="Code"):
    (out / "run.json").write_text(json.dumps(numbers, indent=2))
    report = [f"# {run_id}", "", *(f"- {k}: {v}" for k, v in numbers.items())]
    if verdict:
        report += ["", "## Code", "", verdict["summary"], "",
                   *(f"- no to {name}" for name in verdict["failed"]), *(f"- {f}" for f in verdict["findings"])]
    elif details:
        report += ["", *details]
    elif judge_error:
        report += ["", f"## {section}", "", f"Judge failed: {judge_error}"]
    if checks is not None:
        report += ["", "## Checks", "", "```", checks + "```"]
    report.append("")
    (out / "report.md").write_text("\n".join(report))


def list_all(case_name=None):
    if case_name:
        paths_list = sorted((paths.RUNS / case_name).glob("*/run.json"), key=lambda p: p.stat().st_mtime)
        if not paths_list:
            sys.exit(f"No runs for {case_name}")
        rows = {"code": [], "plan": [], "red": []}
        for path in paths_list:
            d = json.loads(path.read_text())
            sec = d.get("seconds")
            mode = d.get("mode") if d.get("mode") in rows else "code"
            rows[mode].append([
                path.parent.name,
                f"{sec // 60}m{sec % 60:02d}s" if isinstance(sec, int) else "-",
                f"${d['cost_usd']:.2f}" if "cost_usd" in d else "-",
                *(str(d.get(key, "-")) for _, key in COLUMNS[mode])])
        # Separate tables, because code, plan and red results can't be compared.
        for mode, found in rows.items():
            if found:
                table = [["run", "time", "cost", *(name for name, _ in COLUMNS[mode])], *found]
                widths = [max(map(len, column)) for column in zip(*table)]
                print(*("  ".join(map(str.ljust, row, widths)).rstrip() for row in table), sep="\n", end="\n\n")
        return
    for kind in ("cases", "private-cases"):
        print(f"{kind}:", *sorted(p.parent.name for p in paths.ROOT.glob(f"{kind}/*/case.json")))
    for path in sorted(paths.FREEZES.glob("*/freeze.json")):
        print("freeze:", json.loads(path.read_text())["run"])
    print("arms:", *sorted(p.stem for p in paths.ROOT.glob("arms/*.json")))
    for path in sorted(paths.RUNS.glob("*/*/run.json"), key=lambda p: p.stat().st_mtime)[-10:]:
        print(f"\n{path.parent.relative_to(paths.RUNS)}\n  " + "  ".join(f"{k}={v}" for k, v in json.loads(path.read_text()).items()))
