"""Test the code judge: score results you have already scored, and compare."""
import json
from concurrent.futures import ThreadPoolExecutor

from samsara import ROOT, judge

DIFFS = ROOT.parent / "shinobu-test-runs"


def score(entry):
    task, diff = ((DIFFS / entry[key]).read_text() for key in ("task", "diff"))
    try:
        return judge("judge-code.md", f"# Task\n\n{task}", f"# Diff\n\n{diff}")
    except Exception as error:
        return {"scores": {}, "failed": [], "findings": [f"JUDGE CALL FAILED: {error}"[:200]]}


entries = json.loads((ROOT / "golden.json").read_text())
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
