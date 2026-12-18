"""Per-case ego ADE / FDE: sample the agent's camera in ``scene.blend`` and compare to the recorded ego path.

Writes ``RUN/<agent>/<task>/<case>/ego/metrics.json`` (and ``trajectories.npz``). See ``ade.py`` for
the protocol.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.io import sha256_file, write_json
from drivemirror.eval.geometry.probe import EGO_PROBE, run_blender, video_timestamps
from drivemirror.eval.geometry.reference import VIDEO_FPS, VIDEO_FRAMES, load_ego_poses

from . import ade

SCHEMA = "drivemirror-ego-metrics/1"


def reference_end_seconds(data_case: Path, ego_poses: dict) -> float:
    """End of the common reference interval (recorded video and ego poses)."""
    video = Path(data_case) / "eval" / "reference.mp4"
    last_video = video_timestamps(video)[0][-1] if video.is_file() else (VIDEO_FRAMES - 1) / VIDEO_FPS
    return min(float(last_video), float(ego_poses["times_seconds"][-1]))


def evaluate_case(
    data_case: Path,
    sub_case: Path,
    out_dir: Path,
    *,
    blender: str | None = None,
    threads: int | None = None,
    timeout: float = 1800.0,
) -> dict[str, Any]:
    started = time.monotonic()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    scene, video = Path(sub_case) / "scene.blend", Path(sub_case) / "render.mp4"
    if not scene.is_file() or not video.is_file():
        raise FileNotFoundError("submission needs scene.blend and render.mp4")
    poses = load_ego_poses(data_case)
    dataset = poses["dataset"]
    mount = np.asarray(poses["T_ego_from_camera_cv"], float)
    before = {"scene_sha256": sha256_file(scene), "video_sha256": sha256_file(video)}
    timestamps, video_record = video_timestamps(video)
    end = reference_end_seconds(data_case, poses)
    times = timestamps[timestamps <= end + 1e-6]
    reference_ego = ade.sample_reference_ego(poses, times)
    steps = np.diff(timestamps)
    video_fps = (
        (len(timestamps) - 1) / timestamps[-1] if np.allclose(steps, steps.mean(), rtol=0, atol=2e-6) else None
    )
    probe = run_blender(
        scene,
        EGO_PROBE,
        {"mode": "ego", "times_seconds": times.tolist(), "video_fps": video_fps},
        out_dir,
        name="ego",
        blender=blender,
        threads=threads,
        timeout=timeout,
    )
    if not np.allclose(probe["times_seconds"], times, rtol=0, atol=1e-9):
        raise ValueError("Blender poses were not sampled at the requested video times")
    candidate_ego = ade.ego_world_poses(np.asarray(probe["camera_matrix_world_blender_m"]) @ ade.BLENDER_TO_CV, mount)
    if sha256_file(scene) != before["scene_sha256"]:
        raise RuntimeError("scene.blend changed during the evaluation")
    metrics = ade.compare_ego_poses(reference_ego, candidate_ego, times, dataset=dataset)
    reference_local, candidate_local = ade.comparison_poses(reference_ego, candidate_ego, dataset=dataset)
    np.savez_compressed(
        out_dir / "trajectories.npz",
        times_seconds=times,
        reference_ego_world_flu_m=reference_ego,
        candidate_ego_world_flu_m=candidate_ego,
        reference_ego_initial_flu_m=reference_local,
        candidate_ego_initial_flu_m=candidate_local,
    )
    excluded = len(timestamps) - len(times)
    result = {
        "schema": SCHEMA,
        "task": poses["task"],
        "case_id": poses["case_id"],
        "dataset": dataset,
        "status": "ok",
        "ade_m": metrics["xy"]["ade_m"],
        "fde_m": metrics["xy"]["fde_m"],
        "sample_count": len(times),
        "version": ade.VERSION,
        "protocol": ade.protocol(dataset),
        "camera_to_ego_cv": mount.tolist(),
        "candidate_camera_basis": probe.get("camera_basis"),
        "submission": {"scene": "scene.blend", "video": "render.mp4", **before},
        "sampling": {
            "times_seconds": times.tolist(),
            "fde_time_seconds": float(times[-1]),
            "excluded_tail_frames": excluded,
            "candidate_video": video_record,
            "scene_fps": probe.get("scene_fps"),
            "blender_version": probe.get("blender_version"),
        },
        "metrics": metrics,
        "trajectory_file": "trajectories.npz",
        "runtime_seconds": round(time.monotonic() - started, 2),
    }
    if excluded:
        result["note"] = "the reference interval ends before the candidate video; the excluded tail is recorded"
    write_json(out_dir / "metrics.json", result)
    return result
