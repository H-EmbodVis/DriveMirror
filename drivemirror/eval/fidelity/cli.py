"""``drivemirror eval fidelity`` commands: export-harbor, collect, validate, aggregate, export-results."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from drivemirror.common.agents import SLUGS, display_name
from drivemirror.common.cases import case_ids


def _pairs(args: argparse.Namespace):
    from drivemirror.eval.fidelity.package import Pair

    cases = args.case or case_ids(args.task)
    for agent in args.agent:
        for case_id in cases:
            submission = Path(args.submissions) / agent / args.task / case_id
            yield Pair(task=args.task, case_id=case_id, agent=agent, data_root=Path(args.data), submission=submission,
                       candidate_id=args.candidate_id, task_instructions=args.task_instructions)


def cmd_export_harbor(args: argparse.Namespace) -> int:
    from drivemirror.eval.fidelity.harbor_export import export_many

    if args.stage == "basic_code" and args.runs is None:
        print("error: --stage basic_code needs --runs RUN (collected visual deliveries)", file=sys.stderr)
        return 2
    manifest = export_many(_pairs(args), args.stage, Path(args.out), runs_root=args.runs, overwrite=args.overwrite)
    exported = sum(1 for r in manifest["tasks"] if r["stage"] == args.stage)
    print(json.dumps({"out": str(args.out), "exported": exported, "skipped": len(manifest["skipped"])}))
    if args.stage == "visual" and manifest["skipped"]:
        return 1
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    from drivemirror.eval.fidelity.collect import collect

    report = collect(Path(args.jobs), Path(args.out), tasks_root=args.tasks)
    print(json.dumps({k: (v if not isinstance(v, list) else len(v)) for k, v in report.items()}))
    for row in report["invalid"]:
        print(f"invalid: {row['trial']} ({row['task_dir']}): {row.get('errors') or row.get('error')}", file=sys.stderr)
    for trial in report["unmatched"]:
        print(f"unmatched: {trial}: task directory not found (run from the directory harbor was run from, "
              "or pass --tasks)", file=sys.stderr)
    return 0 if report["collected"] else 1


def cmd_validate(args: argparse.Namespace) -> int:
    from drivemirror.eval.fidelity.collect import validate

    report = validate(args.task, Path(args.input_dir), Path(args.output_dir))
    report.pop("summary", None)
    report.pop("validated_rows", None)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("valid") else 1


def _fmt(value: float | None) -> str:
    return "" if value is None else f"{value:.1f}"


COLUMN_SETS = {
    "overall": ["fidelity_rubric", "fidelity_cp", "fidelity_cp_unscored"],
    "category": ["fidelity_rubric_basic", "fidelity_rubric_static", "fidelity_rubric_dynamic",
                 "fidelity_cp_basic", "fidelity_cp_static", "fidelity_cp_dynamic"],
    "source": ["fidelity_rubric_physicalai", "fidelity_rubric_navsim", "fidelity_rubric_nuscenes",
               "fidelity_cp_physicalai", "fidelity_cp_navsim", "fidelity_cp_nuscenes"],
}


def cmd_aggregate(args: argparse.Namespace) -> int:
    from drivemirror.eval.fidelity.aggregate import summarize

    tasks = ("v2c", "it2c") if args.task == "all" else (args.task,)
    columns = [c for key in (COLUMN_SETS if args.by == "all" else [args.by]) for c in COLUMN_SETS[key]]
    output: dict[str, dict] = {}
    for task in tasks:
        summary = summarize(Path(args.results), task, args.case, policy=args.policy)
        output[task] = summary
        if args.format == "json":
            continue
        header = ["agent", *columns]
        rows = [[display_name(agent), *[_fmt(m.get(c)) for c in columns]] for agent, m in summary.items()]
        if args.format == "csv":
            print(",".join(["task", *header]))
            for row in rows:
                print(",".join([task, *row]))
        else:
            n = next(iter(summary.values()), {})
            print(f"\n{task.upper()}  policy={args.policy}  cases={int(n.get('fidelity_n_cases', 0))}  "
                  f"rubrics={int(n.get('fidelity_n_rubrics', 0))}  checkpoints={int(n.get('fidelity_n_checkpoints', 0))}\n")
            short = [c.replace("fidelity_", "") for c in columns]
            print("| " + " | ".join(["agent", *short]) + " |")
            print("|" + "---|" * (len(short) + 1))
            for row in rows:
                print("| " + " | ".join(row) + " |")
    if args.format == "json":
        print(json.dumps(output, indent=2))
    return 0


def cmd_export_results(args: argparse.Namespace) -> int:
    from drivemirror.eval.fidelity.aggregate import write_rows
    from drivemirror.eval.fidelity.collect import checkpoint_rows

    tasks = ("v2c", "it2c") if args.task == "all" else (args.task,)
    for task in tasks:
        target = Path(args.out) / task / "fidelity_checkpoints.csv.gz"
        count = write_rows(target, checkpoint_rows(Path(args.runs), task, args.agent))
        print(f"{target}: {count} rows")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("export-harbor", help="export one Harbor judge task per (agent, case, stage)",
                              description="Freeze judge inputs and write Harbor tasks (see docs/eval_fidelity.md).")
    p.add_argument("--data", required=True, type=Path, help="prepared data root (DATA)")
    p.add_argument("--submissions", required=True, type=Path, help="submissions root (SUB/<agent>/<task>/<case>)")
    p.add_argument("--agent", required=True, action="append", help="agent slug (repeatable), e.g. gpt-6-astra")
    p.add_argument("--task", required=True, choices=("v2c", "it2c"))
    p.add_argument("--case", action="append", help="case id (repeatable; default: all 100 scenes of the task)")
    p.add_argument("--stage", choices=("visual", "basic_code"), default="visual")
    p.add_argument("--runs", type=Path, help="run root with collected visual deliveries (required for basic_code)")
    p.add_argument("--task-instructions", type=Path,
                   help="IT2C: generation instruction file, or a directory of <case_id>.md (default: instruction.md in the submission)")
    p.add_argument("--candidate-id", default="candidate01", help="anonymous candidate label shown to the judge")
    p.add_argument("--out", required=True, type=Path, help="output directory of Harbor tasks")
    p.add_argument("--overwrite", action="store_true", help="replace existing task directories")
    p.set_defaults(func=cmd_export_harbor)

    p = subparsers.add_parser("collect", help="validate Harbor judge deliveries and write RUN/.../fidelity/score.json")
    p.add_argument("--jobs", required=True, type=Path, help="Harbor jobs directory (harbor run -o)")
    p.add_argument("--out", required=True, type=Path, help="run root (RUN)")
    p.add_argument("--tasks", type=Path, help="exported task directory, if it moved since the run")
    p.set_defaults(func=cmd_collect)

    p = subparsers.add_parser("validate", help="validate one judge delivery against its frozen inputs")
    p.add_argument("--task", required=True, choices=("v2c", "it2c"))
    p.add_argument("--input-dir", required=True, type=Path, help="frozen judge inputs (environment/workspace/input)")
    p.add_argument("--output-dir", required=True, type=Path, help="judge output (/workspace/output artifact)")
    p.set_defaults(func=cmd_validate)

    p = subparsers.add_parser("aggregate", help="Rubric / CP pass rates from <results>/<task>/fidelity_checkpoints.csv.gz")
    p.add_argument("--results", required=True, type=Path, help="results directory written by `drivemirror results collect` ($RESULTS)")
    p.add_argument("--task", choices=("v2c", "it2c", "all"), default="all")
    p.add_argument("--case", action="append", help="restrict to case id(s) (repeatable)")
    p.add_argument("--policy", choices=("default", "skip_unscored"), default="default",
                   help="default: pass/total, unscored counts as fail (as in the reported results); "
                        "skip_unscored: pass/(pass+fail), diagnostics only")
    p.add_argument("--by", choices=("overall", "category", "source", "all"), default="overall")
    p.add_argument("--format", choices=("md", "csv", "json"), default="md")
    p.set_defaults(func=cmd_aggregate)

    p = subparsers.add_parser("export-results", help="write <out>/<task>/fidelity_checkpoints.csv.gz from a run root")
    p.add_argument("--runs", required=True, type=Path, help="run root (RUN) with fidelity/score.json files")
    p.add_argument("--task", choices=("v2c", "it2c", "all"), default="all")
    p.add_argument("--agent", action="append", help=f"agent(s) to include (default: all in RUN); e.g. {SLUGS[0]}")
    p.add_argument("--out", required=True, type=Path, help="results directory")
    p.set_defaults(func=cmd_export_results)
