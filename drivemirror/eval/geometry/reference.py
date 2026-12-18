"""Evaluation references for geometry and ego-trajectory metrics, built from the public datasets.

``prepare_case(case, roots, case_dir)`` writes, for one benchmark scene:

* ``eval/lidar/reference.json`` + ``eval/lidar/points.npz``: the recorded LiDAR returns shown at the
  five scored reference-video frames (0, 2, 4, 6 s and the last frame; video frames 0, 48, 96, 144,
  191 at 24 fps), already transformed into the front camera (OpenCV axes, metres) at that frame's
  capture time, plus the camera model at 1280x720 and the LiDAR/camera mounts.
* ``eval/ego_poses.json``: the recorded rear-axle (ego) trajectory at the 192 video frame times.

The derivations reproduce the references of the reported results exactly (see docs/eval_geometry.md):

* PhysicalAI-AV: the complete ``lidar_top_360fov`` spin nearest the camera frame (Draco, per-return
  timestamps), fully covered by egomotion and within 50 ms (median per-return offset), ego-motion
  compensated per return into the original f-theta front camera. Video frame k shows raw camera frame
  ``ceil(30 * start - 1e-9) + floor(30 * k / 24 + 1e-9)``.
* NAVSIM: the nuPlan ``MergedPointCloud`` sweep (20 Hz, ego frame) nearest the CAM_F0 image shown at
  frame k (within 50 ms), with the ego box removed, placed in the world by the nuPlan ``ego_pose`` of
  the sweep and moved into the camera pose at the image capture time. Camera poses come from the 17
  OpenScene 2 Hz annotations (linear translation + SLERP to 24 fps). The scanner is a virtual LiDAR at
  the ego origin (rear axle); candidate self-geometry is excluded during the virtual scan.
* nuScenes: the ``LIDAR_TOP`` sweep nearest the CAM_FRONT image shown at frame k (within 50 ms), with
  the ego box removed, same transforms; camera poses from the dense CAM_FRONT ``ego_pose`` records.

Only public dataset files are read; nothing is downloaded here.
"""

from __future__ import annotations

import io
import json
import math
import pickle
import sqlite3
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.cases import Case
from drivemirror.common.io import read_json, write_json
from drivemirror.common.layout import RawRoots
from drivemirror.common.layout import find_nuplan_db as layout_find_nuplan_db

from .transforms import (
    CV_FROM_BLENDER,
    FLU_FROM_CV,
    PoseTrack,
    PoseTrajectory,
    decode_draco,
    initial_world,
    lidar_to_camera,
    matrix,
    pose_wxyz,
    read_sweep,
    rigid,
    sensor_transform,
)

LIDAR_SCHEMA = "drivemirror-lidar-reference/1"
EGO_SCHEMA = "drivemirror-ego-poses/1"
VIDEO_FPS = 24
VIDEO_FRAMES = 192
VIDEO_WIDTH, VIDEO_HEIGHT = 1280, 720
# Reference-video frames shown at 0, 2, 4, 6 s and at the last frame (7.958 s).
REFERENCE_FRAMES = (0, 48, 96, 144, 191)
MAX_POINT_DT_MS = 50.0
# Ego box (rear-axle frame, metres): returns from the recording vehicle itself (NAVSIM / nuScenes).
EGO_BOX = ((-1.5, 4.5), (-1.2, 1.2), (-0.5, 2.3))
LIDAR_WINDOW_MARGIN_US = 200_000
CLIP_US = 8_000_000

PHYSICALAI_CAMERA = "camera_front_wide_120fov"
PHYSICALAI_LIDAR = "lidar_top_360fov"
PHYSICALAI_RAW_FPS = 30.0
NAVSIM_EGO_EXCLUSION = {"mode": "navsim_ego_auto", "version": "navsim-ego-self-exclusion-v1"}

DATASET_POLICIES = {
    "physicalai": {"frame_policy": "physicalai_initial_ego_se3", "translation_interpolation": "cubic"},
    "navsim": {"frame_policy": "navsim_initial_ego_se2", "translation_interpolation": "linear"},
    "nuscenes": {"frame_policy": "nuscenes_initial_ego_se2", "translation_interpolation": "linear"},
}


class ReferenceUnavailable(RuntimeError):
    """A required public raw file is missing."""


@dataclass
class Reference:
    dataset: str
    camera: dict
    T_ego_from_camera_cv: np.ndarray
    T_ego_from_lidar: np.ndarray  # scanner mount; identity for the NAVSIM ego-origin scanner
    scanner: str
    frames: list[dict] = field(default_factory=list)  # {"video_frame", "points" | "reason", "meta"}
    ego_times: np.ndarray | None = None
    ego_world: np.ndarray | None = None  # T_world_from_ego (FLU axes), one per ego time
    ego_world_definition: str = ""
    ego_exclusion: dict | None = None
    source: dict = field(default_factory=dict)


# ----------------------------------------------------------------------------- case fields


def _field(case: Case, *names: str, required: bool = True) -> str:
    for name in names:
        value = case.get(name)
        if value not in ("", None):
            return str(value)
    if required:
        raise KeyError(f"{case.case_id}: scene list lacks {' / '.join(names)}")
    return ""


