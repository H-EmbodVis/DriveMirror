"""CLI group ``drivemirror data``: ``list`` the benchmark scenes, ``prepare`` task inputs, ``verify`` them."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from drivemirror.common.cases import DATASETS, Case, load_cases
from drivemirror.common.layout import add_raw_root_args, raw_roots_from_args

SOURCE_ID = {"physicalai": "clip_uuid", "navsim": "log_name", "nuscenes": "scene_name"}


def _add_selection(parser: argparse.ArgumentParser, default_task: str = "all") -> None:
    parser.add_argument("--task", choices=("v2c", "it2c", "all"), default=default_task, help="task (default: %(default)s)")
    parser.add_argument("--case", action="append", dest="cases", metavar="ID", help="case id (repeatable)")
    parser.add_argument("--dataset", choices=DATASETS, help="only cases from this source dataset")


def _select(args: argparse.Namespace) -> list[Case]:
    return load_cases(args.task, ids=args.cases, dataset=args.dataset)


def raw_files(case: Case, with_eval: bool = False) -> list[tuple[str, str]]:
    """Public raw files a case needs, as (dataset, file) pairs (relative to each dataset's download root).

    ``with_eval`` adds the files of the evaluation references (``data prepare --with-eval``): LiDAR, ego motion
    and the two front side cameras.
    """
    if case.dataset == "physicalai":
        chunk = f"chunk_{case.get_int('chunk'):04d}"
        files = [case.get("hf_file"),
                 f"calibration/camera_intrinsics/camera_intrinsics.{chunk}.parquet",
                 f"calibration/sensor_extrinsics/sensor_extrinsics.{chunk}.parquet"]
        if case.task == "it2c" or with_eval:
            files.append(f"labels/egomotion/egomotion.{chunk}.zip")
        if with_eval:
            files += [f"lidar/lidar_top_360fov/lidar_top_360fov.{chunk}.zip",
                      f"camera/camera_cross_left_120fov/camera_cross_left_120fov.{chunk}.zip",
                      f"camera/camera_cross_right_120fov/camera_cross_right_120fov.{chunk}.zip"]
        return [("PhysicalAI-AV", f) for f in files]
    if case.dataset == "navsim":
        split, log = case.get("openscene_split") or "trainval", case.get("log_name")
        channels = "CAM_F0, CAM_L0, CAM_R0" if with_eval else "CAM_F0"
        files = [("NAVSIM/OpenScene", f"navsim_logs/{split}/{log}.pkl"),
                 ("nuPlan", f"{case.get('nuplan_camera_zip')}.zip  ({log}/{channels})")]
        if with_eval:
            blob_set = case.get("nuplan_blob_set") or "train"
            files += [("nuPlan", f"nuplan-v1.1_{blob_set}_lidar_N.zip that holds {log}/MergedPointCloud"),
                      ("nuPlan", f"nuplan-v1.1/splits/<split>/{log}.db  (nuPlan v1.1 {blob_set} log databases)")]
        return files
    scene = f"{case.get('scene_name')} (log {case.get('log')})"
    files = [("nuScenes", "v1.0-trainval metadata (v1.0-trainval_meta)"),
             ("nuScenes", f"samples/ + sweeps/CAM_FRONT of {scene}")]
    if with_eval:
        files += [("nuScenes", f"samples/ + sweeps/LIDAR_TOP of {scene}"),
                  ("nuScenes", f"samples/ + sweeps/CAM_FRONT_LEFT, CAM_FRONT_RIGHT of {scene}")]
    return files


def cmd_list(args: argparse.Namespace) -> int:
    cases = _select(args)
    if args.raw_files:
        seen: dict[tuple[str, str], list[str]] = {}
        for case in cases:
            for item in raw_files(case, with_eval=args.with_eval):
                seen.setdefault(item, []).append(case.case_id)
        for (dataset, name), ids in sorted(seen.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            print(f"{dataset}\t{name}\t{len(ids)} case(s)")
        print(f"# {len(seen)} distinct raw file entries for {len(cases)} case(s)", file=sys.stderr)
        return 0
    if args.format == "json":
        json.dump([c.row for c in cases], sys.stdout, indent=2)
        print()
    elif args.format == "csv":
        if cases:
            writer = csv.DictWriter(sys.stdout, fieldnames=list(cases[0].row), lineterminator="\n")
            writer.writeheader()
            writer.writerows(c.row for c in cases)
    else:
        print(f"{'task':<5} {'case_id':<17} {'dataset':<11} source")
        for c in cases:
            extra = f" start={c.get('start_s')}s" if c.dataset == "physicalai" else f" t0={c.get('start_timestamp_us')}us"
            print(f"{c.task:<5} {c.case_id:<17} {c.dataset:<11} {c.get(SOURCE_ID[c.dataset])}{extra}")
        print(f"# {len(cases)} case(s)", file=sys.stderr)
    return 0


def cmd_prepare(args: argparse.Namespace) -> int:
    from .prepare import prepare_cases

    cases = _select(args)
    if not cases:
        print("error: no cases selected", file=sys.stderr)
        return 2
    status = prepare_cases(cases, raw_roots_from_args(args), args.out, with_eval=args.with_eval, overwrite=args.overwrite, workers=args.workers)
    return 1 if status["failed"] else 0


def cmd_verify(args: argparse.Namespace) -> int:
    from drivemirror.common.io import read_json, write_json

    from .verify import verify_cases

    if args.cases or args.dataset or not (args.data / "manifest.json").is_file():
        cases = _select(args)
    else:
        prepared = {(c["task"], c["case_id"]) for c in read_json(args.data / "manifest.json")["cases"]}
        cases = [c for c in _select(args) if (c.task, c.case_id) in prepared]
    report = verify_cases(cases, args.data, compare=args.compare, check_videos=not args.no_video)
    if args.report:
        write_json(args.report, report)
    print(f"verified {len(cases)} case(s): {len(report['ok'])} ok, {len(report['failed'])} failed, "
          f"{len(report['missing'])} missing", file=sys.stderr)
    return 1 if report["failed"] or (report["missing"] and not args.allow_missing) else 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("list", help="list benchmark scenes (data/benchmark/*_scenes.csv)",
                              description="List the benchmark scenes and their public-dataset identifiers.")
    _add_selection(p)
    p.add_argument("--format", choices=("table", "csv", "json"), default="table")
    p.add_argument("--raw-files", action="store_true", help="print the public raw files the selected cases need")
    p.add_argument("--with-eval", action="store_true",
                   help="with --raw-files: include the files of the evaluation references (data prepare --with-eval)")
    p.set_defaults(func=cmd_list)

    p = subparsers.add_parser("prepare", help="build task inputs from the public datasets",
                              description="Build DATA/<task>/<case_id>/{input,eval} from the public raw datasets.")
    _add_selection(p)
    add_raw_root_args(p)
    p.add_argument("--out", type=Path, required=True, help="DATA root to write")
    p.add_argument("--with-eval", action="store_true", help="also prepare geometry / appearance references")
    p.add_argument("--overwrite", action="store_true", help="rebuild cases whose inputs already exist")
    p.add_argument("--workers", type=int, default=1, help="cases prepared in parallel (default 1)")
    p.set_defaults(func=cmd_prepare)

    p = subparsers.add_parser("verify", help="check prepared inputs against the benchmark contract",
                              description="Check 1280x720 / 24 fps / 192-frame videos, first frames and JSON schemas.")
    _add_selection(p)
    p.add_argument("--data", type=Path, required=True, help="DATA root written by 'drivemirror data prepare'")
    p.add_argument("--compare", type=Path, help="another DATA root to compare decoded frames and JSON numbers with")
    p.add_argument("--report", type=Path, help="write a JSON report here")
    p.add_argument("--no-video", action="store_true", help="skip the (slower) video checks")
    p.add_argument("--allow-missing", action="store_true", help="do not fail on selected cases that are not prepared")
    p.set_defaults(func=cmd_verify)
