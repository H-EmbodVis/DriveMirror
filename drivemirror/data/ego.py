"""IT2C ``ego_trajectory.json``: 17 rear-axle ego poses at 2 Hz over the 8 s clip (0, 0.5, ..., 8.0 s).

Port of the benchmark's 2 Hz exporters:

* PhysicalAI-AV (``native_egomotion_resampled``): the clip's raw ``egomotion`` records interpolated with a cubic
  spline (translation) and quaternion SLERP (rotation) at ``start + k/2`` s, the official SDK default, then a
  yaw-only gauge that puts pose 0 at the origin with zero heading (roll and pitch kept).
* NAVSIM / nuScenes (``camera_pose_extrinsics``): the 24 Hz front-camera trajectory of the clip (linear translation +
  SLERP between native camera poses, gauge ``initial_world(ego_0)``, rounded to 1e-10 as in the reference files) is
  converted to ego poses with the inverse camera mounting; the first 16 samples are every 12th 24 Hz pose. The 8.0 s
  pose is interpolated from the native records that bracket exactly 8 s; for NAVSIM this can need the next 2 Hz frame
  of the full OpenScene log after the 17-frame excerpt. Nothing is extrapolated.

The 8.0 s sample is an interpolation boundary only: the last rendered frame is at 191/24 s.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np

VERSION = "drivemirror-ego-trajectory/1"
TIMES = np.arange(17, dtype=float) / 2
DENSE_INDICES = np.arange(0, 192, 12)
CV_FROM_BLENDER = np.diag([1.0, -1.0, -1.0, 1.0])

PHYSICALAI_STRINGS = {
    "world_axes": "+X initial vehicle forward, +Y left, +Z up",
    "world_origin": "initial vehicle rig origin; source +Z gravity axis and camera mount height preserved",
    "matrix_convention": "4x4 for column vectors, ego local to world; ego axes +X forward, +Y left, +Z up",
    "source_time_alignment": "source MP4 seconds approximately equal clip-relative ego seconds; no sub-frame correction",
}
CAMERA_POSE_STRINGS = {
    "world_axes": "+X initial vehicle forward, +Y left, +Z up",
    "world_origin": "Initial ego origin; source gravity and camera mounting transform preserved.",
    "matrix_convention": ("4x4 homogeneous matrices for column vectors, ego local (+X forward, +Y left, +Z up) to world; "
                          "translation is the ego origin position in metres"),
}
NATIVE_POSE_RATE_HZ = {"navsim": 2.0, "nuscenes": 10.0}


# ---------------------------------------------------------------------------------------------------------------
# Interpolation helpers


class PoseTrajectory:
    """Rig-to-anchor poses: quaternion SLERP + cubic-spline translation, no extrapolation (PhysicalAI-AV SDK default).

    Times are clip-relative microseconds as stored in the ``egomotion`` parquet.
    """

    def __init__(self, timestamp_us: Any, translation: Any, quaternion_xyzw: Any) -> None:
        from scipy.interpolate import CubicSpline
        from scipy.spatial.transform import Rotation, Slerp

        self.times = np.asarray(timestamp_us, dtype=np.float64)
        if len(self.times) < 2 or not np.all(np.diff(self.times) > 0):
            raise ValueError("egomotion timestamps must be strictly increasing")
        relative = (self.times - self.times[0]) / 1e6
        self.rotation = Slerp(relative, Rotation.from_quat(quaternion_xyzw))
        self.translation = CubicSpline(relative, translation, extrapolate=False)

    @classmethod
    def from_dataframe(cls, frame: Any) -> "PoseTrajectory":
        frame = frame.sort_values("timestamp")
        return cls(frame.timestamp, frame[["x", "y", "z"]], frame[["qx", "qy", "qz", "qw"]])

    def at(self, timestamp_us: Any):
        times = np.asarray(timestamp_us, dtype=np.float64)
        if np.any(times < self.times[0]) or np.any(times > self.times[-1]):
            raise ValueError("timestamp outside egomotion coverage")
        relative = (times - self.times[0]) / 1e6
        return self.rotation(relative), self.translation(relative)


def yaw_only_world_from_anchor(pose: np.ndarray) -> np.ndarray:
    """Gauge that moves ``pose`` to the origin and removes its yaw about +Z (``initial_world`` in the benchmark)."""
    from scipy.spatial.transform import Rotation

    yaw = math.atan2(pose[1, 0], pose[0, 0])
    transform = np.eye(4)
    transform[:3, :3] = Rotation.from_euler("z", -yaw).as_matrix()
    transform[:3, 3] = -transform[:3, :3] @ pose[:3, 3]
    return transform


initial_world = yaw_only_world_from_anchor


def interpolate_poses(times: Sequence[float], poses: np.ndarray, query: Sequence[float], *, clip: bool = False) -> np.ndarray:
    """Linear translation + SLERP rotation. ``clip`` holds the boundary pose outside the source range."""
    from scipy.spatial.transform import Rotation, Slerp

    times, poses, query = np.asarray(times, float), np.asarray(poses, float), np.asarray(query, float)
    if not np.all(np.diff(times) > 0):
        raise ValueError("source timestamps must strictly increase")
    if clip:
        query = np.clip(query, times[0], times[-1])
    elif query.min() < times[0] or query.max() > times[-1]:
        raise ValueError("interpolation needs native coverage; extrapolation is not allowed")
    output = np.broadcast_to(np.eye(4), (len(query), 4, 4)).copy()
    output[:, :3, :3] = Slerp(times, Rotation.from_matrix(poses[:, :3, :3]))(query).as_matrix()
    output[:, :3, 3] = np.column_stack([np.interp(query, times, poses[:, axis, 3]) for axis in range(3)])
    return output


def camera_trajectory_24hz(source_seconds: Sequence[float], camera_world_cv: np.ndarray, ego0_world: np.ndarray) -> np.ndarray:
    """192 Blender-axis camera poses at i/24 s (the benchmark reference ``camera_matrix_world``, rounded to 1e-10).

    ``camera_world_cv`` are native camera-to-world poses (OpenCV axes) at ``source_seconds`` relative to the clip start;
    ``ego0_world`` is the ego pose of the first native record, which defines the gauge.
    """
    local = initial_world(np.asarray(ego0_world, float))
    source_times = np.asarray(source_seconds, float)
    source_poses = np.asarray([local @ np.asarray(c, float) @ CV_FROM_BLENDER for c in camera_world_cv])
    matrices = interpolate_poses(source_times, source_poses, np.arange(192) / 24, clip=True)
    return matrices.round(10)


# ---------------------------------------------------------------------------------------------------------------
# Documents


def physicalai_trajectory(case_id: str, egomotion: Any, start_seconds: float, end_seconds: float, ego_frame: dict) -> dict:
    """PhysicalAI-AV ``ego_trajectory.json`` from the clip's ``egomotion`` dataframe."""
    if not math.isclose(end_seconds - start_seconds, 8.0, abs_tol=1e-12):
        raise ValueError(f"{case_id}: expected an 8 s window")
    query_us = (float(start_seconds) + TIMES) * 1e6
    rotations, positions = PoseTrajectory.from_dataframe(egomotion).at(query_us)
    source = np.tile(np.eye(4), (len(TIMES), 1, 1))
    source[:, :3, :3] = rotations.as_matrix()
    source[:, :3, 3] = positions
    ego = yaw_only_world_from_anchor(source[0]) @ source
    if not np.isfinite(ego).all():
        raise ValueError(f"{case_id}: egomotion sampling produced a non-finite pose")
    return {
        "version": VERSION, "case_id": case_id, "dataset": "physicalai",
        "units": "metres", "time_units": "seconds", "fps": 2, "sample_rate_hz": 2,
        "duration_seconds": 8, "frame_count": 17, "sample_count": 17,
        "ego_frame": ego_frame, "world_axes": PHYSICALAI_STRINGS["world_axes"],
        "world_origin": PHYSICALAI_STRINGS["world_origin"], "matrix_convention": PHYSICALAI_STRINGS["matrix_convention"],
        "times_seconds": TIMES.tolist(), "ego_matrix_world": ego.tolist(),
        "terminal_boundary": {
            "included": True, "sample_index": 16, "time_seconds": 8.0, "is_output_frame": False,
            "purpose": "Interpolation support after 7.5 s. The 192 output video frames are at 0 through 191/24 s; this sample is not an extra output frame.",
            "source": "Original egomotion sampled at the scene end; not a retimed final video-frame pose.",
        },
        "derivation": {
            "method": "native_egomotion_resampled",
            "source": "PhysicalAI original egomotion rig-to-anchor position and orientation records",
            "translation_interpolation": "cubic spline over source pose records; no extrapolation",
            "orientation_interpolation": "quaternion SLERP; all three rotation axes retained",
            "world_normalization": "Subtract interpolated scene-start position; remove initial yaw only about source +Z gravity axis; retain roll, pitch, and vertical motion.",
            "sampling": "2 Hz at 0, 0.5, ..., 8.0 s; 17 samples including the terminal interpolation boundary. frame_count here counts trajectory samples, not output video frames.",
            "source_time_alignment": PHYSICALAI_STRINGS["source_time_alignment"],
        },
    }