def _video_times() -> np.ndarray:
    return np.arange(VIDEO_FRAMES) / VIDEO_FPS


def _ego_from_camera_poses(camera_blender: np.ndarray, mount: np.ndarray) -> np.ndarray:
    """T_world_ego = T_world_camera_cv @ inv(T_ego_camera_cv), ego FLU axes (same operation order as the original evaluation code)."""
    camera_cv = np.asarray(camera_blender, float) @ CV_FROM_BLENDER
    return camera_cv @ np.linalg.inv(mount) @ FLU_FROM_CV @ FLU_FROM_CV.T


def _gauged_camera_trajectory(cameras: list[tuple[float, np.ndarray, np.ndarray]]):
    """(local gauge, 192 Blender camera poses in the gauge, rounded to 1e-10) from (seconds, ego, camera_cv) knots."""
    from scipy.spatial.transform import Rotation, Slerp

    local = initial_world(cameras[0][1])
    source_times = np.asarray([c[0] for c in cameras])
    source_poses = np.asarray([local @ c[2] @ CV_FROM_BLENDER for c in cameras])
    times = _video_times()
    query = np.clip(times, source_times[0], source_times[-1])
    out = np.broadcast_to(np.eye(4), (len(times), 4, 4)).copy()
    out[:, :3, :3] = Slerp(source_times, Rotation.from_matrix(source_poses[:, :3, :3]))(query).as_matrix()
    out[:, :3, 3] = np.column_stack([np.interp(query, source_times, source_poses[:, a, 3]) for a in range(3)])
    return local, out.round(10)


# ----------------------------------------------------------------------------- PhysicalAI-AV


def _row(frame, clip: str, sensor: str):
    try:
        return frame.loc[(clip, sensor)]
    except KeyError:
        frame = frame.reset_index()
        column = "camera_name" if "camera_name" in frame.columns else "sensor_name"
        rows = frame[(frame.clip_id == clip) & (frame[column] == sensor)]
        if not len(rows):
            raise KeyError(f"no calibration row for ({clip}, {sensor})") from None
        return rows.iloc[0]


def _physicalai_member(root: Path, directory: str, zip_name: str, member: str) -> bytes:
    """A per-clip file from the Hugging Face layout: an extracted copy or the chunk ZIP member."""
    # extracted in place, or in one sub-folder (e.g. .../chunk_XXXX/), as in drivemirror.data.physicalai
    for candidate in (root / directory / member, *sorted((root / directory).glob(f"*/{member}"))):
        if candidate.is_file():
            return candidate.read_bytes()
    archive = root / directory / zip_name
    if not archive.is_file():
        raise ReferenceUnavailable(f"missing PhysicalAI-AV file {directory}/{zip_name} (member {member})")
    with zipfile.ZipFile(archive) as handle:
        names = [n for n in handle.namelist() if n == member or n.endswith("/" + member)]
        if not names:
            raise ReferenceUnavailable(f"{archive.name} has no member {member}")
        return handle.read(names[0])


def _parquet(data: bytes):
    import pandas as pd

    return pd.read_parquet(io.BytesIO(data))


def scaled_ftheta(camera: dict, width: int) -> dict:
    """The same f-theta lens on an image scaled to ``width``: radii scale linearly, bw_i scales by s^-i."""
    scale = width / camera["width"]
    if abs(camera["height"] * scale - round(camera["height"] * scale)) > 1:
        raise ValueError("video is not a proportional resize of the calibrated image")
    return {
        "model": "ftheta",
        "width": round(camera["width"] * scale),
        "height": round(camera["height"] * scale),
        "cx": camera["cx"] * scale,
        "cy": camera["cy"] * scale,
        "fw_polynomial_ascending": [c * scale for c in camera["fw_polynomial_ascending"]],
        "bw_polynomial_ascending": [c / scale**i for i, c in enumerate(camera["bw_polynomial_ascending"])],
        "camera_axes": "+X right, +Y down, +Z forward",
        "forward_input": "radians",
        "forward_output": "native image pixels",
    }


