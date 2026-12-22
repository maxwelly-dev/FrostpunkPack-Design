"""Local control CLI: python -m tools.oversee --db state.sqlite <command>."""

import argparse
import json

from .pipeline import PipelineRunner
from .continuous import run_continuously


def main() -> int:
    parser = argparse.ArgumentParser(description="Control a local BB prompt pipeline")
    parser.add_argument("--db", required=True, help="SQLite state file")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("config")
    for name in ("pause", "resume", "cancel", "inspect", "run"):
        command = commands.add_parser(name)
        command.add_argument("run_id")
        if name == "resume":
            command.add_argument("--wait-seconds", type=float, default=1)
        if name == "run":
            command.add_argument("--wait-seconds", type=float, default=30,
                                 help="maximum seconds to wait for each in-flight stage")
            command.add_argument("--poll-seconds", type=float, default=5,
                                 help="seconds between checks after a timeout or queued send")
    args = parser.parse_args()
    runner = PipelineRunner(args.db)
    if args.command == "start":
        result = {"run_id": runner.start(args.config)}
    elif args.command == "resume":
        result = runner.resume(args.run_id, wait_seconds=args.wait_seconds,
                               allow_operator_resume=True)
    elif args.command == "run":
        try:
            result = run_continuously(runner, args.run_id, poll_seconds=args.poll_seconds,
                                      wait_seconds=args.wait_seconds)
        except KeyboardInterrupt:
            print(f"{args.run_id}: interrupted; checkpoint preserved")
            return 130
        return 0 if result["run"]["state"] == "completed" else 1
    else:
        if args.command == "pause":
            runner.pause(args.run_id)
        elif args.command == "cancel":
            runner.cancel(args.run_id)
        result = runner.inspect(args.run_id)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
