"""``drivemirror eval appearance``: render-sides | run | aggregate | download-weights."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from drivemirror.common.layout import data_case_dir, sub_case_dir

TASKS = ("v2c", "it2c")


def _cases(task: str, ids: list[str] | None) -> list[str]:
    if ids:
        return list(dict.fromkeys(ids))
    from drivemirror.common.cases import load_cases

    return [case.case_id for case in load_cases(task)]


def cmd_download_weights(args: argparse.Namespace) -> int:
    from .weights import DownloadError, download

    try:
        report = download(args.dir, force=args.force)
    except DownloadError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for name, row in report.items():
        print(f"{name:9s} {row['status']:10s} {row['path']}  sha256 {row['sha256']}  ({row['bytes']} bytes)")
    return 0


def cmd_render_sides(args: argparse.Namespace) -> int:
    from .run import side_render_dir
    from .sides import SideConfig, make_plan, render_sides

    config = SideConfig(width=args.width, fps=args.fps, device=args.device, samples=args.samples,
                        compositor_device=args.compositor_device)
    failed = 0
    cases = _cases(args.task, args.case)
    for index, case_id in enumerate(cases, 1):
        out = side_render_dir(args.out, args.agent, args.task, case_id)
        try:
            plan = make_plan(data_case_dir(args.data, args.task, case_id),
                             sub_case_dir(args.submissions, args.agent, args.task, case_id), config)
            summary = render_sides(plan, sub_case_dir(args.submissions, args.agent, args.task, case_id), out,
                                   blender=args.blender, threads=args.threads, overwrite=args.overwrite,
                                   timeout=args.timeout)
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            failed += 1
            print(f"[{index}/{len(cases)}] {case_id}: error: {exc}", file=sys.stderr, flush=True)
            continue
        views = ", ".join(f"{v}={r['rgb']}({r['cache']})" for v, r in summary["views"].items())
        failed += summary["status"] != "ok"
        print(f"[{index}/{len(cases)}] {case_id}: {summary['status']} {views}", flush=True)
    print(f"rendered side views for {len(cases) - failed}/{len(cases)} cases")
    return 0 if not failed else 2


def cmd_run(args: argparse.Namespace) -> int:
    from . import fd
    from .run import default_weights, evaluate

    inception, i3d = default_weights(args.weights)
    config = fd.FDConfig(threads=args.threads)
    try:
        result = evaluate(data_root=args.data, sub_root=args.submissions, runs_root=args.runs, out_root=args.out,
                          agent=args.agent, task=args.task, cases=_cases(args.task, args.case), inception=inception,
                          i3d=i3d, device=args.device, config=config, feature_cache=args.feature_cache,
                          refresh=args.refresh_features)
    except (fd.MetricUnavailable, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if result["fid"] is None:
        print(f"{args.agent} {args.task}: {result['status']}: {result['reason']}")
        return 2
    print(f"{args.agent} {args.task}: FID {result['fid']:.2f} | FVD {result['fvd']:.2f} "
          f"({result['n_cases']}/{result['n_requested_cases']} cases, {result['n_clips']} clips, "
          f"{result['n_frames']} frames, {result['status']})")
    return 0 if result["status"] == "ok" else 2


def cmd_aggregate(args: argparse.Namespace) -> int:
    from .aggregate import collect, summarize, write_csv

    if args.runs is not None:
        rows = collect(args.runs, args.task, args.agent)
        if args.out:
            write_csv(rows, args.out)
            print(f"wrote {len(rows)} rows to {args.out}")
        values = {row["agent"]: {"fid": float(row["fid"]), "fvd": float(row["fvd"])} for row in rows}
    else:
        values = summarize(args.results, args.task)
    print(f"{'agent':24s} {'FID':>8s} {'FVD':>9s}")
    for agent, row in sorted(values.items(), key=lambda kv: kv[1]["fid"]):
        print(f"{agent:24s} {row['fid']:8.1f} {row['fvd']:9.1f}")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("download-weights", help="download the pinned InceptionV3 / I3D weights (sha256-checked)")
    p.add_argument("--dir", default=None, help="target directory (default: $DRIVEMIRROR_WEIGHTS or ./weights)")
    p.add_argument("--force", action="store_true", help="download again even if a verified copy exists")
    p.set_defaults(func=cmd_download_weights)

    p = subparsers.add_parser("render-sides", help="render native front-left/front-right views of submitted scenes")
    p.add_argument("--data", type=Path, required=True, help="prepared data root (needs eval/sides/)")
    p.add_argument("--submissions", type=Path, required=True, help="submissions root SUB/<agent>/<task>/<case>/")
    p.add_argument("--agent", required=True)
    p.add_argument("--task", choices=TASKS, required=True)
    p.add_argument("--case", action="append", help="case id (repeatable; default: all cases of the task)")
    p.add_argument("--out", type=Path, required=True, help="run root; writes RUN/<agent>/<task>/<case>/appearance/")
    p.add_argument("--device", choices=("CPU", "GPU"), default="GPU", help="Cycles device (default GPU: OptiX, else CUDA)")
    p.add_argument("--samples", type=int, default=16, help="Cycles samples (default 16; keep it for comparable numbers)")
    p.add_argument("--width", type=int, default=None, help="override width (default: delivered render width)")
    p.add_argument("--fps", type=float, default=None, help="override fps (default: delivered render fps)")
    p.add_argument("--compositor-device", choices=("CPU",), default=None,
                   help="run the scene's compositor on the CPU (use if Blender aborts with a headless EGL error)")
    p.add_argument("--blender", default=None, help="Blender 5.2 executable (default: $BLENDER or blender on PATH)")
    p.add_argument("--threads", type=int, default=8, help="Blender threads (-t)")
    p.add_argument("--timeout", type=float, default=6 * 3600, help="seconds per Blender call")
    p.add_argument("--overwrite", action="store_true", help="re-render even if a matching render exists")
    p.set_defaults(func=cmd_render_sides)

    p = subparsers.add_parser("run", help="pooled FID / FVD of one agent on one task")
    p.add_argument("--data", type=Path, required=True, help="prepared data root")
    p.add_argument("--runs", type=Path, required=True, help="run root holding the side renders")
    p.add_argument("--submissions", type=Path, required=True, help="submissions root")
    p.add_argument("--agent", required=True)
    p.add_argument("--task", choices=TASKS, required=True)
    p.add_argument("--case", action="append", help="case id (repeatable; default: all cases of the task)")
    p.add_argument("--out", type=Path, required=True, help="writes OUT/<agent>/<task>/appearance/metrics.json")
    p.add_argument("--weights", default=None, help="weights directory (default: $DRIVEMIRROR_WEIGHTS or ./weights)")
    p.add_argument("--device", default="cpu", help="torch device, e.g. cpu or cuda")
    p.add_argument("--threads", type=int, default=4, help="torch CPU threads")
    p.add_argument("--feature-cache", type=Path, default=None, help="feature cache directory (default: in OUT)")
    p.add_argument("--refresh-features", action="store_true")
    p.set_defaults(func=cmd_run)

    p = subparsers.add_parser("aggregate", help="collect metrics.json files into appearance.csv / print a summary")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--runs", type=Path, help="run root with <agent>/<task>/appearance/metrics.json")
    source.add_argument("--results", type=Path, help="results directory with <task>/appearance.csv")
    p.add_argument("--task", choices=TASKS, required=True)
    p.add_argument("--agent", action="append", help="restrict to these agents (with --runs)")
    p.add_argument("--out", type=Path, help="write appearance.csv (with --runs)")
    p.set_defaults(func=cmd_aggregate)
