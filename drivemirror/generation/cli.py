"""``drivemirror gen``: prompts, workspace staging, the format checker, Harbor export and collection."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from drivemirror.generation.checker import DELIVERABLES, check_submission
from drivemirror.generation.prompt import RENDER, TASKS, prompt_for_case

TASK_CHOICES = list(TASKS)


def _blender(args: argparse.Namespace) -> str | None:
    if getattr(args, "no_blend", False):
        return None
    return args.blender or os.environ.get("BLENDER") or shutil.which("blender")


def cmd_prompt(args: argparse.Namespace) -> int:
    text = prompt_for_case(args.data, args.task, args.case, mcp=not args.no_mcp)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out} ({len(text.encode('utf-8'))} bytes)", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def cmd_stage(args: argparse.Namespace) -> int:
    from drivemirror.generation.stage import stage_workspace

    workspace = stage_workspace(args.data, args.task, args.case, args.out, mcp=not args.no_mcp,
                                overwrite=args.overwrite)
    print(f"staged {args.task} {args.case} in {workspace}")
    return 0


def _is_delivery(path: Path) -> bool:
    return any((path / name).exists() for name in DELIVERABLES)


def find_deliveries(root: Path, task: str, cases: list[str] | None) -> list[tuple[str, Path]]:
    """(case_id, dir) pairs: ``root`` is one delivery, an agent dir (``<agent>/<task>/<case>``) or a task dir."""
    root = Path(root)
    if _is_delivery(root):
        return [(cases[0] if cases else root.name, root)]
    base = root / task if (root / task).is_dir() else root
    found = [(p.name, p) for p in sorted(base.iterdir()) if p.is_dir() and not p.name.startswith(".")]
    if cases:
        wanted = set(cases)
        found = [pair for pair in found if pair[0] in wanted]
        missing = wanted - {c for c, _ in found}
        found += [(c, base / c) for c in sorted(missing)]
    return found


def _summary(report: dict) -> str:
    if report["gate_errors"]:
        return "UNSCORABLE"
    if report["format_errors"]:
        return "FORMAT-ERRORS"
    return "OK" if report["complete"] else "INCOMPLETE"


def cmd_check(args: argparse.Namespace) -> int:
    deliveries = find_deliveries(args.subdir, args.task, args.case)
    if not deliveries:
        print(f"error: no deliveries under {args.subdir}", file=sys.stderr)
        return 2
    blender = _blender(args)
    if blender is None and not args.no_blend:
        print("warning: Blender not found (pass --blender or --no-blend); scene.blend is not probed", file=sys.stderr)

    def run(item: tuple[str, Path]) -> tuple[str, dict]:
        case_id, path = item
        if not path.is_dir():
            return case_id, {"gate_errors": ["delivery directory missing"], "format_errors": [], "warnings": [],
                             "missing": list(DELIVERABLES), "complete": False, "ok": False}
        return case_id, check_submission(path, dict(RENDER), blender)

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(run, deliveries))
    counts: dict[str, int] = {}
    for case_id, report in results:
        label = _summary(report)
        counts[label] = counts.get(label, 0) + 1
        print(f"{case_id}: {label}")
        if not args.quiet:
            for key in ("gate_errors", "format_errors", "warnings"):
                for message in report[key]:
                    print(f"  {key[:-1].replace('_', ' ')}: {message}")
            if report["missing"]:
                print(f"  missing: {', '.join(report['missing'])}")
    complete = sum(1 for _, r in results if r["complete"])
    print(f"checked {len(results)}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
          + f"; complete (six deliverables) {complete}/{len(results)}")
    if args.json:
        Path(args.json).write_text(json.dumps({c: r for c, r in results}, indent=2) + "\n", encoding="utf-8")
    return 0 if all(r["ok"] and r["complete"] for _, r in results) else 1


def cmd_export(args: argparse.Namespace) -> int:
    from drivemirror.generation.harbor_export import export_harbor

    report = export_harbor(
        args.data, args.out, namespace=args.namespace, task=args.task, case_ids=args.case, cpus=args.cpus,
        memory_mb=args.memory_mb, storage_mb=args.storage_mb, gpus=args.gpus, agent_timeout=args.agent_timeout,
        verifier_timeout=args.verifier_timeout, mcp=not args.no_mcp, allowed_hosts=args.allowed_host)
    print(json.dumps({k: report[k] for k in ("dataset_name", "task_count", "dataset_digest", "harbor_version")},
                     indent=2))
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    from drivemirror.generation.collect import collect

    Path(args.out).mkdir(parents=True, exist_ok=True)
    report = collect(args.jobs, args.agent, args.out, blender=_blender(args), overwrite=args.overwrite,
                     select=args.select)
    for row in report["collected"]:
        extra = f" ({row['error']})" if row.get("error") else ""
        print(f"{row['task']} {row['case_id']}: {row['status']} [{row['trials']} trial(s), {row.get('source', '-')}]"
              + extra)
    for row in report["skipped"]:
        print(f"skipped {row['trial']}: {row['reason']}")
    print(f"collected {sum(1 for r in report['collected'] if r['status'] != 'missing')} of "
          f"{len(report['collected'])} (task, case) pairs into {Path(args.out) / args.agent}")
    return 0 if all(r["status"] == "complete" for r in report["collected"]) else 1


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("prompt", help="print the exact generation prompt of a prepared case")
    p.add_argument("--task", required=True, choices=TASK_CHOICES)
    p.add_argument("--case", required=True, help="case id, e.g. v2c_003")
    p.add_argument("--data", required=True, type=Path, help="prepared data root (drivemirror data prepare)")
    p.add_argument("--out", type=Path, help="write to a file instead of stdout")
    p.add_argument("--no-mcp", action="store_true", help="omit the Blender MCP note (all reported runs had it)")
    p.set_defaults(func=cmd_prompt)

    p = subparsers.add_parser("stage", help="create the agent workspace of one case (prompt, task.json, checker, inputs)")
    p.add_argument("--task", required=True, choices=TASK_CHOICES)
    p.add_argument("--case", required=True)
    p.add_argument("--data", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path, help="workspace directory to create")
    p.add_argument("--no-mcp", action="store_true", help="omit the Blender MCP note from prompt.md")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_stage)

    p = subparsers.add_parser("check", help="format-check deliveries: gate errors, format errors, completeness")
    p.add_argument("subdir", type=Path, help="one delivery directory, SUB/<agent>, or SUB/<agent>/<task>")
    p.add_argument("--task", required=True, choices=TASK_CHOICES)
    p.add_argument("--case", action="append", help="restrict to case id(s) (repeatable)")
    p.add_argument("--blender", help="Blender 5.2 executable (default: $BLENDER or blender on PATH)")
    p.add_argument("--no-blend", action="store_true", help="skip the scene.blend probe")
    p.add_argument("--jobs", type=int, default=4, help="parallel checks (default 4)")
    p.add_argument("--json", type=Path, help="write all reports to this JSON file")
    p.add_argument("--quiet", action="store_true", help="one line per delivery")
    p.set_defaults(func=cmd_check)

    p = subparsers.add_parser("export-harbor", help="export generation tasks as Harbor 0.23.0 task packages")
    p.add_argument("--data", required=True, type=Path)
    p.add_argument("--task", default="all", choices=TASK_CHOICES + ["all"])
    p.add_argument("--case", action="append", help="case id(s) to export (repeatable; default all prepared)")
    p.add_argument("--out", required=True, type=Path, help="new export directory")
    p.add_argument("--namespace", required=True, help="Harbor organization used in task names")
    p.add_argument("--cpus", type=int, default=8)
    p.add_argument("--memory-mb", type=int, default=20480)
    p.add_argument("--storage-mb", type=int, default=51200)
    p.add_argument("--gpus", type=int, default=0,
                   help="GPUs per task (default 0: runs on Harbor's local Docker environment, which cannot allocate "
                        "GPUs; the reported runs used 1. Use --gpus 1 only for a GPU-capable Harbor environment; on "
                        "local Docker pass the export's docker-gpu.compose.yaml to harbor run --extra-docker-compose)")
    p.add_argument("--agent-timeout", type=float, default=57600, help="seconds (default 57600 = 16 h)")
    p.add_argument("--verifier-timeout", type=float, default=900)
    p.add_argument("--no-mcp", action="store_true", help="no Blender MCP server and no MCP note in the prompt")
    p.add_argument("--allowed-host", action="append",
                   help="restrict the agent container's network to these hosts (repeatable; e.g. your model API)")
    p.set_defaults(func=cmd_export)

    p = subparsers.add_parser("collect", help="copy Harbor trial outputs into SUB/<agent>/<task>/<case>/ + run.json")
    p.add_argument("--jobs", required=True, type=Path, help="Harbor jobs directory (or one job / trial directory)")
    p.add_argument("--agent", required=True, help="agent name used in the submissions root, e.g. gpt-6.1-sol")
    p.add_argument("--out", required=True, type=Path, help="submissions root")
    p.add_argument("--select", choices=["latest", "best"], default="latest",
                   help="which trial to keep when a case ran several times (best = highest verifier reward)")
    p.add_argument("--blender", help="Blender 5.2 executable for the re-check")
    p.add_argument("--no-blend", action="store_true", help="skip the scene.blend probe in the re-check")
    p.add_argument("--overwrite", action="store_true")
    p.set_defaults(func=cmd_collect)