class _PhysicalAILidar:
    """One clip's LiDAR spins, egomotion and front-camera timestamps (port of the original native sweep reader)."""

    def __init__(self, scans, egomotion, timestamps, rig_lidar, rig_camera):
        self.scans = scans
        self.trajectory = PoseTrajectory.from_dataframe(egomotion)
        if "frame_index" not in timestamps.columns:
            timestamps = timestamps.reset_index()
        self.timestamps = timestamps.set_index("frame_index")["timestamp"].sort_index()
        self.rig_lidar, self.rig_camera = rig_lidar, rig_camera
        self._decoded: dict[int, Any] = {}

    def _spin(self, position: int):
        if position not in self._decoded:
            row = self.scans.iloc[position]
            self._decoded[position] = decode_draco(row.draco_encoded_pointcloud, int(row.reference_timestamp))
        return self._decoded[position]

    def points(self, raw_index: int):
        if raw_index not in self.timestamps.index:
            raise ValueError(f"raw frame {raw_index} has no sensor timestamp")
        t_cam = int(self.timestamps.loc[raw_index])
        choices = []
        for position in np.argsort(np.abs(self.scans.reference_timestamp.to_numpy() - t_cam))[:3]:
            position = int(position)
            _, times, _ = self._spin(position)
            if not len(times) or times.min() < self.trajectory.times[0] or times.max() > self.trajectory.times[-1]:
                continue
            choices.append((float(np.median(np.abs(times - t_cam))), position))
        if not choices:
            raise ValueError("No neighbouring complete LiDAR sweep has ego-motion coverage")
        error, position = min(choices)
        if error > MAX_POINT_DT_MS * 1000:
            raise ValueError(f"Closest complete sweep is {error / 1000:.1f} ms from the camera frame")
        xyz, times, _ = self._spin(position)
        points = lidar_to_camera(xyz, times, t_cam, self.trajectory, self.rig_lidar, self.rig_camera)
        return points, {
            "raw_frame_index": int(raw_index),
            "camera_timestamp_us": t_cam,
            "spin_position": position,
            "spin_reference_timestamp_us": int(self.scans.iloc[position].reference_timestamp),
            "spin_median_abs_dt_ms": error / 1000,
            "point_dt_ms_min": float((times.min() - t_cam) / 1000),
            "point_dt_ms_max": float((times.max() - t_cam) / 1000),
            "complete_sweep": True,
            "ego_motion_compensated": True,
            "dynamic_object_motion_compensated": False,
        }


def physicalai_raw_frame(start_seconds: float, video_frame: int) -> int:
    """Raw 30 fps camera frame shown at 24 fps video frame k (ffmpeg output-side -ss + fps=24)."""
    return math.ceil(start_seconds * PHYSICALAI_RAW_FPS - 1e-9) + math.floor(
        video_frame * PHYSICALAI_RAW_FPS / VIDEO_FPS + 1e-9
    )


def _physicalai(case: Case, roots: RawRoots) -> Reference:
    import pandas as pd

    root = Path(roots.require("physicalai"))
    clip = _field(case, "clip_uuid", "clip_id")
    start = float(_field(case, "start_s", "start_seconds"))
    chunk_field = _field(case, "chunk", required=False)
    if chunk_field:
        chunk = int(float(chunk_field))
    else:
        index_path = root / "clip_index.parquet"
        if not index_path.is_file():
            raise ReferenceUnavailable("the scene list has no chunk and clip_index.parquet is missing")
        chunk = int(pd.read_parquet(index_path).loc[clip, "chunk"])
    suffix = f"chunk_{chunk:04d}"
    intrinsics = pd.read_parquet(root / "calibration/camera_intrinsics" / f"camera_intrinsics.{suffix}.parquet")
    extrinsics = pd.read_parquet(root / "calibration/sensor_extrinsics" / f"sensor_extrinsics.{suffix}.parquet")
    row = _row(intrinsics, clip, PHYSICALAI_CAMERA)
    native = {
        "width": int(row["width"]),
        "height": int(row["height"]),
        "cx": float(row["cx"]),
        "cy": float(row["cy"]),
        "fw_polynomial_ascending": [float(row[f"fw_poly_{i}"]) for i in range(5)],
        "bw_polynomial_ascending": [float(row[f"bw_poly_{i}"]) for i in range(5)],
    }
    camera = scaled_ftheta(native, VIDEO_WIDTH)
    if (camera["width"], camera["height"]) != (VIDEO_WIDTH, VIDEO_HEIGHT):
        raise ValueError(f"{case.case_id}: calibrated image does not scale to {VIDEO_WIDTH}x{VIDEO_HEIGHT}")
    rig_camera = rigid(sensor_transform(_row(extrinsics, clip, PHYSICALAI_CAMERA)), "T_ego_from_camera_cv")
    rig_lidar = rigid(sensor_transform(_row(extrinsics, clip, PHYSICALAI_LIDAR)), "T_ego_from_lidar")
    egomotion = _parquet(
        _physicalai_member(root, "labels/egomotion", f"egomotion.{suffix}.zip", f"{clip}.egomotion.parquet")
    )
    stamps = _parquet(
        _physicalai_member(
            root,
            f"camera/{PHYSICALAI_CAMERA}",
            f"{PHYSICALAI_CAMERA}.{suffix}.zip",
            f"{clip}.{PHYSICALAI_CAMERA}.timestamps.parquet",
        )
    )
    scans = _parquet(
        _physicalai_member(
            root,
            f"lidar/{PHYSICALAI_LIDAR}",
            f"{PHYSICALAI_LIDAR}.{suffix}.zip",
            f"{clip}.{PHYSICALAI_LIDAR}.parquet",
        )
    )
    lidar = _PhysicalAILidar(scans, egomotion, stamps, rig_lidar, rig_camera)
    reference = Reference(
        dataset="physicalai",
        camera=camera,
        T_ego_from_camera_cv=rig_camera,
        T_ego_from_lidar=rig_lidar,
        scanner="recorded lidar_top_360fov mount on the front camera",
        source={"clip_id": clip, "start_seconds": start, "chunk": chunk, "lidar_channel": PHYSICALAI_LIDAR},
    )
    for k in REFERENCE_FRAMES:
        raw = physicalai_raw_frame(start, k)
        try:
            points, meta = lidar.points(raw)
            reference.frames.append({"video_frame": k, "points": points, "meta": meta})
        except ValueError as exc:
            reference.frames.append({"video_frame": k, "reason": str(exc), "meta": {"raw_frame_index": raw}})
    # Recorded front-camera trajectory at start + k/24 (cubic translation + SLERP), yaw-only gauge of t0.
    times = _video_times()
    rotation, position = lidar.trajectory.at((start + times) * 1e6)
    rig = np.broadcast_to(np.eye(4), (len(times), 4, 4)).copy()
    rig[:, :3, :3], rig[:, :3, 3] = rotation.as_matrix(), position
    local = initial_world(rig[0])
    camera_blender = (local @ rig @ rig_camera @ CV_FROM_BLENDER).round(10)
    reference.ego_times = times
    reference.ego_world = _ego_from_camera_poses(camera_blender, rig_camera)
    reference.ego_world_definition = (
        "clip-start gauge: origin at the initial rig position, initial yaw removed about the gravity axis; "
        "roll, pitch and height retained"
    )
    return reference


