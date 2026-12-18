"""Pooled FID / FVD of one agent on one task (``drivemirror eval appearance run``).

Inputs per case:

* front: ``DATA/<task>/<case>/eval/reference.mp4`` vs ``SUB/<agent>/<task>/<case>/render.mp4``;
* sides: ``DATA/<task>/<case>/eval/sides/<view>.mp4`` vs ``RUN/<agent>/<task>/<case>/appearance/<view>.mp4``
  (written by ``render-sides``).

Writes ``OUT/<agent>/<task>/appearance/metrics.json`` and caches per-clip features in
``OUT/<agent>/<task>/appearance/features/``.
"""

from __future__ import annotations

import time
from pathlib import Path

from drivemirror.common.io import write_json
from drivemirror.common.layout import data_case_dir, run_case_dir, sub_case_dir

from . import fd
from .sides import side_pair
from .weights import weight_path


def appearance_dir(run_root: Path, agent: str, task: str) -> Path:
    return Path(run_root) / agent / task / "appearance"


def side_render_dir(run_root: Path, agent: str, task: str, case_id: str) -> Path:
    return run_case_dir(run_root, agent, task, case_id) / "appearance"


def view_inputs(data_root: Path, sub_root: Path, runs_root: Path, agent: str, task: str, case_id: str, view: str) -> dict:
    data_dir = data_case_dir(data_root, task, case_id)
    if view == "front":
        render = sub_case_dir(sub_root, agent, task, case_id) / "render.mp4"
        reference = data_dir / "eval" / "reference.mp4"
        for path in (render, reference):
            if not path.is_file():
                raise ValueError(f"missing {path.name} for {case_id}")
        fmt = fd.front_video_format(render)
        return {"reference_video": reference, "render_video": render, "width": fmt["width"], "height": fmt["height"],
                "fps": fmt["fps"], "evaluation_end_seconds": None}
    return side_pair(data_dir, side_render_dir(runs_root, agent, task, case_id), view)


def evaluate(*, data_root: Path, sub_root: Path, runs_root: Path, out_root: Path, agent: str, task: str,
             cases: list[str], inception: Path, i3d: Path, device: str = "cpu", config: fd.FDConfig = fd.FDConfig(),
             feature_cache: Path | None = None, refresh: bool = False, log=None) -> dict:
    log = log or (lambda message: print(message, flush=True))
    out = appearance_dir(out_root, agent, task)
    cache = Path(feature_cache) if feature_cache else out / "features"
    extractors = fd.Extractors(inception, i3d, device=device, config=config)
    pairs, failures = [], []
    started = time.monotonic()
    for index, case_id in enumerate(cases, 1):
        for view in fd.VIEWS:
            stage = "inputs"
            try:
                item = view_inputs(data_root, sub_root, runs_root, agent, task, case_id, view)
                stage = "timeline"
                reference_info = fd.with_end(fd.inspect_video(item["reference_video"]), item["evaluation_end_seconds"])
                candidate_info = fd.with_end(fd.inspect_video(item["render_video"]), item["evaluation_end_seconds"])
                halves, _ = fd.pair_halves(reference_info, candidate_info, config.sample_fps, config)
                pending = []
                for segment, part in halves.items():
                    stage = segment
                    common = dict(bounds=part["bounds_seconds"], cache_dir=cache, refresh=refresh)
                    reference, _ = fd.cached_features(extractors, item["reference_video"], part["times"], item["width"],
                                                      item["height"], f"reference__{task}__{case_id}__{view}__{segment}",
                                                      **common)
                    candidate, _ = fd.cached_features(extractors, item["render_video"], part["times"], item["width"],
                                                      item["height"], f"candidate__{task}__{case_id}__{view}__{segment}",
                                                      **common)
                    pending.append({"case": case_id, "view": view, "segment": segment, "reference": reference,
                                    "candidate": candidate})
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                failures.append({"case": case_id, "view": view, "stage": stage, "reason": f"{type(exc).__name__}: {exc}"})
                continue
            pairs.extend(pending)  # a view contributes only once both halves are available
        log(f"[{index}/{len(cases)}] {agent} {task} {case_id}: "
            f"{sum(p['case'] == case_id for p in pairs)}/{fd.CLIPS_PER_CASE} clips")
    primary = fd.pooled_report(pairs, requested_cases=cases)
    result = {
        "version": fd.VERSION, "agent": agent, "task": task, "status": primary["status"],
        "fid": primary.get("fid", {}).get("fid"), "fvd": primary.get("fvd", {}).get("fvd"),
        "n_cases": primary["n_cases"], "n_clips": primary["n_clips"], "n_frames": primary.get("n_frames"),
        "n_requested_cases": primary["n_requested_cases"], "excluded_cases": primary["excluded_cases"],
        "warnings": primary.get("warnings", []), "reason": primary.get("reason"),
        "failures": failures, "diagnostics": fd.diagnostics(pairs),
        "protocol": fd.protocol(config), "extractors": extractors.metadata,
        "feature_seconds": round(time.monotonic() - started, 1),
    }
    write_json(out / "metrics.json", result)
    return result


def default_weights(directory: str | None) -> tuple[Path, Path]:
    return weight_path("inception", directory), weight_path("i3d", directory)
