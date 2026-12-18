"""``drivemirror eval ego``: run | aggregate (ego ADE / FDE, reported for V2C).

``run`` samples the agent's camera trajectory in ``scene.blend`` and writes
``RUN/<agent>/<task>/<case>/ego/metrics.json``; ``aggregate`` prints the leaderboard columns.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from drivemirror.eval.geometry.cli import add_aggregate_arguments, add_run_arguments, print_table, run_cases


def cmd_run(args: argparse.Namespace) -> int:
    from .run import evaluate_case

    if args.task != "v2c":
        print("note: the benchmark reports ego ADE / FDE for V2C only", file=sys.stderr)

    def evaluate(data_case: Path, sub: Path, out: Path) -> dict:
        return evaluate_case(data_case, sub, out, blender=args.blender, threads=args.threads, timeout=args.timeout)

    return run_cases(args, "ego", evaluate, lambda r: f"ADE {r['ade_m']:.3f} m | FDE {r['fde_m']:.3f} m ({r['sample_count']} frames)")


def cmd_aggregate(args: argparse.Namespace) -> int:
    from . import aggregate

    cases = args.case
    if args.runs:
        rows = aggregate.collect(args.runs, args.task, args.agent)
        if args.write_csv:
            count = aggregate.write_rows(args.write_csv, rows)
            print(f"wrote {count} rows to {args.write_csv}", file=sys.stderr)
        summary = aggregate.summarize_rows(rows, cases)
    else:
        from drivemirror.common.cases import resolve_results_dir

        try:
            results = resolve_results_dir(args.results)
        except FileNotFoundError as exc:
            print(f"error: {exc} or --runs <run root>", file=sys.stderr)
            return 2
        summary = aggregate.summarize(results, args.task, cases)
        if args.agent:
            summary = {a: v for a, v in summary.items() if a in set(args.agent)}
    print_table(summary, [("ade_m", "ADE (m)", 2), ("fde_m", "FDE (m)", 2), ("n_ego", "n", 0)], args.format)
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    run = subparsers.add_parser("run", help="evaluate submissions: rear-axle ADE / FDE of the rendered camera path")
    add_run_arguments(run)
    run.set_defaults(func=cmd_run)
    agg = subparsers.add_parser("aggregate", help="ADE / FDE per agent")
    add_aggregate_arguments(agg, default_task="v2c")
    agg.set_defaults(func=cmd_aggregate)