# ----------------------------------------------------------------------------- NAVSIM (OpenScene + nuPlan)


def _find_openscene_log(roots: RawRoots, log: str) -> Path:
    root = Path(roots.require("navsim"))
    patterns = (f"navsim_logs/*/{log}.pkl", f"meta_datas/*/{log}.pkl", f"*/navsim_logs/*/{log}.pkl", f"{log}.pkl")
    for pattern in patterns:
        found = sorted(root.glob(pattern))
        if found:
            return found[0]
    raise ReferenceUnavailable(f"OpenScene/NAVSIM log {log}.pkl not found under the NAVSIM root (navsim_logs/<split>/)")


def find_nuplan_db(roots: RawRoots, log: str) -> Path:
    """nuPlan v1.1 log database (``--nuplan-db-root``, default: splits/ next to sensor_blobs/)."""
    try:
        return layout_find_nuplan_db(roots, log)
    except FileNotFoundError as exc:
        raise ReferenceUnavailable(str(exc)) from exc


def _nuplan_list(blob: bytes) -> list[float]:
    class Loader(pickle.Unpickler):
        def find_class(self, module, name):
            # nuPlan stores Translation / Rotation as pickled list subclasses.
            if module == "nuplan.database.common.data_types" and name in ("Translation", "Rotation"):
                return list
            raise pickle.UnpicklingError(f"unexpected type {module}.{name}")

    return [float(v) for v in Loader(io.BytesIO(blob)).load()]


@lru_cache(maxsize=16)
def _blob_dirs(sensor_root: str, log: str) -> tuple[str, ...]:
    """Directories that hold <log>/ in an extracted nuPlan sensor_blobs tree (split folders allowed).

    The three-level pattern is searched only when the shallower ones find nothing: in the public layout
    (``sensor_blobs/<log>/<channel>/``) it would list every image folder of the tree.
    """
    root = Path(sensor_root)
    found = [root] if (root / log).is_dir() else []
    for depth in ("*", "*/*", "*/*/*"):
        if depth == "*/*/*" and found:
            break
        found += [p.parent for p in root.glob(f"{depth}/{log}") if p.is_dir()]
    return tuple(str(p) for p in dict.fromkeys(found))


def _nuplan_blob(roots: RawRoots, log: str, filename: str) -> Path | None:
    sensor = Path(roots.require("nuplan_sensor"))
    relative = filename if filename.startswith(log + "/") else f"{log}/{Path(filename).name}"
    for base in _blob_dirs(str(sensor), log):
        path = Path(base) / relative
        if path.is_file():
            return path
    return None


def _capture_times_from_display(display_us: np.ndarray, capture_us: np.ndarray, start: int, navsim: bool):
    if navsim:
        stamps = (display_us - start).astype(np.int64)
        index = np.searchsorted(stamps, (np.arange(VIDEO_FRAMES) / VIDEO_FPS) * 1e6, side="right") - 1
    else:
        times = start + np.round(np.arange(VIDEO_FRAMES) * 1e6 / VIDEO_FPS).astype(np.int64)
        index = np.searchsorted(display_us, times, side="right") - 1
    if (index < 0).any():
        raise ValueError("a video frame precedes the first source image")
    return capture_us[index], index


