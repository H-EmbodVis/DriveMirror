"""NAVSIM (OpenScene logs) + nuPlan (dense camera images) access and case preparation.

Inputs (public layouts, see docs/data.md):

* ``--navsim-root``: NAVSIM dataset root with ``navsim_logs/trainval/<log_name>.pkl`` (OpenScene v1.1
  ``meta_datas/trainval`` renamed by the NAVSIM download scripts). ``meta_datas/trainval/`` and
  ``openscene-v1.1/meta_datas/trainval/`` are accepted too. The 2 Hz logs give the 17 annotated frames of the clip,
  the camera calibration and ego poses; the full log supplies the native frame after 8 s when needed.
* ``--nuplan-sensor-root``: nuPlan v1.1 ``sensor_blobs`` with ``<log_name>/CAM_F0/<token>.jpg`` (the content of the
  ``nuplan-v1.1_{train,val,mini}_camera_N.zip`` archives). The benchmark videos use the ~10 Hz nuPlan images,
  not the 2 Hz OpenScene images.
* Dense frame list: image tokens and nuPlan ``image.timestamp`` values of every frame are shipped in
  ``data/annotations/navsim_frames/<case_id>.json``. With ``--nuplan-db-root`` (``nuplan-v1.1/splits/*/<log>.db``,
  ``RawRoots.nuplan_db``) the list is re-derived from the nuPlan database and checked against the shipped one.
"""

from __future__ import annotations

import itertools
import pickle
import sqlite3
from functools import lru_cache
from pathlib import Path
import numpy as np

from drivemirror.common.cases import Case, repo_data_dir
from drivemirror.common.io import read_json

VIEWS = {"front": "CAM_F0", "front_left": "CAM_L0", "front_right": "CAM_R0"}
SOURCE_WIDTH, SOURCE_HEIGHT = 1920, 1080


# ---------------------------------------------------------------------------------------------------------------
# OpenScene / NAVSIM logs


def find_log_pkl(navsim_root: Path, log_name: str, split: str = "trainval") -> Path:
    root = Path(navsim_root)
    candidates = [root / sub / split / f"{log_name}.pkl" for sub in ("navsim_logs", "meta_datas", "openscene-v1.1/meta_datas")]
    candidates += [root / split / f"{log_name}.pkl", root / f"{log_name}.pkl"]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(f"OpenScene log {log_name}.pkl not found under {root} (expected navsim_logs/{split}/)")


@lru_cache(maxsize=8)
def load_log(path: str) -> list[dict]:
    with open(path, "rb") as handle:
        return pickle.load(handle)  # trusted public dataset file (NAVSIM logs are pickles)


def excerpt(frames: list[dict], case: Case) -> list[dict]:
    """The 17 annotated 2 Hz frames of the clip, starting at ``first_sample_token``."""
    tokens = [f["token"] for f in frames]
    first = case.get("first_sample_token")
    if first not in tokens:
        raise ValueError(f"{case.case_id}: sample {first} not in log {case.get('log_name')}")
    start = tokens.index(first)
    selected = frames[start:start + 17]
    if len(selected) != 17 or selected[-1]["token"] != case.get("last_sample_token"):
        raise ValueError(f"{case.case_id}: 17-frame excerpt does not end at {case.get('last_sample_token')}")
    if int(selected[0]["timestamp"]) != case.get_int("start_timestamp_us"):
        raise ValueError(f"{case.case_id}: first sample timestamp differs from start_timestamp_us")
    return selected


def case_log(case: Case, navsim_root: Path) -> tuple[list[dict], list[dict]]:
    frames = load_log(str(find_log_pkl(navsim_root, case.get("log_name"), case.get("openscene_split") or "trainval")))
    return frames, excerpt(frames, case)


def mount_matrix(frame: dict, channel: str = "CAM_F0") -> np.ndarray:
    """OpenCV camera to ego: ``lidar2ego @ [sensor2lidar_rotation | sensor2lidar_translation]``."""
    from .calibration import quaternion_matrix

    cam = frame["cams"][channel]
    return np.asarray(frame["lidar2ego"]) @ quaternion_matrix(cam["sensor2lidar_translation"], cam["sensor2lidar_rotation"])


# ---------------------------------------------------------------------------------------------------------------
# Dense nuPlan frames


