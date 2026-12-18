"""``drivemirror results``: collect evaluation runs into the results schema and compose the result tables.

    drivemirror results tables --results $RESULTS [--task v2c|it2c|all]
                               [--table main|categories|questions|banks|all] [--format md|csv|latex]
                               [--check --expected FILE]
    drivemirror results collect --runs $RUN_ROOT [--submissions $SUB_ROOT] --out $RESULTS [--merge]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from drivemirror.common.cases import TASKS, resolve_results_dir
from drivemirror.results import collect as collect_mod
from drivemirror.results import tables as T

TABLE_TITLES = {
    "v2c": "Main table (a) - V2C (video to code)",
    "it2c": "Main table (b) - IT2C (image and text to code)",
}


def cmd_tables(args: argparse.Namespace) -> int:
    try:
        results = resolve_results_dir(args.results)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    tasks = TASKS if args.task == "all" else (args.task,)
    which = T.TABLES if args.table == "all" else (args.table,)
    blocks: list[str] = []
    for name in which:
        if name == "main":
            for task in tasks:
                blocks.append(T.render(T.main_rows(results, task), T.MAIN_COLUMNS[task], args.format,
                                       title=TABLE_TITLES[task]))
        elif name == "categories":
            for task in tasks:
                title = f"Pass rates by category and source - {task.upper()}"
                blocks.append(T.render(T.category_rows(results, task), T.CATEGORY_COLUMNS, args.format,
                                       with_harness=False, title=title))
        elif name == "questions":
            text = T.render_questions(T.question_rows(results, tasks), tasks, args.format)
            blocks.append(("**Plausibility questions (all agents)**\n\n" if args.format == "md" else "") + text)
        elif name == "banks":
            text = T.render_banks(T.bank_counts(), args.format)
            blocks.append(("**Fidelity bank counts**\n\n" if args.format == "md" else "") + text)
    print("\n\n".join(blocks))
    if not args.check:
        return 0
    expected_path = args.expected or (results / "expected_tables.json")
    if not expected_path.is_file():
        print(f"error: {expected_path} not found; pass --expected FILE (expected values, see "
              "scripts/extract_expected_tables.py)", file=sys.stderr)
        return 2
    report, ok = T.check_report(T.check(results, T.load_expected_tables(expected_path), tasks), args.verbose)
    print()
    print(report)
    return 0 if ok else 1


def cmd_collect(args: argparse.Namespace) -> int:
    tasks = TASKS if args.task == "all" else (args.task,)
    areas = tuple(args.area) if args.area else collect_mod.AREAS
    try:
        written = collect_mod.collect(args.runs, args.out, tasks=tasks, agents=args.agent,
                                      submissions=args.submissions, areas=areas, merge=args.merge)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not written:
        return 1
    print(f"wrote {len(written)} files to {args.out}; next: drivemirror results tables --results {args.out}")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "tables", help="compose the main table and the detail tables from a results directory",
        description="Compose the main table (and detail tables) from <results>/<task>/*.csv with the reported "
                    "aggregation and rounding; --check compares them with a JSON file of expected values "
                    "(--expected).")
    p.add_argument("--results", type=Path, help="results directory written by `drivemirror results collect` ($RESULTS)")
    p.add_argument("--task", choices=(*TASKS, "all"), default="all")
    p.add_argument("--table", choices=(*T.TABLES, "all"), default="main",
                   help="main (main table), categories, questions, banks, or all")
    p.add_argument("--format", choices=("md", "csv", "latex"), default="md")
    p.add_argument("--check", action="store_true",
                   help="compare with the expected values of --expected; exit 1 on any unexplained mismatch")
    p.add_argument("--expected", type=Path, metavar="FILE",
                   help="JSON file of expected values, as written by scripts/extract_expected_tables.py "
                        "(default: <results>/expected_tables.json)")
    p.add_argument("--verbose", action="store_true", help="with --check: list every compared value")
    p.set_defaults(func=cmd_tables)

    p = subparsers.add_parser(
        "collect", help="convert a run root into the results schema",
        description="Write <out>/<task>/{fidelity_checkpoints.csv.gz,plausibility.csv,geometry.csv,ego.csv,"
                    "appearance.csv} and <out>/agents.csv from RUN.")
    p.add_argument("--runs", type=Path, required=True,
                   help="run root ($RUN_ROOT) with RUN/<agent>/<task>/<case>/<area>/...")
    p.add_argument("--submissions", type=Path,
                   help="submissions root ($SUB_ROOT); its run.json files give harness and model of new agents "
                        "in agents.csv")
    p.add_argument("--out", type=Path, required=True, help="results directory to write ($RESULTS)")
    p.add_argument("--task", choices=(*TASKS, "all"), default="all")
    p.add_argument("--agent", action="append", help="restrict to agent(s) (repeatable)")
    p.add_argument("--area", action="append", choices=collect_mod.AREAS, help="restrict to area(s) (repeatable)")
    p.add_argument("--merge", action="store_true",
                   help="keep existing files in --out and replace only the rows of the collected agents "
                        "(adds agents to an existing results directory)")
    p.set_defaults(func=cmd_collect)
