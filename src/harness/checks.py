"""Run case checks and extract readable failure summaries."""
import re, subprocess

from common import paths

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def failure_output(output):
    """The part of a failed check's output that the report and the judge get."""
    if not output.strip():
        return "(No output. The check itself may be broken, so this failure is not proof of a bug.)"
    lines = output.splitlines()
    tests = [line for line in lines if line.lstrip(" ").startswith(("✓", "×"))]
    # Without a failed test, the reason is elsewhere, such as a test file that doesn't load.
    failed = any(line.lstrip(" ").startswith("×") for line in tests)
    return "\n".join(tests if failed else lines[-50:])


def strip_dom_dumps(output):
    """Strip ANSI codes and Testing Library DOM dumps so failure reasons stay readable."""
    kept, in_dom = [], False
    dom_starts = ("Here are the accessible roles:", "Ignored nodes:", "<body>")
    dom_ends = ("❯", "at ", "⎯", "FAIL ", "Test Files", "Tests ", "✓", "×", "✔", "✖", "$ ")
    for raw in output.splitlines():
        line = ANSI_RE.sub("", raw)
        stripped = line.lstrip()
        if not in_dom and stripped.startswith(dom_starts):
            in_dom = True
            kept.append("[DOM dump omitted]")
            continue
        if in_dom:
            if stripped.startswith(dom_ends):
                in_dom = False
            else:
                continue
        kept.append(line)
    return kept


def red_failure_output(output, max_lines=350):
    """Extract per-test failure reasons (and typecheck/lint errors) from a failed check's output."""
    if not output.strip():
        return "(No output. The check itself may be broken, so this failure is not proof of a bug.)"
    lines = strip_dom_dumps(output)
    # Vitest prints a Failed Tests / Failed Suites section with per-test errors and diffs.
    headers = [i for i, line in enumerate(lines) if "Failed Tests" in line or "Failed Suites" in line]
    if headers:
        start = headers[-1]
        # Keep the failing test list right above the last Failed Tests header too.
        summary = [line for line in lines[max(0, start - 60):start] if line.lstrip().startswith(("✓", "×", "✔", "✖", "❯"))]
        excerpt = [*summary, *lines[start:]]
    else:
        first_fail = next((i for i, line in enumerate(lines) if line.lstrip().startswith(("×", "✖", "FAIL "))), None)
        excerpt = lines[first_fail:] if first_fail is not None else lines[-120:]
    if len(excerpt) > max_lines:
        excerpt = [*excerpt[:max_lines - 20], f"... ({len(excerpt) - max_lines} lines omitted) ...", *excerpt[-20:]]
    return "\n".join(excerpt)


def read_checks(run_dir):
    report = run_dir / "report.md"
    if report.exists():
        text = report.read_text()
        marker = "\n## Checks\n\n```\n"
        if marker in text:
            return text.split(marker, 1)[1].rsplit("```", 1)[0]
    checks = run_dir / "checks.txt"
    return checks.read_text() if checks.exists() else "This case has no checks.\n"


def read_red_checks(run_dir):
    """Extract red-aware check summaries from checks.txt, falling back to report.md."""
    checks_file = run_dir / "checks.txt"
    if not checks_file.exists():
        return read_checks(run_dir)
    lines = checks_file.read_text().splitlines()
    is_header = lambda i: lines[i].startswith("$ ") and i + 1 < len(lines) and bool(re.fullmatch(r"exit -?\d+", lines[i + 1]))
    blocks, i = [], 0
    while i < len(lines):
        if is_header(i):
            cmd_line, exit_line = lines[i], lines[i + 1]
            i += 2
            body = []
            while i < len(lines) and not is_header(i):
                body.append(lines[i])
                i += 1
            blocks.append((cmd_line, exit_line, "\n".join(body)))
        else:
            i += 1
    if not blocks:
        return checks_file.read_text() or "This case has no checks.\n"
    out = []
    for cmd_line, exit_line, body in blocks:
        out.append(f"{cmd_line}\n{exit_line}\n")
        if exit_line != "exit 0":
            out.append(red_failure_output(body) + "\n")
    return "".join(out)


def run_checks(commands, clone, env, log):
    """Save every check's full output to log. Return (how many passed, a text with each command's result)."""
    # Color codes would hide the ✓ and × lines.
    env = {**env, "NO_COLOR": "1"}
    env.pop("FORCE_COLOR", None)
    passed, text = 0, "" if commands else "This case has no checks.\n"
    with log.open("w") as file:
        for cmd in commands:
            done = paths.sh(cmd, clone, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            passed += done.returncode == 0
            head = f"$ {cmd}\nexit {done.returncode}\n"
            file.write(f"{head}{done.stdout}\n")
            text += head
            if done.returncode:
                text += failure_output(done.stdout) + "\n"
    return passed, text