def shipped_frames(case_id: str) -> dict:
    path = repo_data_dir() / "annotations" / "navsim_frames" / f"{case_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"missing frame list {path}")
    return read_json(path)


def frames_from_db(db_path: Path, log_excerpt: list[dict], start_us: int, channel: str) -> list[dict]:
    """Re-derive the dense image list of one camera from the nuPlan log database (benchmark ``index_case``).

    Starts at the image of the first annotated frame, follows ``next_token`` and keeps images with
    ``timestamp < start + 8 s``. Returns ``[{"image_token", "timestamp_us"}]``.
    """
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        cameras = {row[1]: row[0] for row in db.execute("SELECT token, channel FROM camera")}
        camera_token = cameras[channel]

        def row(token: bytes):
            found = db.execute("SELECT token, next_token, prev_token, timestamp, camera_token FROM image WHERE token=?",
                               (token,)).fetchone()
            if found is None:
                raise ValueError(f"image {token.hex()} not in {db_path}")
            return found

        anchor = bytes.fromhex(Path(log_excerpt[0]["cams"][channel]["data_path"]).stem)
        current = row(anchor)
        chosen: list[dict] = []
        end = start_us + 8_000_000
        while True:
            if current[4] != camera_token:
                raise ValueError("nuPlan image chain switched camera")
            if int(current[3]) >= end:
                break
            if chosen and int(current[3]) <= chosen[-1]["timestamp_us"]:
                raise ValueError("nuPlan camera timestamps are not strictly increasing")
            chosen.append({"image_token": current[0].hex(), "timestamp_us": int(current[3])})
            if not current[1] or len(chosen) > 500:
                break
            current = row(current[1])
    if len(chosen) < 60 or abs(chosen[0]["timestamp_us"] - start_us) > 150_000:
        raise ValueError("insufficient dense nuPlan images or initial image mismatch")
    if max(np.diff([c["timestamp_us"] for c in chosen])) > 300_000:
        raise ValueError("nuPlan image stream has a gap above 0.3 s")
    return chosen


def view_frames(case: Case, view: str = "front", db_path: Path | None = None,
                log_excerpt: list[dict] | None = None) -> list[dict]:
    """Dense frames of one view: ``[{"image_token", "timestamp_us", "display_us"}]`` (first shown from the clip start)."""
    start = case.get_int("start_timestamp_us")
    shipped = shipped_frames(case.case_id)["views"][view]
    frames = [{"image_token": t, "timestamp_us": int(s)} for t, s in zip(shipped["image_tokens"], shipped["timestamps_us"])]
    if db_path is not None:
        if log_excerpt is None:
            raise ValueError("log_excerpt is needed to re-derive frames from the nuPlan database")
        derived = frames_from_db(db_path, log_excerpt, start, VIEWS[view])
        if derived != frames:
            raise ValueError(f"{case.case_id}/{view}: nuPlan database frames differ from the shipped frame list")
    for i, frame in enumerate(frames):
        frame["display_us"] = start if i == 0 else frame["timestamp_us"]
    return frames