class _AnnotatedLidar:
    """Sweeps with ego poses, seen from the front camera at each displayed image's capture time."""

    def __init__(self, sweeps, pointcloud_to_ego, fmt, camera_track: PoseTrack, start_us, capture_us, source_index):
        self.sweeps = sweeps  # [{"timestamp_us", "path", "T_source_world_from_ego", "name"}]
        self.sweep_times = np.array([s["timestamp_us"] for s in sweeps], dtype=np.int64)
        self.pointcloud_to_ego, self.format = pointcloud_to_ego, fmt
        self.track, self.start_us = camera_track, start_us
        self.capture_us, self.source_index = capture_us, source_index

    def points(self, k: int):
        t = int(self.capture_us[k])
        i = int(np.argmin(np.abs(self.sweep_times - t)))
        gap_ms = (int(self.sweep_times[i]) - t) / 1e3
        if abs(gap_ms) > MAX_POINT_DT_MS:
            raise ValueError(f"video frame {k}: nearest sweep is {gap_ms:.1f} ms from the image")
        sweep = self.sweeps[i]
        xyz = read_sweep(Path(sweep["path"]).read_bytes(), self.format)
        ego = xyz @ self.pointcloud_to_ego[:3, :3].T + self.pointcloud_to_ego[:3, 3]
        inside = np.ones(len(ego), dtype=bool)
        for axis, (low, high) in enumerate(EGO_BOX):
            inside &= (ego[:, axis] > low) & (ego[:, axis] < high)
        pose = np.asarray(sweep["T_source_world_from_ego"], dtype=float)
        world = ego[~inside] @ pose[:3, :3].T + pose[:3, 3]
        camera_pose = self.track.at((t - self.start_us) / 1e6)
        transform = np.linalg.inv(camera_pose)
        meta = {
            "video_frame": int(k),
            "source_frame": int(self.source_index[k]),
            "camera_timestamp_us": t,
            "sweep_timestamp_us": int(self.sweep_times[i]),
            "sweep_minus_image_ms": gap_ms,
            "sweep": sweep["name"],
            "ego_box_returns_dropped": int(inside.sum()),
            "T_source_world_from_camera_cv": camera_pose.tolist(),
            "T_source_world_from_ego_at_sweep": pose.tolist(),
        }
        return world @ transform[:3, :3].T + transform[:3, 3], meta


def _annotated_reference(
    dataset, cameras, start, mount_raw, capture_us, source_index, sweeps, pointcloud_to_ego, fmt, rig_lidar, scanner
) -> tuple[Reference, _AnnotatedLidar]:
    """Shared NAVSIM / nuScenes assembly: 24 fps camera track, mounts, ego trajectory and frames."""
    local, camera_blender = _gauged_camera_trajectory(cameras)
    world_to_source = np.linalg.inv(local)
    mount = mount_raw.round(10)
    track_poses = np.array([(world_to_source @ (m @ CV_FROM_BLENDER)).round(10) for m in camera_blender])
    track = PoseTrack(_video_times().tolist(), track_poses)
    lidar = _AnnotatedLidar(sweeps, pointcloud_to_ego, fmt, track, start, capture_us, source_index)
    reference = Reference(
        dataset=dataset,
        camera={},
        T_ego_from_camera_cv=rigid(mount, "T_ego_from_camera_cv"),
        T_ego_from_lidar=rigid(rig_lidar, "T_ego_from_lidar"),
        scanner=scanner,
    )
    for k in REFERENCE_FRAMES:
        try:
            points, meta = lidar.points(k)
            reference.frames.append({"video_frame": k, "points": points, "meta": meta})
        except ValueError as exc:
            reference.frames.append({"video_frame": k, "reason": str(exc), "meta": {}})
    source_from_world = world_to_source.round(10)
    reference.ego_times = _video_times()
    reference.ego_world = _ego_from_camera_poses(source_from_world @ camera_blender, mount)
    reference.ego_world_definition = "native dataset world (map / global frame of the recording)"
    return reference, lidar


def _pinhole(intrinsic, width: int, height: int) -> dict:
    intrinsic = np.asarray(intrinsic, float)
    scale = VIDEO_WIDTH / width
    output_height = round(height * scale / 2) * 2
    k = np.diag([scale, output_height / height, 1.0]) @ intrinsic
    return {
        "model": "pinhole",
        "width": VIDEO_WIDTH,
        "height": output_height,
        "fx": float(k[0, 0]),
        "fy": float(k[1, 1]),
        "cx": float(k[0, 2]),
        "cy": float(k[1, 2]),
    }


