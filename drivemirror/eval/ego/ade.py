"""Ego-trajectory ADE / FDE at the dataset rear-axle origin (port of the benchmark's ego metric).

Protocol ``drivemirror-ego-ade-v4-rendered-basis-dataset-frames-pts`` (reproduced exactly):

* The candidate trajectory is the agent's evaluated active Blender camera, sampled at every
  ``render.mp4`` presentation timestamp inside the reference interval (``blender/ego_probe.py``),
  converted to the rear axle with the recorded camera-to-ego mount: ``T_world_ego = T_world_camera_cv
  @ inv(T_ego_camera_cv)``. A reflected rendered camera basis gets one fixed world-X chart.
* The reference rear-axle poses (``eval/ego_poses.json``) are interpolated to the same times
  (PhysicalAI: cubic translation; NAVSIM / nuScenes: linear; SLERP rotation; no extrapolation).
* Both trajectories are expressed in the dataset's initial ego frame: full SE(3) at t0 for PhysicalAI;
  yaw-only StateSE2 for NAVSIM (pyquaternion yaw, after aligning the candidate's initial heading to the
  recorded source-world heading) and nuScenes (projected forward axis).
* ADE = mean over samples of the horizontal (xy) position error, FDE = error at the last compared
  sample. No scale fitting, no time warping.
"""

from __future__ import annotations

import numpy as np

from drivemirror.eval.geometry.transforms import CV_FROM_BLENDER, FLU_FROM_CV, PoseTrajectory

VERSION = "drivemirror-ego-ade-v4-rendered-basis-dataset-frames-pts"
BLENDER_TO_CV = CV_FROM_BLENDER
DATASET_POLICIES = {
    "physicalai": {
        "frame_policy": "physicalai_initial_ego_se3",
        "rotation_mode": "full_se3",
        "translation_interpolation": "cubic",
        "reference_convention": "inverse full t0 pose applied to XYZ (PhysicalAI-AV development kit convention)",
    },
    "navsim": {
        "frame_policy": "navsim_initial_ego_se2",
        "rotation_mode": "yaw_only",
        "yaw_method": "pyquaternion_yaw_pitch_roll",
        "translation_interpolation": "linear",
        "reference_convention": "NAVSIM ego_status [x, y, Quaternion.yaw_pitch_roll[0]], relative StateSE2",
        "candidate_world_registration": "initial projected heading aligned to the recorded source-world heading",
    },
    "nuscenes": {
        "frame_policy": "nuscenes_initial_ego_se2",
        "rotation_mode": "yaw_only",
        "yaw_method": "projected_forward_axis",
        "translation_interpolation": "linear",
        "reference_convention": "nuScenes prediction SDK quaternion_yaw (forward axis projected to world XY)",
    },
}


def protocol(dataset: str) -> dict:
    if dataset not in DATASET_POLICIES:
        raise ValueError(f"Unsupported ego ADE dataset: {dataset}")
    return {
        "version": VERSION,
        "dataset": dataset,
        "point": "dataset ego origin (rear-axle reference point)",
        "ego_axes": "+X forward, +Y left, +Z up",
        "primary_dimensions": "xy",
        "scale_fitting": False,
        "time_warping": False,
        "time_sampling": "every delivered render.mp4 frame PTS in the common reference interval, starting at zero",
        **DATASET_POLICIES[dataset],
    }


def _check_rigid(poses: np.ndarray, name: str) -> np.ndarray:
    poses = np.asarray(poses, dtype=float)
    if poses.ndim != 3 or poses.shape[1:] != (4, 4) or not len(poses) or not np.isfinite(poses).all():
        raise ValueError(f"{name}: need nonempty finite N x 4 x 4 poses")
    rotation = poses[:, :3, :3]
    if (
        not np.allclose(poses[:, 3], [0, 0, 0, 1], atol=1e-6)
        or not np.allclose(rotation.swapaxes(1, 2) @ rotation, np.eye(3), atol=1e-3)
        or not np.allclose(np.linalg.det(rotation), 1, atol=1e-3)
    ):
        raise ValueError(f"{name}: rotation contains scale, reflection or shear")
    return poses


