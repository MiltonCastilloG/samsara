"""Record a real Claude Code or Antigravity session: what it left behind, what it cost, and what changed afterwards."""
import argparse
from pathlib import Path

from common.paths import AGENTS
from recorder import commands


def main():
    folder = lambda text: Path(text).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(required=True)
    p = subcommands.add_parser("sessions", help="list the sessions that worked in a folder")
    p.add_argument("folder", type=folder)
    p.add_argument("--agent", choices=AGENTS, default="claude", help="default: %(default)s")
    p.set_defaults(run=commands.sessions)
    p = subcommands.add_parser("save", help="record finished sessions")
    p.add_argument("karma_id")
    p.add_argument("folder", type=folder)
    p.add_argument("session", nargs="+")
    p.add_argument("--base", help="commit the work started from")
    p.add_argument("--agent", choices=AGENTS, default="claude", help="default: %(default)s")
    p.set_defaults(run=commands.save)
    p = subcommands.add_parser("close", help="record what changed since save")
    p.add_argument("karma_id")
    p.add_argument("session", nargs="*", help="leave out if you only edited by hand")
    p.add_argument("--note", help="what was corrected, and why")
    p.add_argument("--agent", choices=AGENTS, help="default: saved record's agent")
    p.set_defaults(run=commands.close)
    p = subcommands.add_parser("case", help="draft a private Samsara case from a saved record")
    p.add_argument("karma_id")
    p.add_argument("--setup", help="command that prepares a fresh clone")
    p.add_argument("--check", action="append", default=[], help="command that must pass; repeat for more")
    p.set_defaults(run=commands.case)
    p = subcommands.add_parser("list-active", help="list what is saved but not closed")
    p.set_defaults(run=commands.list_active)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