def _navsim(case: Case, roots: RawRoots) -> Reference:
    log = _field(case, "log_name", "clip_id", "log")
    first_token = _field(case, "first_sample_token")
    start = int(_field(case, "start_timestamp_us"))
    with _find_openscene_log(roots, log).open("rb") as handle:
        frames = pickle.load(handle)
    tokens = [f["token"] for f in frames]
    if first_token not in tokens:
        raise ValueError(f"{case.case_id}: sample {first_token} is not in {log}.pkl")
    first = tokens.index(first_token)
    selected = frames[first : first + 17]
    if len(selected) != 17 or int(selected[0]["timestamp"]) != start:
        raise ValueError(f"{case.case_id}: 17 OpenScene samples from {first_token} do not start at {start}")
    cameras = []
    for frame in selected:
        ego = np.asarray(frame["ego2global"], float)
        lidar_pose = ego @ np.asarray(frame["lidar2ego"], float)
        cam = frame["cams"]["CAM_F0"]
        cameras.append(
            ((frame["timestamp"] - start) / 1e6, ego, lidar_pose @ matrix(cam["sensor2lidar_translation"], cam["sensor2lidar_rotation"]))
        )
    cam0 = selected[0]["cams"]["CAM_F0"]
    mount = np.asarray(selected[0]["lidar2ego"]) @ matrix(cam0["sensor2lidar_translation"], cam0["sensor2lidar_rotation"])

    db_path = find_nuplan_db(roots, log)
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        channels = {row[1]: row[0] for row in db.execute("SELECT lower(hex(token)), channel FROM camera")}
        camera_token = channels["CAM_F0"]
        anchor = Path(cam0["data_path"]).stem
        images = []
        token = anchor
        while token:
            row = db.execute(
                "SELECT lower(hex(token)), lower(hex(next_token)), timestamp, lower(hex(camera_token)) FROM image WHERE token=?",
                (bytes.fromhex(token),),
            ).fetchone()
            if row is None:
                raise ValueError(f"nuPlan image {token} not found in {db_path.name}")
            if row[3] != camera_token:
                raise ValueError("nuPlan image chain left the CAM_F0 camera")
            if int(row[2]) >= start + CLIP_US:
                break
            if images and int(row[2]) <= images[-1]:
                raise ValueError("nuPlan camera timestamps are not strictly increasing")
            images.append(int(row[2]))
            token = row[1] or None
            if len(images) > 500:
                raise ValueError("unexpectedly long camera frame chain for an 8 s clip")
        if len(images) < 60 or abs(images[0] - start) > 150_000:
            raise ValueError(f"{case.case_id}: insufficient CAM_F0 images or initial anchor mismatch")
        lidars = list(db.execute("SELECT translation, rotation FROM lidar"))
        if len(lidars) != 1:
            raise ValueError(f"expected one nuPlan lidar, found {len(lidars)}")
        translation, rotation = lidars[0]
        pointcloud_to_ego = pose_wxyz(_nuplan_list(translation), _nuplan_list(rotation))
        low, high = start - LIDAR_WINDOW_MARGIN_US, start + CLIP_US + LIDAR_WINDOW_MARGIN_US
        rows = list(
            db.execute(
                "SELECT p.timestamp, p.filename, e.x, e.y, e.z, e.qw, e.qx, e.qy, e.qz "
                "FROM lidar_pc p JOIN ego_pose e ON e.token = p.ego_pose_token "
                "WHERE p.timestamp BETWEEN ? AND ? ORDER BY p.timestamp",
                (low, high),
            )
        )
    capture = np.asarray(images, dtype=np.int64)
    display = capture.copy()
    display[0] = start  # the first image is shown from the clip start
    capture_us, source_index = _capture_times_from_display(display, capture, start, navsim=True)
    sweeps, missing = [], 0
    for timestamp, filename, x, y, z, qw, qx, qy, qz in rows:
        path = _nuplan_blob(roots, log, filename)
        if path is None:
            missing += 1
            continue
        sweeps.append(
            {
                "timestamp_us": int(timestamp),
                "path": str(path),
                "name": Path(filename).name,
                "T_source_world_from_ego": pose_wxyz([x, y, z], [qw, qx, qy, qz]).tolist(),
            }
        )
    if len(sweeps) < 2:
        raise ReferenceUnavailable(f"{case.case_id}: MergedPointCloud sweeps of {log} not found under the nuPlan sensor root")
    reference, _ = _annotated_reference(
        "navsim",
        cameras,
        start,
        mount,
        capture_us,
        source_index,
        sweeps,
        pointcloud_to_ego,
        "nuplan_pcd",
        np.eye(4),
        "virtual scanner at the ego origin (rear axle) on the front camera; all merged nuPlan LiDARs",
    )
    reference.camera = _pinhole(cam0["cam_intrinsic"], 1920, 1080)
    reference.ego_exclusion = dict(NAVSIM_EGO_EXCLUSION)
    reference.source = {
        "log": log,
        "first_sample_token": first_token,
        "start_timestamp_us": start,
        "lidar_channel": "MergedPointCloud",
        "lidar_sweeps": len(sweeps),
        "lidar_sweeps_missing_locally": missing,
        "front_images": len(images),
    }
    return reference


# ----------------------------------------------------------------------------- nuScenes


def _load_json_table(path: Path):
    try:
        import ijson  # optional: streaming keeps memory low for sample_data.json
    except ImportError:
        with open(path, encoding="utf-8") as handle:
            yield from json.load(handle)
        return
    with open(path, "rb") as handle:
        yield from ijson.items(handle, "item", use_float=True)


@lru_cache(maxsize=2)
def _nuscenes_index(meta_dir: str) -> dict:
    """CAM_FRONT and LIDAR_TOP records of v1.0-trainval with their poses (parsed once per process)."""
    meta = Path(meta_dir)
    sensors = {x["token"]: x["channel"] for x in _load_json_table(meta / "sensor.json")}
    calibrations = {x["token"]: x for x in _load_json_table(meta / "calibrated_sensor.json")}
    channel_of = {token: sensors[c["sensor_token"]] for token, c in calibrations.items()}
    samples = {x["token"]: x["scene_token"] for x in _load_json_table(meta / "sample.json")}
    front, lidar, poses_needed = [], [], set()
    for record in _load_json_table(meta / "sample_data.json"):
        channel = channel_of.get(record["calibrated_sensor_token"])
        if channel == "CAM_FRONT":
            front.append(
                {k: record[k] for k in ("token", "sample_token", "ego_pose_token", "calibrated_sensor_token", "timestamp", "filename")}
            )
            poses_needed.add(record["ego_pose_token"])
        elif channel == "LIDAR_TOP":
            lidar.append([record["timestamp"], record["filename"], record["ego_pose_token"], record["calibrated_sensor_token"]])
            poses_needed.add(record["ego_pose_token"])
    poses = {
        p["token"]: (p["translation"], p["rotation"])
        for p in _load_json_table(meta / "ego_pose.json")
        if p["token"] in poses_needed
    }
    lidar.sort()
    return {
        "samples": samples,
        "calibrations": calibrations,
        "front": front,
        "lidar": lidar,
        "lidar_times": np.array([r[0] for r in lidar], dtype=np.int64),
        "poses": poses,
        "scenes": {x["token"]: x for x in _load_json_table(meta / "scene.json")},
        "logs": {x["token"]: x for x in _load_json_table(meta / "log.json")},
    }


