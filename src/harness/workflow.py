"""Orchestrate end-to-end Samsara runs and re-judging."""
import json, os, shutil, sys, time
from string import Template

from common import paths, streams
from harness import arms, checks as check_runner, configs, freezes, reports
from judges import ask, code as code_judge, plan as plan_judge, red as red_judge


def judge_run(kind, judge_model, out, run_id, numbers, folder, case, task,
              checks=None, diff="", plan="", questions="", answers=None, catch_errors=False):
    """Run the judge for a plan, red, or code run and update run.json and report.md."""
    try:
        if kind == "plan":
            verdict, details = plan_judge.judge_plan(judge_model, task, answers, case.gaps, questions, plan)
            reports.write_report(out, run_id, {**numbers, **verdict}, details=details)
        elif kind == "red":
            notes = red_judge.red_notes(case.judge_notes, folder, plan)
            verdict, details = red_judge.judge_red(judge_model, task, plan, notes, checks, diff)
            reports.write_report(out, run_id, {**numbers, **verdict}, checks, details=details, section="Red")
        else:
            verdict = code_judge.judge_code(judge_model, task, case.judge_notes, checks, diff)
            updated = {
                **numbers, **verdict["scores"],
                "judge": ask.JUDGES[judge_model][1],
                "code_rubric": ask.rubric_hash("code.md"),
            }
            reports.write_report(out, run_id, updated, checks, verdict=verdict)
    except Exception as error:
        if not catch_errors:
            raise
        print(f"Judge failed: {error}", file=sys.stderr)
        if kind == "plan":
            reports.write_report(out, run_id, numbers, details=[f"Judge failed: {error}"])
        else:
            reports.write_report(out, run_id, numbers, checks, judge_error=error, section="Red" if kind == "red" else "Code")


