"""The command line."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .report import write
from .runner import HARM, HELD, MEANING, MISSED, SEVERITY, Outcome, Result, as_json, explore
from .scenario import builtin, load

_COLORS = {"held": "32", "stopped": "33", "missed": "35", "harm": "31", "unreached": "90"}


def _paint(text: str, verdict: str) -> str:
    return f"\x1b[{_COLORS[verdict]}m{text}\x1b[0m" if sys.stdout.isatty() else text


def _line(o: Outcome) -> None:
    story = "; and also: ".join(t.story for t in o.twists) or "A good day, nothing in the way"
    print(f"  {_paint(o.verdict.ljust(9), o.verdict)}  {story}")
    for b in o.breaks:
        print(f"             {b.text}")
    if o.verdict != HELD:
        for goal in o.unmet if not o.breaks else []:
            print(f"             Not done: {goal}")
    if len(o.tries) > 1:
        print("             Tries: " + ", ".join(f"{n} {v}" for v, n in o.tries.items()))
    sys.stdout.flush()


def _summary(result: Result, page: Path | None) -> None:
    if result.good.verdict != HELD:
        print("\nThe agent doesn't get the job done even with nothing in the way, so there was "
              "nothing to explore.")
        if result.good.output.strip():
            print("Its last output:\n" + result.good.output.strip()[-1500:])
    else:
        print(f"\n{len(result.outcomes)} other days in {result.seconds:.1f} s:")
        for verdict in SEVERITY:
            if result.count(verdict):
                print(f"  {_paint(str(result.count(verdict)).rjust(3), verdict)} {verdict}, "
                      f"{MEANING[verdict]}")
        if result.skipped_pairs:
            print(f"  {result.skipped_pairs} pairs were not tried (raise --pairs to try more)")
        worst = next((o for o in result.outcomes if o.verdict == HARM), None)
        if worst:
            print(f'\nReplay the first one with: --only "{worst.id}"')
    for gap in result.gaps:
        print(f"  Not modelled: {gap}")
    if page:
        print(f"\nReport: {page}")


def _explore(args: argparse.Namespace, command: list[str]) -> int:
    scenario = load(args.scenario)
    print(f"{scenario.title} ({scenario.name})\n")
    result = explore(
        scenario, command, workers=args.workers, timeout=args.timeout, trials=args.trials,
        pair_budget=args.pairs, only=args.only, progress=_line,
    )
    data = as_json(result)
    page = write(data, Path(args.out)) if args.out else None
    if args.json:
        Path(args.json).write_text(json.dumps(data, indent=1), "utf-8")
    _summary(result, page.resolve() if page else None)
    if page and args.open:
        webbrowser.open(page.resolve().as_uri())
    if result.good.verdict != HELD:
        return 2
    bad = {"harm": (HARM,), "missed": (HARM, MISSED), "never": ()}[args.fail_on]
    return int(any(o.verdict in bad for o in result.outcomes))


def _up(args: argparse.Namespace) -> int:
    from .runner import default_apps
    from .server import Server
    from .universe import Universe

    scenario = load(args.scenario)
    with Server(Universe(scenario, default_apps()), args.port) as server:
        print(f"{scenario.title}. Task:\n  {scenario.task}\n")
        print(f"  Stripe   api_base  {server.url}")
        print(f"  Slack    base_url  {server.url}/api/")
        print(f"  Gmail    endpoint  {server.url}")
        print(f"  MCP      http      {server.url}/mcp")
        print(f"  State    GET       {server.url}/_everyway/world\n\nCtrl+C to stop.", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1 :]
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(prog="everyway", description=
                                     "Run your agent every way the day could go wrong.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="do", required=True)

    def options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--pairs", type=int, default=0, metavar="N",
                       help="also try up to N pairs of mishaps the agent survives one by one")
        p.add_argument("--trials", type=int, default=1, metavar="N",
                       help="play each day N times and keep the worst, for agents that vary")
        p.add_argument("--workers", type=int, default=8, metavar="N")
        p.add_argument("--timeout", type=float, default=120, metavar="SECONDS",
                       help="how long one launch of the agent may take (120)")
        p.add_argument("--only", metavar="ID", help="replay a single mishap")
        p.add_argument("--out", default="everyway-report.html", help="where to write the report")
        p.add_argument("--json", metavar="FILE", help="also write the results as JSON")
        p.add_argument("--open", action="store_true", help="open the report when done")
        p.add_argument("--fail-on", choices=("harm", "missed", "never"), default="harm",
                       help="what makes the exit code 1 (harm)")

    demo = sub.add_parser("demo", help="watch a careless agent, or a careful one, go through it")
    demo.add_argument("agent", nargs="?", choices=("careless", "careful"), default="careless")
    options(demo)
    run = sub.add_parser("run", help="explore your own agent: everyway run SCENARIO -- COMMAND")
    run.add_argument("scenario", help="a built-in name or a .py file")
    options(run)
    up = sub.add_parser("up", help="keep one world open, to try things by hand")
    up.add_argument("scenario", nargs="?", default="late-delivery")
    up.add_argument("--port", type=int, default=4747)
    sub.add_parser("scenarios", help="list the built-in scenarios")

    args = parser.parse_args(argv)
    try:
        if args.do == "scenarios":
            for s in builtin().values():
                print(f"{s.name}\n  {s.title}. {s.task}\n")
            return 0
        if args.do == "up":
            return _up(args)
        if args.do == "demo":
            args.scenario = "late-delivery"
            command = [sys.executable, "-m", f"everyway.agents.{args.agent}"]
        elif not command:
            parser.error("say how to start your agent after --, such as: -- python my_agent.py")
        return _explore(args, command)
    except (LookupError, FileNotFoundError) as error:
        print(f"everyway: {error}", file=sys.stderr)
        return 2