def endpoint_bracket(timestamps_us: Sequence[int], t0_us: int) -> list[int]:
    """Indices of the native records bracketing ``t0 + 8 s`` (one index if a record is exactly at 8 s)."""
    stamps = np.asarray(timestamps_us, dtype=np.int64)
    if not np.all(np.diff(stamps) > 0):
        raise ValueError("native timestamps must strictly increase")
    target = int(t0_us) + 8_000_000
    if not stamps[0] <= target <= stamps[-1]:
        raise ValueError("native records do not cover 8 s; the endpoint cannot be interpolated")
    upper = int(np.searchsorted(stamps, target, side="left"))
    lower = upper if stamps[upper] == target else upper - 1
    return [lower] if lower == upper else [lower, upper]


def camera_pose_trajectory(case_id: str, dataset: str, camera_matrix_world: np.ndarray, camera_to_ego: np.ndarray,
                           anchor: np.ndarray, endpoint_seconds: Sequence[float], endpoint_camera_cv: np.ndarray,
                           ego_frame: dict) -> dict:
    """NAVSIM / nuScenes ``ego_trajectory.json``.

    ``camera_matrix_world``: 192 rounded Blender-axis camera poses (:func:`camera_trajectory_24hz`);
    ``camera_to_ego``: the calibration's Blender-axis mounting; ``anchor``: full-precision gauge
    (``initial_world(ego_0)``); ``endpoint_*``: native camera records (OpenCV, source world) bracketing 8 s.
    """
    camera = np.asarray(camera_matrix_world, float)
    mount = np.asarray(camera_to_ego, float)
    ego24 = camera @ np.linalg.inv(mount)
    bracket = np.asarray([anchor @ np.asarray(c, float) @ CV_FROM_BLENDER for c in endpoint_camera_cv])
    endpoint_seconds = np.asarray(endpoint_seconds, float)
    camera_end = bracket[0] if len(endpoint_seconds) == 1 else interpolate_poses(endpoint_seconds, bracket, [8.0])[0]
    endpoint = camera_end @ np.linalg.inv(mount)
    poses = [ego24[int(i)].tolist() for i in DENSE_INDICES] + [endpoint.tolist()]
    return {
        "version": VERSION, "case_id": case_id, "dataset": dataset,
        "units": "metres", "time_units": "seconds", "fps": 2, "duration_seconds": 8, "frame_count": 17,
        "ego_frame": ego_frame, "world_axes": CAMERA_POSE_STRINGS["world_axes"],
        "world_origin": CAMERA_POSE_STRINGS["world_origin"], "matrix_convention": CAMERA_POSE_STRINGS["matrix_convention"],
        "sample_rate_hz": 2, "sample_count": 17, "times_seconds": TIMES.tolist(), "ego_matrix_world": poses,
        "derivation": {
            "method": "camera_pose_extrinsics",
            "formula": "T_world_from_ego(t) = T_world_from_camera_blender(t) @ inverse(T_ego_from_camera_blender)",
            "camera_local_axes": "Blender: +X right, +Y up, -Z forward",
            "extrinsic_direction": "camera local to ego local",
            "intrinsic_usage": "The camera calibration identifies the matching front camera; intrinsics do not enter the rigid pose conversion.",
            "sampling": "2 Hz at exactly 0, 0.5, ..., 8.0 seconds; 17 poses including an interpolation support endpoint.",
            "first_sixteen_samples": "Exact every-twelfth samples of the independently verified 24 Hz ego trajectory, from 0 through 7.5 seconds.",
            "endpoint": "The 8.0-second pose comes from original native source camera records covering that time, using linear camera translation and orientation SLERP before removing the mounting. It is never the 7.958333-second pose relabeled.",
            "endpoint_role": "Right interpolation boundary for the final frames of the fixed 1280x720, 24 fps, 192-frame, 8-second render; the last rendered time is 191/24 seconds, not 8 seconds.",
            "playback_interpolation": "Interpolate ego translation linearly and ego orientation with quaternion SLERP between supplied timestamps; do not extrapolate.",
            "world_frame_policy": "Original gravity, world axes, world origin and dataset ego-origin height preserved, using the original full-precision source-to-world transform; no new alignment.",
            "native_pose_rate_hz": NATIVE_POSE_RATE_HZ[dataset],
            "extrapolation": False,
            "boundary_hold_seconds": 0.0,
        },
    }