class NuPlanImages:
    """Locate ``<log>/<channel>/<token>.jpg`` under a nuPlan ``sensor_blobs`` root (a few common nestings)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        if not self.root.is_dir():
            raise FileNotFoundError(f"nuPlan sensor root not found: {self.root}")
        self._prefix: dict[str, Path] = {}

    def log_dir(self, case: Case) -> Path:
        log = case.get("log_name")
        if log in self._prefix:
            return self._prefix[log]
        zip_name, split = case.get("nuplan_camera_zip"), case.get("nuplan_blob_set")
        fixed = [self.root / log, self.root / "sensor_blobs" / log, self.root / "nuplan-v1.1" / "sensor_blobs" / log]
        if zip_name:
            fixed += [self.root / zip_name / log, self.root / f"{split}_set" / "nuplan-v1" / zip_name / log,
                      self.root / split / zip_name / log]
        # the glob fallbacks are evaluated lazily: listing a full sensor_blobs tree is slow
        candidates = itertools.chain(fixed, self.root.glob(f"*/{log}"), self.root.glob(f"*/*/*/{log}"))
        for path in candidates:
            if (path / "CAM_F0").is_dir():
                self._prefix[log] = path
                return path
        raise FileNotFoundError(f"nuPlan images of log {log} not found under {self.root} "
                                f"(expected <root>/{log}/CAM_F0/*.jpg from {zip_name}.zip)")

    def path(self, case: Case, channel: str, token: str) -> Path:
        path = self.log_dir(case) / channel / f"{token}.jpg"
        if not path.is_file():
            raise FileNotFoundError(f"missing nuPlan image {path}")
        return path


# ---------------------------------------------------------------------------------------------------------------
# Case preparation


def write_concat(case: Case, images: NuPlanImages, frames: list[dict], channel: str, concat: Path) -> Path:
    from .media import write_ffconcat

    end_us = case.get_int("start_timestamp_us") + 8_000_000
    files = [images.path(case, channel, f["image_token"]) for f in frames]
    durations = [((frames[i + 1]["display_us"] if i + 1 < len(frames) else end_us) - f["display_us"]) / 1e6
                 for i, f in enumerate(frames)]
    return write_ffconcat(concat, files, durations)


def prepare_video(case: Case, images: NuPlanImages, target: Path, work: Path, view: str = "front",
                  db_path: Path | None = None, log_excerpt: list[dict] | None = None) -> dict:
    from .media import hold_encode

    frames = view_frames(case, view, db_path, log_excerpt)
    concat = write_concat(case, images, frames, VIEWS[view], Path(work) / f"{case.case_id}_{view}.ffconcat")
    try:
        return hold_encode(concat, target, input_threads_1=True)
    finally:
        concat.unlink(missing_ok=True)


def calibration(case: Case, log_excerpt: list[dict]) -> dict:
    from .calibration import calibration_document, pinhole_intrinsics

    first = log_excerpt[0]
    camera = pinhole_intrinsics(first["cams"]["CAM_F0"]["cam_intrinsic"], SOURCE_WIDTH, SOURCE_HEIGHT)
    return calibration_document(camera, mount_matrix(first).round(10), "navsim", case.task)


def ego_trajectory(case: Case, log_frames: list[dict], log_excerpt: list[dict], calibration_doc: dict) -> dict:
    from .calibration import quaternion_matrix
    from .ego import camera_pose_trajectory, camera_trajectory_24hz, endpoint_bracket, initial_world

    t0 = case.get_int("start_timestamp_us")
    seconds, cameras = [], []
    for frame in log_excerpt:
        lidar = np.asarray(frame["ego2global"], float) @ np.asarray(frame["lidar2ego"], float)
        cam = frame["cams"]["CAM_F0"]
        cameras.append(lidar @ quaternion_matrix(cam["sensor2lidar_translation"], cam["sensor2lidar_rotation"]))
        seconds.append((frame["timestamp"] - t0) / 1e6)
    ego0 = np.asarray(log_excerpt[0]["ego2global"], float)
    camera24 = camera_trajectory_24hz(seconds, cameras, ego0)
    stamps = [int(f["timestamp"]) for f in log_frames]
    indices = endpoint_bracket(stamps, t0)
    end_cameras = [np.asarray(log_frames[i]["ego2global"]) @ _navsim_mount(log_frames[i]) for i in indices]
    end_seconds = [(stamps[i] - t0) / 1e6 for i in indices]
    return camera_pose_trajectory(case.case_id, "navsim", camera24, calibration_doc["camera_to_ego"], initial_world(ego0),
                                  end_seconds, end_cameras, calibration_doc["ego_frame"])


def _navsim_mount(frame: dict) -> np.ndarray:
    # Same matrix as mount_matrix(); kept separate to preserve the benchmark's evaluation order bit for bit.
    camera = frame["cams"]["CAM_F0"]
    mount = np.eye(4)
    mount[:3, :3] = camera["sensor2lidar_rotation"]
    mount[:3, 3] = camera["sensor2lidar_translation"]
    return np.asarray(frame["lidar2ego"]) @ mount


def needs_next_log_frame(case: Case, log_excerpt: list[dict]) -> bool:
    """True when the 17-frame excerpt ends before 8 s, so the 8.0 s ego pose needs the following log frame."""
    return int(log_excerpt[-1]["timestamp"]) < case.get_int("start_timestamp_us") + 8_000_000
