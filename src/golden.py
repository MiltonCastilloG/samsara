"""Test the code judge: score results you have already scored, and compare."""
import argparse, json
from concurrent.futures import ThreadPoolExecutor

from common import paths
from judges.ask import add_judge_flag
from judges.code import judge_code

# One folder per scored result, holding what `run` gives the judge: task.md, checks.md and diff.patch.
GOLDEN = paths.ROOT / "private-cases" / "golden"


def score(entry):
    task, checks, diff = ((GOLDEN / entry["id"] / name).read_text() for name in ("task.md", "checks.md", "diff.patch"))
    try:
        return judge_code(args.judge_model, task, "", checks, diff)
    except Exception as error:
        return {"scores": {}, "failed": [], "findings": [f"JUDGE CALL FAILED: {error}"[:200]]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    add_judge_flag(parser)
    args = parser.parse_args()
    entries = json.loads((paths.ROOT / "golden.json").read_text())
    gaps = {}
    with ThreadPoolExecutor(4) as pool:
        for entry, verdict in zip(entries, pool.map(score, entries)):
            print(f"\n{entry['id']}")
            for name, human in entry["human"].items():
                given = verdict["scores"].get(name)
                print(f"  {name}: you {human}, judge {given}")
                if given is not None:
                    gaps.setdefault(name, []).append(abs(given - human))
            print("  no to:", ", ".join(verdict["failed"]) or "none")
            print(*(f"  - {finding[:200]}" for finding in verdict["findings"]), sep="\n")
    print("\nAverage distance from your score (lower is better)")
    for name, values in gaps.items():
        print(f"  {name}: {sum(values) / len(values):.1f}")