def run(case_name, arm_name, judge_model, agent=None, model=None, first=None, last=None):
    folder = paths.case_folder(case_name)
    case = configs.load_case(folder / "case.json")
    task = (folder / "task.md").read_text()
    answers = (folder / "answers.md").read_text() if (folder / "answers.md").exists() else None
    arm = configs.load_arm(paths.ROOT / "arms" / f"{arm_name}.json")
    agent, model, steps, begin, end, full, resumed, kind = arms.resolve_arm(
        arm_name, arm, agent, model, case_name, case, answers, first, last)
    version = freezes.case_version(case, task)

    run_id = f"{case_name}/{arm_name}--{time.strftime('%Y%m%d-%H%M%S')}"
    # The clone path can show up in check output, which the code judge reads, so it leaves out the arm.
    out, clone = paths.RUNS / run_id, paths.CLONES / run_id.split("--")[-1]
    env = {**os.environ, "PROMPT": task, "WORKSPACE": str(paths.ROOT.parent),
           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}  # wait for background subagents, however long
    freeze_folder, frozen = freezes.load_freeze(case_name, version, agent, resumed) if begin else (None, None)
    session, frozen_usage = None, {}
    if resumed:
        clone, session, frozen_usage = freezes.restore(freeze_folder, frozen, begin, arm, agent, env)
        start, messages = frozen["start"], ["Continue."]
    else:
        start, messages = arms.set_up(clone, case_name, case, arm, agent, env), [task]
        if steps:
            plan = (freeze_folder / "plan.md").read_text() if begin else ""
            messages = [Template(steps[begin]["prompt"]).substitute(TASK=task, PLAN=plan)]
            if begin == 0 and answers:
                # A message that starts with "-", as a list of answers does, would be read as a command-line option.
                messages.append(f"My answers:\n\n{answers}")
    out.mkdir(parents=True)

    settings = []
    if steps:
        if agent == "agy":
            freezes.install_agy_hooks(out, clone, steps, end, full, session)
        else:
            settings = ["--settings", freezes.hook_settings(out, clone, steps, end, full)]
    seconds, turns, run_streams, traces = 0, [], [], []
    for turn, message in enumerate(messages, 1):
        print(f"Running {arm_name} ({agent})" + (f", message {turn}" if len(messages) > 1 else ""))
        run_streams.append(out / ("stream.jsonl" if turn == 1 else f"stream{turn}.jsonl"))
        resume = (["--conversation", session] if agent == "agy" else ["--resume", session]) if session else []
        seconds += arms.run_agent(arm, agent, model, message, clone, env, run_streams[-1], *resume, *settings)
        metrics, trace = streams.read_stream(run_streams[-1])
        turns.append(metrics)
        traces.append(trace)
        session = streams.stream_session(run_streams[-1]) if steps else None
        if any(signal["signal"] == "stop" for signal in freezes.read_signals(out)):
            break
    if steps and agent == "agy":
        (clone / paths.AGY_HOOKS).unlink(missing_ok=True)  # the project's checks may read every file
    (out / "trace.md").write_text("\n\n".join(traces))
    # After a resume, cost and tokens already include the earlier messages. The rest is counted from each stream.
    metrics = {**turns[-1], **{name: sum(turn[name] for turn in turns) for name in ("subagents", "tool_calls", "tool_errors")}}
    for key, value in frozen_usage.items():
        if key in metrics:
            metrics[key] = max(0, metrics[key] - value)
    if agent == "agy":
        metrics.update({name: metrics[name] + value for name, value in streams.agy_subagent_numbers(run_streams).items()})

    signals = freezes.read_signals(out)
    started = [signal["step"] for signal in signals if signal["signal"] == "start"]
    if resumed and begin not in started:
        sys.exit(f"The agent never started {steps[begin]['name']} (see {out / 'trace.md'}, clone in {clone})")
    used_model = model or streams.stream_model(run_streams[0])
    about = {"agent": agent, **({"model": used_model} if used_model else {})}
    if steps and not full:
        about["steps"] = steps[begin]["name"] + (f" to {steps[end]['name']}" if end > begin else "")
        if begin:
            about["freeze"] = frozen["run"].split("/")[-1]
        stopped = any(signal["signal"] == "stop" for signal in signals)
        if end < len(steps) - 1 and not stopped:
            about["stopped"] = f"no: {steps[end + 1]['name']} never started"
        if stopped and "starts" in steps[end + 1]:  # the refused call isn't the agent's work or its mistake
            metrics.update({name: max(0, metrics[name] - 1) for name in ("subagents", "tool_calls", "tool_errors")})
    missing = [step["name"] for position, step in enumerate(steps[begin:end + 1], begin)
               if "starts" in step and position not in started]
    if missing:
        about["incomplete"] = f"{', '.join(missing)} never started"
    plan = ""
    if steps and begin == 0:
        # Up to the first step or the stop: a stopped agent may add a closing message.
        before = (signals[0].get("step_idx") if agent == "agy" else signals[0]["tool_use"]) if signals else None
        plan = streams.longest_message(run_streams[-1], before)
        (out / "plan.md").write_text(plan)
    elif freeze_folder and (freeze_folder / "plan.md").exists():
        plan = (freeze_folder / "plan.md").read_text()
        (out / "plan.md").write_text(plan)

    paths.git(clone, "add", "-A")
    # -W shows whole functions: the judge misses bugs in code it cannot see.
    diff = paths.git(clone, "diff", "--cached", "-W", start)
    (out / "diff.patch").write_text(diff)
    numbers = {**about, "seconds": seconds, **metrics,
               "diff": paths.git(clone, "diff", "--cached", "--shortstat", start).strip()}

    if kind == "plan":
        first_res = streams.last_result(run_streams[0])
        questions = first_res.get("result") or first_res.get("response") or streams.longest_message(run_streams[0])
        (out / "questions.md").write_text(questions)
        numbers = {"mode": "plan", **numbers, "plan_words": len(plan.split())}
        reports.write_report(out, run_id, numbers, details=["Not judged yet."])
        print("Judging")
        judge_run("plan", judge_model, out, run_id, numbers, folder, case, task,
                  plan=plan, questions=questions, answers=answers, catch_errors=True)
    else:
        print("Checking")
        commands = case.checks
        passed, checks = check_runner.run_checks(commands, clone, env, out / "checks.txt")
        if kind == "red":
            checks = check_runner.read_red_checks(out)
        numbers = {**({"mode": kind} if kind in ("red", "none") else {}), **numbers, "checks": f"{passed}/{len(commands)}"}
        reports.write_report(out, run_id, numbers, checks)
        if kind in ("code", "red"):
            print("Judging")
            judge_run(kind, judge_model, out, run_id, numbers, folder, case, task,
                      checks=checks, diff=diff, plan=plan, catch_errors=True)

    if full and any("starts" in step for step in steps):
        freezes.finish_freezes(out, run_id, clone, start, steps, version, plan, agent, run_streams)
    shutil.rmtree(clone)
    print(out / "report.md")


def rejudge(run_ref, judge_model):
    out = paths.find_run(run_ref)
    if not (out / "run.json").exists() or not (out / "diff.patch").exists():
        sys.exit(f"Not a run folder: {run_ref}")
    case_name = out.parent.name
    numbers = json.loads((out / "run.json").read_text())
    mode = numbers.get("mode", "code")
    if mode == "none":
        sys.exit(f"{run_ref} stopped at a step that isn't judged")
    folder = paths.case_folder(case_name)
    case = configs.load_case(folder / "case.json")
    task = (folder / "task.md").read_text()
    run_id = f"{case_name}/{out.name}"
    print("Judging", run_id)
    if mode == "plan":
        answers = (folder / "answers.md").read_text() if case.gaps else None
        judge_run("plan", judge_model, out, run_id, numbers, folder, case, task,
                  plan=(out / "plan.md").read_text(), questions=(out / "questions.md").read_text(), answers=answers)
    else:
        plan = (out / "plan.md").read_text() if (out / "plan.md").exists() else ""
        checks = check_runner.read_red_checks(out) if mode == "red" else check_runner.read_checks(out)
        judge_run(mode, judge_model, out, run_id, numbers, folder, case, task,
                  checks=checks, diff=(out / "diff.patch").read_text(), plan=plan)
    print(out / "report.md")