def validate_trajectory(document: Any, calibration: dict | None = None, case_id: str | None = None) -> list[str]:
    """Schema checks for ``ego_trajectory.json``; returns a list of problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(document, dict):
        return ["trajectory is not a JSON object"]
    if document.get("version") != VERSION:
        problems.append(f"version {document.get('version')!r} is not {VERSION}")
    if case_id is not None and document.get("case_id") != case_id:
        problems.append(f"case_id {document.get('case_id')!r} != {case_id!r}")
    if document.get("units") != "metres" or document.get("time_units") != "seconds":
        problems.append("units must be metres / seconds")
    times = document.get("times_seconds")
    if not isinstance(times, list) or len(times) != 17 or not np.allclose(times, TIMES, atol=0, rtol=0):
        problems.append("times_seconds must be 0, 0.5, ..., 8.0 (17 samples)")
    if document.get("sample_count") != 17 or document.get("sample_rate_hz") != 2:
        problems.append("sample_count must be 17 and sample_rate_hz 2")
    try:
        poses = np.asarray(document.get("ego_matrix_world"), dtype=float)
        if poses.shape != (17, 4, 4) or not np.isfinite(poses).all():
            raise ValueError
    except (TypeError, ValueError):
        return problems + ["ego_matrix_world must be 17 finite 4x4 matrices"]
    rotation = poses[:, :3, :3]
    if np.abs(poses[:, 3] - [0, 0, 0, 1]).max() > 1e-9 or np.abs(rotation.swapaxes(1, 2) @ rotation - np.eye(3)).max() > 1e-6 \
            or np.abs(np.linalg.det(rotation) - 1).max() > 1e-6:
        problems.append("ego_matrix_world contains non-rigid matrices")
    if np.abs(poses[0, :3, 3]).max() > 1e-6 or abs(math.atan2(poses[0, 1, 0], poses[0, 0, 0])) > 1e-6:
        problems.append("pose 0 must be at the origin with zero yaw")
    step = np.linalg.norm(np.diff(poses[:, :3, 3], axis=0), axis=1)
    if step.max() > 30:
        problems.append(f"implausible ego displacement {step.max():.1f} m in 0.5 s")
    if calibration is not None and document.get("ego_frame") != calibration.get("ego_frame"):
        problems.append("ego_frame differs from camera_calibration.json")
    return problems
