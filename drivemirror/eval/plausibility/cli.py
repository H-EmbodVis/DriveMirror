"""``drivemirror eval plausibility``: render BEVs, export/collect Harbor judge tasks, aggregate.

    drivemirror eval plausibility render-bev    --submissions $SUB_ROOT --agent SLUG --task v2c --out $RUN_ROOT
    drivemirror eval plausibility export-harbor --runs $RUN_ROOT --agent SLUG --task v2c --out judge_tasks
    drivemirror eval plausibility collect       --jobs jobs --out $RUN_ROOT [--tasks judge_tasks]
    drivemirror eval plausibility aggregate     --results $RESULTS --task all
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from drivemirror.common.agents import SLUGS
from drivemirror.common.layout import list_agents

from . import aggregate as agg

TASKS = ("v2c", "it2c")


def _cases(root: Path, agent: str, task: str, requested: list[str] | None) -> list[str]:
    if requested:
        return list(requested)
    folder = Path(root) / agent / task
    return sorted(p.name for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []


def cmd_render(args: argparse.Namespace) -> int:
    from .bev.render import prepare

    failures = 0
    for agent in args.agent:
        for case_id in _cases(args.submissions, agent, args.task, args.case):
            out = Path(args.out) / agent / args.task / case_id / "plausibility" / "bev"
            if (out / "packet.json").is_file() and not args.overwrite:
                print(f"skip {agent}/{args.task}/{case_id}: BEV exists (pass --overwrite)", file=sys.stderr)
                continue
            started = time.monotonic()
            try:
                tracks = prepare(Path(args.submissions) / agent / args.task / case_id, case_id, out, device=args.device,
                                 pixels=args.pixels, blender=args.blender, refresh=args.overwrite)
            except Exception as exc:  # report and continue with the next scene
                failures += 1
                print(f"failed {agent}/{args.task}/{case_id}: {exc}", file=sys.stderr)
                continue
            ids = ",".join(a["id"] for a in tracks["actors"])
            print(f"rendered {agent}/{args.task}/{case_id} [{ids}] in {time.monotonic() - started:.0f} s", file=sys.stderr)
    return 1 if failures else 0


def cmd_export(args: argparse.Namespace) -> int:
    from .harbor_export import export_many

    agents = args.agent or list_agents(args.runs)
    pairs = [(agent, args.task, case_id) for agent in agents for case_id in _cases(args.runs, agent, args.task, args.case)]
    manifest = export_many(pairs, args.runs, args.out, overwrite=args.overwrite)
    print(f"{len(manifest['tasks'])} task(s) in {args.out}; {len(manifest['skipped'])} skipped", file=sys.stderr)
    return 1 if manifest["skipped"] and not manifest["tasks"] else 0


def cmd_collect(args: argparse.Namespace) -> int:
    from .collect import collect

    report = collect(args.jobs, args.out, tasks_root=args.tasks)
    print(f"stored {len(report['stored'])} judge result(s); {len(report['problems'])} problem(s)", file=sys.stderr)
    for problem in report["problems"]:
        print(f"  {problem['pair']} ({problem['trial']}): {problem['reason']}", file=sys.stderr)
    return 0 if report["stored"] or not report["problems"] else 1


def cmd_aggregate(args: argparse.Namespace) -> int:
    tasks = TASKS if args.task == "all" else (args.task,)
    output = {}
    for task in tasks:
        if args.runs is not None:
            rows = agg.rows_from_runs(args.runs, task)
            if args.agent:
                rows = [r for r in rows if r["agent"] in set(args.agent)]
            if args.write_results is not None:
                count = agg.write_rows(agg.csv_path(args.write_results, task), rows)
                print(f"wrote {count} rows to {agg.csv_path(args.write_results, task)}", file=sys.stderr)
            summary = agg.summarize_rows(rows, task, args.case)
            questions = None
        else:
            summary = agg.summarize(args.results, task, args.case)
            questions = agg.question_table(args.results, task, args.case) if args.by == "question" else None
        if args.agent:
            summary = {a: v for a, v in summary.items() if a in set(args.agent)}
        output[task] = {"agents": summary, "questions": questions}
    if args.format == "json":
        print(json.dumps(output, indent=2))
        return 0
    for task, value in output.items():
        print(f"\n{task.upper()} BEV plausibility (pooled over questions, percent)\n")
        print(agg.format_table(value["agents"]))
        if value["questions"]:
            print("\n| question | scenes | pass | unassessable |\n|---|---:|---:|---:|")
            for qid, row in value["questions"].items():
                print(f"| {qid} | {int(row['scenes'])} | {row['pass']:.1f} | {row['unassessable']:.1f} |")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("render-bev", help="render the first-frame BEV + judge packet of submissions (Blender)")
    p.add_argument("--submissions", required=True, type=Path, help="submissions root (SUB/<agent>/<task>/<case>)")
    p.add_argument("--agent", required=True, action="append", help=f"agent slug (repeatable), e.g. {SLUGS[0]}")
    p.add_argument("--task", required=True, choices=TASKS)
    p.add_argument("--case", action="append", help="case id (repeatable; default: every case of the agent in SUB)")
    p.add_argument("--out", required=True, type=Path, help="run root (RUN); writes <agent>/<task>/<case>/plausibility/bev/")
    p.add_argument("--device", choices=("CPU", "GPU"), default="CPU", help="Cycles device (default CPU)")
    p.add_argument("--pixels", type=int, default=4000, help="long side of the render in pixels (default 4000)")
    p.add_argument("--blender", help="Blender executable (default: $BLENDER, else blender on PATH)")
    p.add_argument("--overwrite", action="store_true", help="re-export and re-render existing BEVs")
    p.set_defaults(func=cmd_render)

    p = subparsers.add_parser("export-harbor", help="export one Harbor judge task per (agent, case)")
    p.add_argument("--runs", required=True, type=Path, help="run root (RUN) with rendered BEVs")
    p.add_argument("--agent", action="append", help="agent slug (repeatable; default: every agent in RUN)")
    p.add_argument("--task", required=True, choices=TASKS)
    p.add_argument("--case", action="append", help="case id (repeatable; default: every rendered case)")
    p.add_argument("--out", required=True, type=Path, help="output directory of Harbor tasks")
    p.add_argument("--overwrite", action="store_true", help="replace existing task directories")
    p.set_defaults(func=cmd_export)

    p = subparsers.add_parser("collect", help="validate Harbor judge trials and write RUN/.../plausibility/score.json")
    p.add_argument("--jobs", required=True, type=Path, help="Harbor jobs directory (harbor run -o)")
    p.add_argument("--out", required=True, type=Path, help="run root (RUN)")
    p.add_argument("--tasks", type=Path, help="exported task directory, if it moved since the run")
    p.set_defaults(func=cmd_collect)

    p = subparsers.add_parser("aggregate", help="pooled Plaus and per-family collision / topology / motion rates")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--results", type=Path, help="results directory with <task>/plausibility.csv ($RESULTS, see `drivemirror results collect`)")
    source.add_argument("--runs", type=Path, help="run root (RUN) with collected plausibility/score.json files")
    p.add_argument("--task", choices=(*TASKS, "all"), default="all")
    p.add_argument("--agent", action="append", help="restrict to agent(s) (repeatable)")
    p.add_argument("--case", action="append", help="restrict to case id(s) (repeatable); missing verdicts count as fail")
    p.add_argument("--by", choices=("overall", "question"), default="overall",
                   help="also print the per-question table (with --results)")
    p.add_argument("--write-results", type=Path, help="with --runs: write <dir>/<task>/plausibility.csv")
    p.add_argument("--format", choices=("md", "json"), default="md")
    p.set_defaults(func=cmd_aggregate)

