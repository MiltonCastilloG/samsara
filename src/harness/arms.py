"""Arm resolution, skill installation, clone setup, and agent invocation."""
import shutil, subprocess, sys, tempfile, time
from pathlib import Path
from string import Template

from common import paths


def step_position(steps, wanted):
    """Turn a step's name or number into its position."""
    for position, step in enumerate(steps):
        if wanted in (step["name"], str(position)):
            return position
    sys.exit(f"No step {wanted}. This arm has: " + ", ".join(f"{n} {step['name']}" for n, step in enumerate(steps)))


def resolve_arm(arm_name, arm, agent, model, case_name, case, answers, first, last):
    """Validate arm/step flags and return (agent, model, steps, begin, end, full, resumed, kind)."""
    if arm.run_cmd is not None:
        if agent or model:
            sys.exit(f"Arm {arm_name} defines run_cmd and cannot take --agent or --model.")
        agent = "agy" if arm.run_cmd.lstrip().startswith("agy ") else "claude"
    else:
        own_agent = arm.agent or "claude"
        agent = agent or own_agent
        model = model or (arm.model if agent == own_agent else None)
    steps = arm.steps
    if (first or last) and not steps:
        sys.exit(f"Arm {arm_name} has no steps")
    if steps and arm.prompt_prefix:
        sys.exit(f"Arm {arm_name} has steps, so its opening words belong in their prompt, not in prompt_prefix")
    if steps and arm.run_cmd is not None and '"$@"' not in arm.run_cmd:
        sys.exit(f'Arm {arm_name} has steps, so its run_cmd must pass "$@" to the agent')
    if case.gaps and not answers:
        sys.exit(f"{case_name} lists gaps, so it needs answers.md")
    begin = step_position(steps, first) if first else 0
    end = step_position(steps, last) if last else len(steps) - 1
    if steps and begin > end:
        sys.exit(f"{steps[begin]['name']} comes after {steps[end]['name']}")
    full = begin == 0 and end == len(steps) - 1
    resumed = begin > 0 and "starts" in steps[begin]
    kind = steps[end].get("judge", "code") if steps else "code"  # what the last step leaves to judge
    return agent, model, steps, begin, end, full, resumed, kind


def install_skills(arm, agent, clone, env):
    if not arm.skills:
        return
    src = Path(Template(arm.skills).substitute(env))
    dst = clone / (".agents/skills" if agent == "agy" else ".claude/skills")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)


def build_agent_cmd(arm, agent, model, prompt, prompt_dir=None):
    full_prompt = f"{arm.prompt_prefix}\n\n{prompt}" if arm.prompt_prefix else prompt
    if agent == "agy":
        if prompt_dir is not None:
            # Through a file: agy silently cuts long messages.
            Path(prompt_dir, "task.md").write_text(full_prompt)
            cmd = ["agy", "-p", "Read all of task.md in the added directory and do what it says.",
                   "--add-dir", str(prompt_dir)]
        else:
            cmd = ["agy", "-p", full_prompt]
        cmd += ["--effort", arm.effort, "--dangerously-skip-permissions", "--output-format", "stream-json", "--no-server"]
    else:
        cmd = ["claude", "-p", full_prompt, "--effort", arm.effort, "--setting-sources", "project",
               "--strict-mcp-config", "--dangerously-skip-permissions",
               "--output-format", "stream-json", "--verbose", "--forward-subagent-text"]
    if model:
        cmd += ["--model", model]
    return cmd


def install_arm(clone, arm, agent, env):
    """Run the arm's setup and copy its skills, and hide the files it adds from git, so that they never show up in a diff."""
    ours, hidden = clone / ".git/info/arm-files", clone / ".git/info/exclude"
    for name in ours.read_text().splitlines() if ours.exists() else []:  # an older version, in a frozen clone
        (clone / name).unlink(missing_ok=True)
    before = set(paths.git(clone, "ls-files", "-z", "--others").split("\0"))
    paths.sh(arm.setup, clone, env=env, check=True)
    install_skills(arm, agent, clone, env)
    added = sorted(set(paths.git(clone, "ls-files", "-z", "--others").split("\0")) - before)
    ours.parent.mkdir(exist_ok=True)
    ours.write_text("\n".join(added))
    hidden.write_text("".join(f"/{name}\n" for name in added))


def set_up(clone, case_name, case, arm, agent, env):
    """Create the clone, ready for the agent. Return the starting commit."""
    repo = paths.expand_repo(case.repo, env, case_name)
    clone.mkdir(parents=True)
    print("Setting up", clone)
    paths.git(clone, "init", "-q")
    # Fetch only the base commit: a full clone would contain the finished solution.
    paths.git(clone, "fetch", "-q", repo, case.base_commit)
    paths.git(clone, "checkout", "-q", "--detach", "FETCH_HEAD")
    paths.sh(case.setup, clone, env=env, check=True)
    install_arm(clone, arm, agent, env)
    paths.git(clone, "add", "-A")
    paths.git(clone, "commit", "-q", "--no-verify", "--allow-empty", "-m", "start")
    return paths.git(clone, "rev-parse", "HEAD").strip()


def run_agent(arm, agent, model, message, clone, env, stream, *options):
    """Send the agent one message, saving its output to stream. Return how many seconds it took."""
    began = time.time()
    with stream.open("w") as file, tempfile.TemporaryDirectory() as prompt_dir:
        if arm.run_cmd is not None:
            cmd = ["/bin/sh", "-c", arm.run_cmd, "sh", *options]
        else:
            cmd = [*build_agent_cmd(arm, agent, model, message, None if agent == "agy" and message == "Continue." else prompt_dir), *options]
        code = subprocess.run(cmd, cwd=clone, env={**env, "PROMPT": message}, stdin=subprocess.DEVNULL, stdout=file).returncode
    # The stream can't tell: it gets a success line each time the main session waits for a subagent.
    if code:
        sys.exit(f"Agent stopped with exit code {code} (see {stream})")
    return round(time.time() - began)


def claude_version():
    return subprocess.run(["claude", "--version"], text=True, stdout=subprocess.PIPE).stdout.strip()


def agy_version():
    return subprocess.run(["agy", "--version"], text=True, stdout=subprocess.PIPE).stdout.strip()


def agent_version(agent):
    return agy_version() if agent == "agy" else claude_version()
