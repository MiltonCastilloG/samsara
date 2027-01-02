"""Run a coding agent on a fixed task, check and judge the result, write a short report."""
import argparse

from common.paths import AGENTS
from harness import freezes, reports, workflow
from judges.ask import add_judge_flag


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="run an arm on a case")
    run_parser.add_argument("case")
    run_parser.add_argument("arm")
    run_parser.add_argument("--from", dest="first", metavar="STEP", help="start at this step, from the case's freeze")
    run_parser.add_argument("--to", dest="last", metavar="STEP", help="stop when this step is done")
    run_parser.add_argument("--agent", choices=AGENTS, help="agent for declarative arms (default: claude)")
    run_parser.add_argument("--model", help="model override for declarative arms")
    add_judge_flag(run_parser)
    rejudge_parser = commands.add_parser("rejudge", help="re-run the judge on a saved run")
    rejudge_parser.add_argument("run", help="run folder path or <case>/<arm>--<time>")
    add_judge_flag(rejudge_parser)
    freeze_parser = commands.add_parser("freeze", help="accept a full run as its case's freeze, replacing the old one")
    freeze_parser.add_argument("run", help="run folder path or <case>/<arm>--<time>")
    list_parser = commands.add_parser("list", help="show cases, arms and recent runs")
    list_parser.add_argument("case", nargs="?", help="show a table of runs for one case")
    args = parser.parse_args()
    if args.command == "run":
        workflow.run(args.case, args.arm, args.judge_model, args.agent, args.model, args.first, args.last)
    elif args.command == "freeze":
        freezes.accept_freeze(args.run)
    elif args.command == "rejudge":
        workflow.rejudge(args.run, args.judge_model)
    else:
        reports.list_all(args.case)


if __name__ == "__main__":
    main()
