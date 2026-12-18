"""Rigid transforms, pose interpolation and raw LiDAR decoding shared by the geometry metrics.

These are faithful ports of the primitives used for the reported results:

* ``PoseTrajectory``: PhysicalAI-AV egomotion (quaternion SLERP + cubic-spline
  translation over clip-relative microseconds, no extrapolation; the official SDK default).
* ``PoseTrack``: 24 fps camera poses of NAVSIM / nuScenes cases (linear translation,
  SLERP rotation, held at the ends).
* ``lidar_to_camera``: per-return ego-motion compensation of a PhysicalAI LiDAR spin.
* ``decode_draco``: PhysicalAI Draco point clouds with per-return timestamps.
* ``read_pcd`` / ``read_sweep``: nuPlan MergedPointCloud PCD and nuScenes ``.pcd.bin``.
"""

from __future__ import annotations

import math

import numpy as np

# OpenCV camera axes (+X right, +Y down, +Z forward) <-> Blender camera axes (+X right, +Y up, -Z forward).
CV_FROM_BLENDER = np.diag([1.0, -1.0, -1.0, 1.0])
BLENDER_TO_CV = CV_FROM_BLENDER
# Columns are the OpenCV camera axes written in forward-left-up (ego) axes.
FLU_FROM_CV = np.array(
    [[0.0, 0.0, 1.0, 0.0], [-1.0, 0.0, 0.0, 0.0], [0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
)


def matrix(translation, rotation) -> np.ndarray:
    """4x4 from a translation and a 3x3 matrix or a (w, x, y, z) quaternion (nuScenes / OpenScene)."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    rotation = np.asarray(rotation, float)
    result[:3, :3] = (
        rotation if rotation.shape == (3, 3) else Rotation.from_quat(rotation[[1, 2, 3, 0]]).as_matrix()
    )
    result[:3, 3] = translation
    return result


def pose_wxyz(translation, quaternion_wxyz) -> np.ndarray:
    """4x4 from a translation and a (w, x, y, z) quaternion, as nuPlan ``ego_pose`` rows."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    w, x, y, z = quaternion_wxyz
    result[:3, :3] = Rotation.from_quat([x, y, z, w]).as_matrix()
    result[:3, 3] = translation
    return result


def sensor_transform(row) -> np.ndarray:
    """PhysicalAI sensor-to-rig matrix from a ``sensor_extrinsics`` row (qx, qy, qz, qw, x, y, z)."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    result[:3, :3] = Rotation.from_quat([row[k] for k in ("qx", "qy", "qz", "qw")]).as_matrix()
    result[:3, 3] = [row[k] for k in ("x", "y", "z")]
    return result


def initial_world(ego: np.ndarray) -> np.ndarray:
    """Yaw-only gauge of an initial ego pose: subtract its position, remove its heading about +Z."""
    from scipy.spatial.transform import Rotation

    yaw = math.atan2(ego[1, 0], ego[0, 0])
    local = np.eye(4)
    local[:3, :3] = Rotation.from_euler("z", -yaw).as_matrix()
    local[:3, 3] = -local[:3, :3] @ ego[:3, 3]
    return local


def rigid(value, name: str) -> np.ndarray:
    """Validate a metric 4x4 rigid transform."""
    out = np.asarray(value, dtype=np.float64)
    if (
        out.shape != (4, 4)
        or not np.isfinite(out).all()
        or not np.allclose(out[3], [0, 0, 0, 1], atol=1e-7)
        or not np.allclose(out[:3, :3].T @ out[:3, :3], np.eye(3), atol=1e-5)
        or not np.isclose(np.linalg.det(out[:3, :3]), 1.0, atol=1e-5)
    ):
        raise ValueError(f"{name} is not a rigid metre-coordinate transform")
    return out


class PoseTrajectory:
    """Rig-to-anchor poses: quaternion SLERP + cubic translation, no extrapolation (times in microseconds)."""

    def __init__(self, timestamp_us, translation, quaternion_xyzw):
        from scipy.interpolate import CubicSpline
        from scipy.spatial.transform import Rotation, Slerp

        self.times = np.asarray(timestamp_us, dtype=np.float64)
        if len(self.times) < 2 or not np.all(np.diff(self.times) > 0):
            raise ValueError("egomotion timestamps must be strictly increasing")
        relative = (self.times - self.times[0]) / 1e6
        self.rotation = Slerp(relative, Rotation.from_quat(quaternion_xyzw))
        self.translation = CubicSpline(relative, translation, extrapolate=False)

    @classmethod
    def from_dataframe(cls, frame) -> "PoseTrajectory":
        frame = frame.sort_values("timestamp")
        return cls(frame.timestamp, frame[["x", "y", "z"]], frame[["qx", "qy", "qz", "qw"]])

    def at(self, timestamp_us):
        times = np.asarray(timestamp_us, dtype=np.float64)
        if np.any(times < self.times[0]) or np.any(times > self.times[-1]):
            raise ValueError("sensor timestamp outside egomotion coverage")
        relative = (times - self.times[0]) / 1e6
        return self.rotation(relative), self.translation(relative)


class PoseTrack:
    """Poses sampled at fixed times; linear translation, SLERP rotation, held at the ends."""

    def __init__(self, times_seconds, matrices):
        from scipy.spatial.transform import Rotation, Slerp

        self.times = np.asarray(times_seconds, dtype=float)
        matrices = np.asarray(matrices, dtype=float)
        self.translation = matrices[:, :3, 3]
        self.slerp = Slerp(self.times, Rotation.from_matrix(matrices[:, :3, :3]))

    def at(self, seconds: float) -> np.ndarray:
        t = float(np.clip(seconds, self.times[0], self.times[-1]))
        out = np.eye(4)
        out[:3, :3] = self.slerp([t]).as_matrix()[0]
        out[:3, 3] = [np.interp(t, self.times, self.translation[:, i]) for i in range(3)]
        return out


def lidar_to_camera(xyz, timestamp_us, camera_timestamp_us, trajectory, rig_from_lidar, rig_from_camera):
    """X_C = T_RC^-1 T_AR(t_camera)^-1 T_AR(t_point) T_RL X_L (ego motion only; other actors are not deskewed)."""
    xyz = np.asarray(xyz, dtype=np.float64)
    point_rotation, point_translation = trajectory.at(timestamp_us)
    camera_rotation, camera_translation = trajectory.at(float(camera_timestamp_us))
    xyz_rig = xyz @ rig_from_lidar[:3, :3].T + rig_from_lidar[:3, 3]
    xyz_anchor = point_rotation.apply(xyz_rig) + point_translation
    xyz_camera_time_rig = camera_rotation.inv().apply(xyz_anchor - camera_translation)
    return (xyz_camera_time_rig - rig_from_camera[:3, 3]) @ rig_from_camera[:3, :3]


def decode_draco(encoded: bytes, reference_timestamp_us: int):
    """Raw XYZ and per-return timestamps from PhysicalAI's Draco colour fields (needs DracoPy)."""
    import DracoPy

    cloud = DracoPy.decode(encoded)
    colors = np.asarray(cloud.colors)
    if colors.ndim != 2 or colors.shape[1] < 3:
        raise ValueError("PhysicalAI Draco data lacks the per-return timestamp colour channels")
    code = colors[:, 1].astype(np.uint16) | (colors[:, 2].astype(np.uint16) << 8)
    # Official encoding spans [-105000, +105000] us across uint16's full range.
    delta_us = np.rint(code.astype(np.float64) / 65535.0 * 210000.0 - 105000.0).astype(np.int64)
    return np.asarray(cloud.points, dtype=np.float64), reference_timestamp_us + delta_us, colors[:, 0]


def read_pcd(data: bytes) -> np.ndarray:
    """x, y, z of a binary PCD v0.7 (nuPlan MergedPointCloud) as float64."""
    end = data.index(b"\n", data.index(b"DATA"))
    header: dict[str, list[str]] = {}
    for line in data[:end].decode("ascii").splitlines():
        if line and not line.startswith("#"):
            key, *values = line.split()
            header[key] = values
    if header["DATA"] != ["binary"]:
        raise ValueError(f"unsupported PCD data mode {header['DATA']}")
    kinds = {"F": "f", "U": "u", "I": "i"}
    dtype = np.dtype(
        [
            (name, f"<{kinds[kind]}{size}", (int(count),) if int(count) > 1 else ())
            for name, kind, size, count in zip(header["FIELDS"], header["TYPE"], header["SIZE"], header["COUNT"])
        ]
    )
    array = np.frombuffer(data, dtype=dtype, count=int(header["POINTS"][0]), offset=end + 1)
    return np.column_stack([array["x"], array["y"], array["z"]]).astype(np.float64)


def read_sweep(data: bytes, fmt: str) -> np.ndarray:
    if fmt == "nuscenes_bin":
        return np.frombuffer(data, dtype="<f4").reshape(-1, 5)[:, :3].astype(np.float64)
    if fmt == "nuplan_pcd":
        return read_pcd(data)
    raise ValueError(f"unknown sweep format {fmt}")
