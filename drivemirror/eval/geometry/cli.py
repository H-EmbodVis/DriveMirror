"""``drivemirror eval geometry``: run | aggregate.

``run`` evaluates submissions (virtual-LiDAR Chamfer distance + projected depth) and writes
``RUN/<agent>/<task>/<case>/geometry/metrics.json``; ``aggregate`` prints the leaderboard columns (CD,
AbsRel, delta1) from a results directory (``drivemirror results collect``) or straight from a run root.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from drivemirror.common.io import portable_text, write_json
from drivemirror.common.layout import data_case_dir, run_case_dir, sub_case_dir

TASKS = ("v2c", "it2c")


def select_cases(task: str, ids: list[str] | None, sub_root: Path, agent: str) -> list[str]:
    """Explicit ``--case`` ids, else every benchmark case that has a submission."""
    if ids:
        return list(dict.fromkeys(ids))
    try:
        from drivemirror.common.cases import load_cases

        cases = [c.case_id for c in load_cases(task)]
    except FileNotFoundError:
        task_dir = Path(sub_root) / agent / task
        cases = sorted(p.name for p in task_dir.iterdir() if p.is_dir()) if task_dir.is_dir() else []
    return [c for c in cases if sub_case_dir(sub_root, agent, task, c).is_dir()]


def run_cases(
    args: argparse.Namespace,
    area: str,
    evaluate: Callable[[Path, Path, Path], dict],
    describe: Callable[[dict], str],
) -> int:
    """Shared case loop of ``geometry run`` / ``ego run`` (one failure never stops the batch)."""
    failures = 0
    for agent in args.agent:
        cases = select_cases(args.task, args.case, args.submissions, agent)
        if not cases:
            print(f"{agent}/{args.task}: no submissions found", file=sys.stderr)
            failures += 1
            continue

        def one(case_id: str) -> tuple[str, str, bool]:
            out = run_case_dir(args.out, agent, args.task, case_id) / area
            if (out / "metrics.json").is_file() and not args.overwrite:
                return case_id, "exists (use --overwrite to recompute)", True
            sub = sub_case_dir(args.submissions, agent, args.task, case_id)
            started = time.monotonic()
            try:
                result = evaluate(data_case_dir(args.data, args.task, case_id), sub, out)
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                out.mkdir(parents=True, exist_ok=True)
                error = portable_text(str(exc), RUN_ROOT=args.out, DATA_ROOT=args.data, SUB_ROOT=args.submissions)
                write_json(out / "error.json", {"status": "failed", "case_id": case_id, "error": error})
                return case_id, f"failed: {exc}", False
            (out / "error.json").unlink(missing_ok=True)
            return case_id, f"{describe(result)} ({time.monotonic() - started:.1f} s)", True

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            for index, (case_id, message, ok) in enumerate(pool.map(one, cases), 1):
                failures += not ok
                print(f"[{agent} {index}/{len(cases)}] {args.task}/{case_id}: {message}", flush=True)
    return 0 if not failures else 1


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", type=Path, required=True, help="prepared data root ($DATA_ROOT, with eval/ references)")
    parser.add_argument("--submissions", type=Path, required=True, help="submissions root ($SUB_ROOT)")
    parser.add_argument("--agent", action="append", required=True, help="agent slug (repeatable)")
    parser.add_argument("--task", choices=TASKS, required=True)
    parser.add_argument("--case", action="append", help="case id (repeatable; default: all submitted cases)")
    parser.add_argument("--out", type=Path, required=True, help="run root ($RUN_ROOT)")
    parser.add_argument("--blender", help="Blender executable (default: $BLENDER or blender on PATH)")
    parser.add_argument("--threads", type=int, help="Blender threads per probe (default 2 or $DRIVEMIRROR_BLENDER_THREADS)")
    parser.add_argument("--workers", type=int, default=1, help="cases evaluated in parallel")
    parser.add_argument("--timeout", type=float, default=3600.0, help="seconds per Blender probe")
    parser.add_argument("--overwrite", action="store_true", help="recompute cases that already have metrics.json")


def cmd_run(args: argparse.Namespace) -> int:
    from .run import evaluate_case

    if args.exclude_object and not args.case:
        print("warning: --exclude-object applies to every selected case", file=sys.stderr)

    def evaluate(data_case: Path, sub: Path, out: Path) -> dict:
        return evaluate_case(
            data_case,
            sub,
            out,
            blender=args.blender,
            threads=args.threads,
            exclude_objects=args.exclude_object,
            save_clouds=args.save_clouds,
            keep_work=args.keep_work,
            timeout=args.timeout,
        )

    def describe(r: dict) -> str:
        fmt = lambda v, s=1.0, d=4: "n/a" if v is None else f"{v * s:.{d}f}"  # noqa: E731
        return f"CD {fmt(r['cd_m'])} m | AbsRel {fmt(r['absrel'], 100, 2)} % | delta1 {fmt(r['delta1'], 100, 2)} %"

    return run_cases(args, "geometry", evaluate, describe)


def print_table(summary: dict[str, dict], columns: list[tuple[str, str, int]], fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(summary, indent=2))
        return
    print("| agent | " + " | ".join(title for _, title, _ in columns) + " |")
    print("|---|" + "---:|" * len(columns))
    for agent, row in summary.items():
        cells = []
        for key, _, digits in columns:
            value = row.get(key)
            cells.append("n/a" if value is None else (str(value) if isinstance(value, int) else f"{value:.{digits}f}"))
        print(f"| {agent} | " + " | ".join(cells) + " |")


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
    columns = [("cd_m", "CD (m)", 2), ("absrel", "AbsRel (%)", 1), ("delta1", "delta1 (%)", 1), ("n_cd", "n CD", 0), ("n_depth", "n depth", 0)]
    print_table(summary, columns, args.format)
    return 0


def add_aggregate_arguments(parser: argparse.ArgumentParser, default_task: str | None = None) -> None:
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--results", type=Path,
                        help="results directory written by `drivemirror results collect` ($RESULTS)")
    source.add_argument("--runs", type=Path, help="run root to collect metrics.json files from instead")
    parser.add_argument("--task", choices=TASKS, required=default_task is None, default=default_task)
    parser.add_argument("--agent", action="append", help="restrict to these agents (repeatable)")
    parser.add_argument("--case", action="append", help="restrict to these cases (repeatable)")
    parser.add_argument("--write-csv", type=Path, help="with --runs: also write the collected rows as a results CSV")
    parser.add_argument("--format", choices=("md", "json"), default="md")


def register(subparsers: argparse._SubParsersAction) -> None:
    run = subparsers.add_parser("run", help="evaluate submissions: virtual LiDAR Chamfer distance and projected depth")
    add_run_arguments(run)
    run.add_argument(
        "--exclude-object",
        action="append",
        default=[],
        metavar="NAME",
        help="Blender object name to ignore during the virtual scan (repeatable)",
    )
    run.add_argument("--save-clouds", action="store_true", help="also save the scoped point clouds (point_clouds.npz)")
    run.add_argument("--keep-work", action="store_true", help="keep the ray file sent to Blender")
    run.set_defaults(func=cmd_run)

    agg = subparsers.add_parser("aggregate", help="CD / AbsRel / delta1 per agent")
    add_aggregate_arguments(agg)
    agg.set_defaults(func=cmd_aggregate)