def _nuscenes(case: Case, roots: RawRoots) -> Reference:
    root = Path(roots.require("nuscenes"))
    meta = root / "v1.0-trainval"
    if not (meta / "sample_data.json").is_file():
        raise ReferenceUnavailable(f"nuScenes metadata not found: {meta}/sample_data.json")
    scene_token = _field(case, "scene_token", "clip_id")
    start = int(_field(case, "start_timestamp_us"))
    index = _nuscenes_index(str(meta))
    scene = index["scenes"][scene_token]
    logfile = index["logs"][scene["log_token"]]["logfile"]
    dense = sorted(
        (
            d
            for d in index["front"]
            if index["samples"][d["sample_token"]] == scene_token and start <= d["timestamp"] <= start + 8.15e6
        ),
        key=lambda d: d["timestamp"],
    )
    if not dense or dense[0]["timestamp"] != start:
        raise ValueError(f"{case.case_id}: first CAM_FRONT frame of the window is not at {start}")
    calibration = index["calibrations"][dense[0]["calibrated_sensor_token"]]
    cameras = []
    for d in dense:
        ego = matrix(*index["poses"][d["ego_pose_token"]])
        mount_d = index["calibrations"][d["calibrated_sensor_token"]]
        cameras.append(((d["timestamp"] - start) / 1e6, ego, ego @ matrix(mount_d["translation"], mount_d["rotation"])))
    mount = matrix(calibration["translation"], calibration["rotation"])
    shown = np.array([d["timestamp"] for d in dense if 0 <= (d["timestamp"] - start) / 1e6 < 8], dtype=np.int64)
    capture_us, source_index = _capture_times_from_display(shown, shown, start, navsim=False)

    low, high = start - LIDAR_WINDOW_MARGIN_US, start + CLIP_US + LIDAR_WINDOW_MARGIN_US
    lo, hi = np.searchsorted(index["lidar_times"], [low, high + 1])
    chosen = [r for r in index["lidar"][lo:hi] if Path(r[1]).name.startswith(logfile + "__LIDAR_TOP__")]
    lidar_calibrations = [
        matrix(index["calibrations"][t]["translation"], index["calibrations"][t]["rotation"])
        for t in sorted({r[3] for r in chosen})
    ]
    if not lidar_calibrations or any(not np.allclose(c, lidar_calibrations[0], atol=1e-9) for c in lidar_calibrations):
        raise ValueError(f"{case.case_id}: LIDAR_TOP calibrations in the window differ or are missing")
    sweeps, missing = [], 0
    for timestamp, filename, pose_token, _ in chosen:
        path = root / filename
        if not path.is_file():
            missing += 1
            continue
        sweeps.append(
            {
                "timestamp_us": int(timestamp),
                "path": str(path),
                "name": Path(filename).name,
                "T_source_world_from_ego": matrix(*index["poses"][pose_token]).tolist(),
            }
        )
    if len(sweeps) < 2:
        raise ReferenceUnavailable(f"{case.case_id}: LIDAR_TOP sweeps not found under {root}")
    reference, _ = _annotated_reference(
        "nuscenes",
        cameras,
        start,
        mount,
        capture_us,
        source_index,
        sweeps,
        lidar_calibrations[0],
        "nuscenes_bin",
        lidar_calibrations[0],
        "recorded LIDAR_TOP mount on the front camera",
    )
    reference.camera = _pinhole(calibration["camera_intrinsic"], 1600, 900)
    reference.source = {
        "scene_token": scene_token,
        "scene_name": scene["name"],
        "log": logfile,
        "start_timestamp_us": start,
        "lidar_channel": "LIDAR_TOP",
        "lidar_sweeps": len(sweeps),
        "lidar_sweeps_missing_locally": missing,
        "front_images": int(len(shown)),
    }
    return reference


# ----------------------------------------------------------------------------- writing / reading


BUILDERS = {"physicalai": _physicalai, "navsim": _navsim, "nuscenes": _nuscenes}


def build_reference(case: Case, roots: RawRoots) -> Reference:
    if case.dataset not in BUILDERS:
        raise ValueError(f"{case.case_id}: unsupported dataset {case.dataset!r}")
    return BUILDERS[case.dataset](case, roots)