def displacement_errors(reference, candidate) -> dict:
    """Position / rotation errors at matching times in a declared common frame."""
    from scipy.spatial.transform import Rotation

    reference = _check_rigid(reference, "reference")
    candidate = _check_rigid(candidate, "candidate")
    if reference.shape != candidate.shape:
        raise ValueError("need matching N x 4 x 4 poses")
    delta = candidate[:, :3, 3] - reference[:, :3, 3]
    errors = np.linalg.norm(delta, axis=1)
    horizontal = np.linalg.norm(delta[:, :2], axis=1)
    rotation_errors = np.degrees(
        (Rotation.from_matrix(reference[:, :3, :3]).inv() * Rotation.from_matrix(candidate[:, :3, :3])).magnitude()
    )
    return {
        "ade_m": float(errors.mean()),
        "fde_m": float(errors[-1]),
        "ade_xy_m": float(horizontal.mean()),
        "fde_xy_m": float(horizontal[-1]),
        "error_m_per_sample": errors.tolist(),
        "rotation_mae_deg": float(rotation_errors.mean()),
    }


def ego_world_poses(camera_cv, camera_to_ego_cv) -> np.ndarray:
    """T_world_ego = T_world_camera_cv @ inv(T_ego_camera_cv), ego FLU axes."""
    mount = _check_rigid(np.asarray(camera_to_ego_cv, float)[None], "camera-to-ego mount")[0]
    poses = np.asarray(camera_cv, dtype=float) @ np.linalg.inv(mount) @ FLU_FROM_CV @ FLU_FROM_CV.T
    return _check_rigid(poses, "ego poses")


def heading_yaw(rotations, *, dataset: str) -> np.ndarray:
    """Each dataset's own yaw extraction, including its quaternion convention."""
    from scipy.spatial.transform import Rotation

    if dataset == "navsim":
        x, y, z, w = Rotation.from_matrix(rotations).as_quat().T
        return np.arctan2(2 * (w * z - x * y), 1 - 2 * (y * y + z * z))
    if dataset == "nuscenes":
        return np.arctan2(rotations[:, 1, 0], rotations[:, 0, 0])
    raise ValueError(f"Yaw-only conversion is not the selected dataset convention: {dataset}")


def poses_in_initial_ego_frame(ego_world, *, dataset: str, source_heading_yaw: float | None = None) -> np.ndarray:
    """Full t0 SE(3) for PhysicalAI, planar StateSE2 / yaw for NAVSIM and nuScenes."""
    from scipy.spatial.transform import Rotation

    policy = protocol(dataset)
    world = _check_rigid(ego_world, "ego poses").copy()
    world[:, :3, :3] = Rotation.from_matrix(world[:, :3, :3]).as_matrix()
    if dataset == "navsim" and source_heading_yaw is not None:
        # pyquaternion's yaw is not gauge-equivariant under roll / pitch: put the candidate in the
        # recorded initial heading gauge with one Z rotation before the NAVSIM StateSE2 conversion.
        heading = np.arctan2(world[0, 1, 0], world[0, 0, 0])
        gauge = np.eye(4)
        gauge[:3, :3] = Rotation.from_euler("z", source_heading_yaw - heading).as_matrix()
        world[:, :3, 3] -= world[0, :3, 3].copy()
        world = gauge @ world
    if policy["rotation_mode"] == "yaw_only":
        yaw = heading_yaw(world[:, :3, :3], dataset=dataset)
        world[:, :3, :3] = Rotation.from_euler("z", yaw[:, None]).as_matrix()
    initial_from_world = np.eye(4)
    initial_from_world[:3, :3] = world[0, :3, :3].T
    initial_from_world[:3, 3] = -initial_from_world[:3, :3] @ world[0, :3, 3]
    relative = initial_from_world @ world
    relative[0] = np.eye(4)
    return relative


