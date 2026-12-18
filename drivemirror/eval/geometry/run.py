"""Per-case geometry evaluation: virtual-LiDAR Chamfer distance and projected depth (benchmark protocol).

For one submission (``SUB/<agent>/<task>/<case>/{scene.blend,render.mp4}``) and its prepared
reference (``DATA/<task>/<case>/eval/lidar``):

1. Checkpoints 0, 2, 4, 6 s and the last frame are placed on the delivered ``render.mp4`` PTS; each
   maps to the nearest reference-video frame, whose recorded returns form the reference cloud.
2. The recorded ray pattern (plus no-return rays) is cast in ``scene.blend`` by Blender from the LiDAR
   mounted on the agent's evaluated active camera (``blender/scan_probe.py``, BVH ray casting against
   render-visible geometry, 50 m). NAVSIM uses the virtual ego-origin scanner with the agent's own
   ego-vehicle geometry excluded.
3. Chamfer distance per scope (``front_visible`` is the reported CD; ``full`` feeds the depth metric).
4. AbsRel / delta1 between the projected ``full``-scope clouds in the recorded front camera.

The result is written to ``RUN/<agent>/<task>/<case>/geometry/metrics.json`` (paths relative to the
run case directory or to the submission root).
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.cameras import camera_from_dict
from drivemirror.common.io import sha256_file, write_json

from . import chamfer, depth
from .probe import SCAN_PROBE, run_blender, video_timestamps
from .reference import VIDEO_FPS, VIDEO_FRAMES, load_lidar_reference

SCHEMA = "drivemirror-geometry-metrics/1"
SCAN_MARGIN_M = 1e-4  # cast slightly past 50 m so a surface exactly at 50 m is retained; the ROI is strict
REPORTED_SCOPE = "front_visible"


def sampling_plan(video: Path | None, requested: list[float] | None = None) -> tuple[list[int], dict[int, float], dict]:
    """1-based output frames and their times: 0, 2, 4, 6 s plus the actual last frame of ``render.mp4``."""
    if video is not None and Path(video).is_file():
        timestamps, record = video_timestamps(video)
        record["timing_source"] = "render.mp4 presentation timestamps"
    else:
        timestamps = np.arange(VIDEO_FRAMES, dtype=float) / VIDEO_FPS
        record = {"timing_source": "render contract (no render.mp4)", "frames": VIDEO_FRAMES, "fps": VIDEO_FPS}
    last = float(timestamps[-1])
    times = list(requested) if requested is not None else [t for t in chamfer.DEFAULT_TIMES if t < last] + [last]
    if not times or any(not np.isfinite(t) or t < 0 or t > last + 1e-6 for t in times):
        raise ValueError(f"Times must be within the actual output interval [0, {last:g}] s")
    frames = [int(np.argmin(np.abs(timestamps - t))) + 1 for t in times]
    if len(set(frames)) != len(frames):
        raise ValueError("Requested checkpoints map to duplicate output frames")
    return frames, dict(zip(frames, map(float, times))), record


def reference_video_frame(time_s: float) -> int:
    """Nearest frame of the 24 fps, 192-frame reference video."""
    times = np.arange(VIDEO_FRAMES) / VIDEO_FPS
    if time_s < 0 or time_s > times[-1] + 1e-6:
        raise ValueError(f"Reference video does not cover {time_s:g}s")
    return int(np.abs(times - time_s).argmin())


def _ego_exclusion(document: dict, exclude_objects: list[str]) -> tuple[dict | None, list[str]]:
    policy = document.get("ego_exclusion")
    if not exclude_objects:
        return policy, []
    if policy:  # NAVSIM: named objects join the automatic ego-vehicle exclusion
        return {**policy, "objects": list(exclude_objects)}, []
    return None, list(exclude_objects)


def evaluate_case(
    data_case: Path,
    sub_case: Path,
    out_dir: Path,
    *,
    blender: str | None = None,
    threads: int | None = None,
    exclude_objects: list[str] | None = None,
    save_clouds: bool = False,
    keep_work: bool = False,
    timeout: float = 3600.0,
) -> dict[str, Any]:
    """Evaluate one submission against its reference; returns (and writes) the metrics document."""
    started = time.monotonic()
    out_dir = Path(out_dir)
    work = out_dir / "work"
    work.mkdir(parents=True, exist_ok=True)
    scene, video = Path(sub_case) / "scene.blend", Path(sub_case) / "render.mp4"
    if not scene.is_file():
        raise FileNotFoundError("submission has no scene.blend")
    exclude_objects = list(exclude_objects or [])
    reference = load_lidar_reference(data_case)
    document = reference.document
    camera = camera_from_dict(document["camera"])
    rig = chamfer.Rig(document["T_ego_from_camera_cv"], document["T_ego_from_lidar"], document.get("ego_exclusion"))
    ego_exclusion, request_excludes = _ego_exclusion(document, exclude_objects)
    before = {"scene_sha256": sha256_file(scene), "video_sha256": sha256_file(video) if video.is_file() else None}

    frames, times, output_video = sampling_plan(video)
    references: dict[int, dict] = {}
    frame_meta: dict[str, dict] = {}
    for frame in frames:
        t = times[frame]
        try:
            k = reference_video_frame(t)
            entry = reference.frame(k)
            if entry is None:
                raise ValueError(f"reference pack has no video frame {k}")
            if entry.get("status") != "ok":
                raise ValueError(entry.get("reason", "reference frame undefined"))
            references[frame] = chamfer.reference_frame(reference.points[k], camera, rig, entry.get("meta"))
            frame_meta[str(frame)] = {"time_seconds": t, "reference_video_frame": k, "reference": references[frame]["meta"]}
        except (OSError, ValueError, IndexError) as exc:
            frame_meta[str(frame)] = {"time_seconds": t, "reference_error": str(exc)}

    scanned = list(references)
    probe: dict = {}
    ranges: dict[int, np.ndarray] = {}
    if scanned:
        np.savez(
            work / "rays.npz",
            **{f"dirs_{f}": chamfer.scan_rays_lidar(references[f], rig).astype(np.float32) for f in scanned},
        )
        request = {
            "mode": "scan",
            "frames": scanned,
            "rays_npz": "rays.npz",
            "origin_cv": [float(x) for x in rig.origin],
            "camera_from_lidar_cv": rig.camera_from_lidar.tolist(),
            "directions_frame": "lidar",
            "times_seconds": {str(f): float(times[f]) for f in scanned},
            "max_range_m": chamfer.MAX_RANGE_M + SCAN_MARGIN_M,
            "out_npz": "ranges.npz",
            "ego_exclusion": ego_exclusion,
        }
        if request_excludes:
            request["exclude_objects"] = request_excludes
        probe = run_blender(scene, SCAN_PROBE, request, work, name="scan", blender=blender, threads=threads, timeout=timeout)
        with np.load(work / "ranges.npz") as archive:
            ranges = {f: archive[f"ranges_{f}"] for f in scanned}
        if not keep_work:
            (work / "rays.npz").unlink(missing_ok=True)

    clouds: dict[str, np.ndarray] = {"lidar_origin_cv_m": rig.origin}
    chamfer_reports: dict[str, dict] = {}
    for scope in chamfer.SCOPES:
        per_frame = {}
        for frame in frames:
            if frame in references:
                selected = chamfer.scoped_point_clouds(references[frame], ranges[frame], rig.origin, camera, scope)
                real, predicted = selected["reference"], selected["candidate"]
                reading = chamfer.frame_readings(
                    references[frame], ranges[frame], rig.origin, camera, scope, clouds=selected
                )
            else:
                real, predicted = np.empty((0, 3)), np.empty((0, 3))
                reading = {"status": "undefined", "reason": frame_meta[str(frame)]["reference_error"]}
            clouds[f"f{frame}_{scope}_gt"] = real.astype(np.float32)
            clouds[f"f{frame}_{scope}_model"] = predicted.astype(np.float32)
            per_frame[str(frame)] = {**reading, "time_seconds": times[frame]}
        summary = chamfer.summarize(list(per_frame.values()))
        chamfer_reports[scope] = {
            "status": "ok" if summary["frames_defined"] == len(frames) else "partial" if summary["frames_defined"] else "undefined",
            "summary": summary,
            "per_frame": per_frame,
        }

    # Depth: both full-scope clouds (float32, as stored by the reported pipeline) in the recorded camera
    # resized to the delivered video grid.
    target = depth.resize_camera(camera, int(output_video.get("width") or camera.width))
    if output_video.get("height") and target.height != int(output_video["height"]):
        raise ValueError("Recorded camera aspect ratio differs from the delivered video; refusing to crop or stretch")
    maps = {"gt": [], "model": []}
    for frame in frames:
        for kind in maps:
            if frame in references:
                maps[kind].append(
                    depth.project_depth(clouds[f"f{frame}_full_{kind}"], target, range_origin_camera=rig.origin)
                )
            else:
                maps[kind].append(np.full((target.height, target.width), np.nan, np.float32))
    depth_report = depth.evaluate_depth_metrics(np.stack(maps["model"]), np.stack(maps["gt"]))
    for row, frame in zip(depth_report["per_frame"], frames):
        row["time_seconds"] = times[frame]

    after = {"scene_sha256": sha256_file(scene), "video_sha256": before["video_sha256"]}
    if after != before:
        raise RuntimeError("scene.blend changed during the evaluation")
    if save_clouds:
        np.savez_compressed(out_dir / "point_clouds.npz", **clouds)
    if not keep_work and not any(work.iterdir()):
        shutil.rmtree(work)

    reported = chamfer_reports[REPORTED_SCOPE]["summary"]
    status = "ok" if reported["chamfer_m"] is not None else "failed"
    result = {
        "schema": SCHEMA,
        "task": document["task"],
        "case_id": document["case_id"],
        "dataset": document["dataset"],
        "status": status,
        "cd_m": reported["chamfer_m"],
        "absrel": depth_report["absrel"],
        "delta1": depth_report["delta1"],
        "versions": {
            "chamfer": chamfer.VERSION,
            "depth_projection": depth.PROJECTION_VERSION,
            "depth_metrics": depth.METRICS_VERSION,
            "navsim_ego_exclusion": (document.get("ego_exclusion") or {}).get("version"),
        },
        "protocol": {
            "cd": f"chamfer_m of scope {REPORTED_SCOPE}; cap {chamfer.CAP_M} m; ROI {chamfer.MIN_LIDAR_RANGE_M}-{chamfer.MAX_RANGE_M} m",
            "depth": "absolute AbsRel / delta1 on pixels valid in both projected full-scope clouds",
            "scanner": document.get("scanner"),
        },
        "submission": {
            "scene": "scene.blend",
            "video": "render.mp4" if video.is_file() else None,
            **before,
            "exclude_objects": exclude_objects,
        },
        "sampling": {
            "frames": frames,
            "times_seconds": [times[f] for f in frames],
            "output_video": output_video,
            "reference_frames": {str(f): m.get("reference_video_frame") for f, m in frame_meta.items()},
        },
        "lidar_origin_cv_m": rig.origin.tolist(),
        "lidar_frames": frame_meta,
        "chamfer": chamfer_reports,
        "depth": {
            "projection": {"width": target.width, "height": target.height, "occlusion_radius_px": depth.OCCLUSION_RADIUS_PX},
            **depth_report,
        },
        "scan": {
            "probe": "blender/scan_probe.py",
            "blender_version": probe.get("blender_version"),
            "frames": probe.get("frames"),
            "seconds": probe.get("seconds"),
            "ranges_file": "work/ranges.npz" if keep_work or (work / "ranges.npz").exists() else None,
            "ego_exclusion": ego_exclusion,
        },
        "point_clouds": "point_clouds.npz" if save_clouds else None,
        "runtime_seconds": round(time.monotonic() - started, 2),
    }
    write_json(out_dir / "metrics.json", result)
    return result