def _camera_document(camera: dict) -> dict:
    base = {"camera_axes": "+X right, +Y down, +Z forward"}
    if camera["model"] == "pinhole":
        base["pixel_coordinates"] = "source dataset pinhole convention, proportionally resized"
    return {**camera, **base}


def write_reference(reference: Reference, case: Case, case_dir: Path) -> None:
    """Write eval/lidar/{reference.json,points.npz} and eval/ego_poses.json."""
    eval_dir = Path(case_dir) / "eval"
    lidar_dir = eval_dir / "lidar"
    lidar_dir.mkdir(parents=True, exist_ok=True)
    arrays, frames = {}, []
    for frame in reference.frames:
        k = frame["video_frame"]
        record: dict[str, Any] = {"video_frame": k, "time_seconds": k / VIDEO_FPS}
        if "points" in frame:
            key = f"frame_{k:06d}"
            arrays[key] = np.asarray(frame["points"], dtype=np.float64)
            record.update(status="ok", points=key, point_count=int(len(arrays[key])))
        else:
            record.update(status="undefined", reason=frame["reason"])
        record["meta"] = frame["meta"]
        frames.append(record)
    temporary = lidar_dir / "points.part.npz"
    np.savez_compressed(temporary, **arrays)
    temporary.replace(lidar_dir / "points.npz")
    camera_from_lidar = np.linalg.inv(reference.T_ego_from_camera_cv) @ reference.T_ego_from_lidar
    write_json(
        lidar_dir / "reference.json",
        {
            "schema": LIDAR_SCHEMA,
            "task": case.task,
            "case_id": case.case_id,
            "dataset": reference.dataset,
            "units": "metres",
            "points_frame": "front camera (OpenCV axes: +X right, +Y down, +Z forward) at each frame's image capture time",
            "points_file": "points.npz",
            "video": {"width": VIDEO_WIDTH, "height": VIDEO_HEIGHT, "fps": VIDEO_FPS, "frames": VIDEO_FRAMES},
            "camera": _camera_document(reference.camera),
            "T_ego_from_camera_cv": reference.T_ego_from_camera_cv.tolist(),
            "T_ego_from_lidar": reference.T_ego_from_lidar.tolist(),
            "T_camera_cv_from_lidar": camera_from_lidar.tolist(),
            "scanner": reference.scanner,
            "ego_exclusion": reference.ego_exclusion,
            "max_point_dt_ms": MAX_POINT_DT_MS,
            "frames": frames,
            "source": reference.source,
        },
    )
    policy = DATASET_POLICIES[reference.dataset]
    write_json(
        eval_dir / "ego_poses.json",
        {
            "schema": EGO_SCHEMA,
            "task": case.task,
            "case_id": case.case_id,
            "dataset": reference.dataset,
            "units": "metres",
            "time_units": "seconds",
            "ego_frame": {"axes": "+X forward, +Y left, +Z up", "origin": "dataset ego origin (rear-axle reference point)"},
            "world": reference.ego_world_definition,
            "matrix_convention": "4x4 for column vectors, ego local to world",
            "frame_policy": policy["frame_policy"],
            "translation_interpolation": policy["translation_interpolation"],
            "rotation_interpolation": "slerp",
            "T_ego_from_camera_cv": reference.T_ego_from_camera_cv.tolist(),
            "times_seconds": reference.ego_times.tolist(),
            "T_world_from_ego": reference.ego_world.tolist(),
        },
    )


def prepare_case(case: Case, roots: RawRoots, case_dir: Path) -> None:
    """Build and write the geometry / ego references of one scene (raises on error)."""
    write_reference(build_reference(case, roots), case, Path(case_dir))


@dataclass
class LidarReference:
    """A prepared LiDAR reference pack, as consumed by the geometry evaluation."""

    document: dict
    points: dict[int, np.ndarray]

    @property
    def dataset(self) -> str:
        return self.document["dataset"]

    def frame(self, video_frame: int) -> dict | None:
        return next((f for f in self.document["frames"] if f["video_frame"] == video_frame), None)


def load_lidar_reference(case_dir: Path) -> LidarReference:
    lidar_dir = Path(case_dir) / "eval" / "lidar"
    path = lidar_dir / "reference.json"
    if not path.is_file():
        raise FileNotFoundError(f"missing LiDAR reference {path}; run `drivemirror data prepare --with-eval`")
    document = read_json(path)
    if document.get("schema") != LIDAR_SCHEMA:
        raise ValueError(f"{path}: unexpected schema {document.get('schema')!r}")
    points = {}
    with np.load(lidar_dir / document.get("points_file", "points.npz"), allow_pickle=False) as archive:
        for frame in document["frames"]:
            if frame.get("status") == "ok":
                points[frame["video_frame"]] = np.asarray(archive[frame["points"]], dtype=np.float64)
    return LidarReference(document, points)


def load_ego_poses(case_dir: Path) -> dict:
    path = Path(case_dir) / "eval" / "ego_poses.json"
    if not path.is_file():
        raise FileNotFoundError(f"missing ego poses {path}; run `drivemirror data prepare --with-eval`")
    document = read_json(path)
    if document.get("schema") != EGO_SCHEMA:
        raise ValueError(f"{path}: unexpected schema {document.get('schema')!r}")
    return document