def comparison_poses(reference_ego, candidate_ego, *, dataset: str) -> tuple[np.ndarray, np.ndarray]:
    from scipy.spatial.transform import Rotation

    reference_local = poses_in_initial_ego_frame(reference_ego, dataset=dataset)
    heading = None
    if dataset == "navsim":
        rotation = Rotation.from_matrix(np.asarray(reference_ego)[0, :3, :3]).as_matrix()
        heading = float(np.arctan2(rotation[1, 0], rotation[0, 0]))
    candidate_local = poses_in_initial_ego_frame(candidate_ego, dataset=dataset, source_heading_yaw=heading)
    return reference_local, candidate_local


def sample_reference_ego(ego_poses: dict, times) -> np.ndarray:
    """Interpolate the recorded rear-axle poses of ``eval/ego_poses.json`` to ``times`` (no extrapolation)."""
    from scipy.spatial.transform import Rotation, Slerp

    source_times = np.asarray(ego_poses["times_seconds"], float)
    target = np.asarray(times, float)
    if (
        len(source_times) < 2
        or np.any(np.diff(source_times) <= 0)
        or target.ndim != 1
        or len(target) < 2
        or not np.isfinite(target).all()
        or np.any(np.diff(target) <= 0)
    ):
        raise ValueError("Reference and evaluation times must be finite and strictly increasing")
    if target[0] < source_times[0] - 1e-6 or target[-1] > source_times[-1] + 1e-6:
        raise ValueError("No reference trajectory extrapolation is allowed")
    ego = _check_rigid(ego_poses["T_world_from_ego"], "reference ego poses")
    if len(ego) != len(source_times):
        raise ValueError("Reference needs one pose per timestamp")
    query = np.clip(target, source_times[0], source_times[-1])
    if ego_poses["translation_interpolation"] == "cubic":
        trajectory = PoseTrajectory(source_times * 1e6, ego[:, :3, 3], Rotation.from_matrix(ego[:, :3, :3]).as_quat())
        rotation, translation = trajectory.at(query * 1e6)
    else:
        rotation = Slerp(source_times, Rotation.from_matrix(ego[:, :3, :3]))(query)
        translation = np.column_stack([np.interp(query, source_times, ego[:, axis, 3]) for axis in range(3)])
    result = np.broadcast_to(np.eye(4), (len(target), 4, 4)).copy()
    result[:, :3, :3], result[:, :3, 3] = rotation.as_matrix(), translation
    return result


def compare_ego_poses(reference_ego, candidate_ego, times, *, dataset: str) -> dict:
    """ADE / FDE of rear-axle positions in the corresponding initial ego frames."""
    times = np.asarray(times, float)
    if (
        times.ndim != 1
        or len(times) < 2
        or len(times) != len(reference_ego)
        or np.any(np.diff(times) <= 0)
        or abs(times[0]) > 1e-6
    ):
        raise ValueError("Compare the full shared trajectory from zero, at identical increasing times")
    policy = protocol(dataset)
    reference_local, candidate_local = comparison_poses(reference_ego, candidate_ego, dataset=dataset)
    error = displacement_errors(reference_local, candidate_local)
    delta = candidate_local[:, :3, 3] - reference_local[:, :3, 3]
    return {
        "xy": {"ade_m": error["ade_xy_m"], "fde_m": error["fde_xy_m"]},
        "xyz": {"ade_m": error["ade_m"], "fde_m": error["fde_m"]},
        "sample_count": len(times),
        "fde_time_seconds": float(times[-1]),
        "dataset": dataset,
        "frame_policy": policy["frame_policy"],
        "rotation_mae_deg": error["rotation_mae_deg"],
        "rotation_error_kind": "yaw" if policy["rotation_mode"] == "yaw_only" else "SO3",
        "error_xy_m_per_sample": np.linalg.norm(delta[:, :2], axis=1).tolist(),
    }
