"""nuScenes v1.0-trainval access and case preparation.

Expected layout under ``--nuscenes-root`` (official download, extracted)::

    v1.0-trainval/{scene,sample,sample_data,ego_pose,calibrated_sensor,sensor,log}.json
    samples/CAM_FRONT/*.jpg
    sweeps/CAM_FRONT/*.jpg

The front video uses every CAM_FRONT image (key frames and sweeps, 11-12 Hz) of the scene with
``0 <= t - t0 < 8 s``, where ``t0`` is the CAM_FRONT key-frame timestamp of ``first_sample_token``, held on the
24 fps grid by its microsecond timestamps. The large ``sample_data.json`` / ``ego_pose.json`` tables are streamed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Iterator

import numpy as np

from drivemirror.common.cases import Case

DENSE_WINDOW_US = 8_150_000


def iter_json_array(path: Path, chunk_size: int = 1 << 24) -> Iterator[dict]:
    """Stream the objects of a top-level JSON array without loading the whole file."""
    decoder = json.JSONDecoder()
    with open(path, encoding="utf-8") as handle:
        buffer = handle.read(chunk_size)
        position = buffer.index("[") + 1
        eof = False
        while True:
            while position < len(buffer) and buffer[position] in " \t\r\n,":
                position += 1
            if position < len(buffer) and buffer[position] == "]":
                return
            try:
                value, end = decoder.raw_decode(buffer, position)
            except json.JSONDecodeError:
                if eof:
                    raise
                more = handle.read(chunk_size)
                eof = not more
                buffer = buffer[position:] + more
                position = 0
                continue
            yield value
            position = end
            if len(buffer) - position < (1 << 20) and not eof:
                more = handle.read(chunk_size)
                eof = not more
                buffer = buffer[position:] + more
                position = 0


def _load(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class NuScenesIndex:
    """CAM_* sample_data, ego poses and calibrations of selected scenes (loaded once for many cases)."""

    def __init__(self, root: Path, scene_tokens: Iterable[str], channels: Iterable[str] = ("CAM_FRONT",)) -> None:
        self.root = Path(root)
        meta = self.root / "v1.0-trainval"
        if not (meta / "scene.json").is_file():
            raise FileNotFoundError(f"nuScenes metadata not found: {meta}/scene.json")
        wanted_scenes = set(scene_tokens)
        self.channels = tuple(channels)
        self.scenes = {s["token"]: s for s in _load(meta / "scene.json")}
        self.logs = {x["token"]: x for x in _load(meta / "log.json")}
        sample_scene = {s["token"]: s["scene_token"] for s in _load(meta / "sample.json")}
        sensors = {x["token"]: x["channel"] for x in _load(meta / "sensor.json")}
        self.calibrations = {x["token"]: x for x in _load(meta / "calibrated_sensor.json")
                             if sensors[x["sensor_token"]] in self.channels}
        self.calibration_channel = {t: sensors[c["sensor_token"]] for t, c in self.calibrations.items()}
        # (scene, channel) -> sample_data rows; key frames by (sample_token, channel)
        self.by_scene: dict[tuple[str, str], list[dict]] = {}
        self.keyframes: dict[tuple[str, str], dict] = {}
        poses_needed: set[str] = set()
        for row in iter_json_array(meta / "sample_data.json"):
            cal = row["calibrated_sensor_token"]
            if cal not in self.calibrations:
                continue
            scene = sample_scene.get(row["sample_token"])
            if scene not in wanted_scenes:
                continue
            channel = self.calibration_channel[cal]
            self.by_scene.setdefault((scene, channel), []).append(row)
            poses_needed.add(row["ego_pose_token"])
            if row["is_key_frame"]:
                self.keyframes[(row["sample_token"], channel)] = row
        self.poses = {row["token"]: row for row in iter_json_array(meta / "ego_pose.json") if row["token"] in poses_needed}

    def camera_frames(self, case: Case, channel: str = "CAM_FRONT") -> tuple[int, list[dict], dict]:
        """``(t0, dense frames with 4x4 poses, calibration of the first key frame)`` for one case."""
        from .calibration import quaternion_matrix

        scene = case.get("scene_token")
        first = self.keyframes.get((case.get("first_sample_token"), "CAM_FRONT"))
        if first is None:
            raise ValueError(f"{case.case_id}: CAM_FRONT key frame of sample {case.get('first_sample_token')} not found")
        t0 = int(first["timestamp"])
        if t0 != case.get_int("start_timestamp_us"):
            raise ValueError(f"{case.case_id}: CAM_FRONT key-frame timestamp {t0} != start_timestamp_us")
        rows = sorted((d for d in self.by_scene.get((scene, channel), []) if t0 <= d["timestamp"] <= t0 + DENSE_WINDOW_US),
                      key=lambda d: d["timestamp"])
        frames = []
        for d in rows:
            ego = self.poses[d["ego_pose_token"]]
            mount = self.calibrations[d["calibrated_sensor_token"]]
            ego_matrix = quaternion_matrix(ego["translation"], ego["rotation"])
            frames.append({**d, "camera_to_global_cv": ego_matrix @ quaternion_matrix(mount["translation"], mount["rotation"]),
                           "ego_to_global": ego_matrix})
        calibration = self.calibrations[first["calibrated_sensor_token"]] if channel == "CAM_FRONT" else \
            (self.calibrations[rows[0]["calibrated_sensor_token"]] if rows else {})
        return t0, frames, calibration


def video_records(t0: int, frames: list[dict]) -> list[dict]:
    """Front images shown in the 8 s clip (benchmark ``prepare_video``): ``0 <= t - t0 < 8 s``."""
    records = [{"filename": f["filename"], "timestamp": f["timestamp"]} for f in frames if 0 <= (f["timestamp"] - t0) / 1e6 < 8]
    if not records or (records[0]["timestamp"] - t0) / 1e6 > 0.05:
        raise ValueError("missing initial camera frame")
    return records


def write_concat(root: Path, t0: int, records: list[dict], concat: Path) -> Path:
    from .media import write_ffconcat

    files, durations = [], []
    for i, record in enumerate(records):
        path = Path(root) / record["filename"]
        if not path.is_file():
            raise FileNotFoundError(f"missing nuScenes image {path}")
        end = (records[i + 1]["timestamp"] - t0) / 1e6 if i + 1 < len(records) else 8
        files.append(path)
        durations.append(end - (record["timestamp"] - t0) / 1e6)
    return write_ffconcat(concat, files, durations)


def prepare_video(case: Case, index: NuScenesIndex, target: Path, work: Path) -> dict:
    from .media import hold_encode

    t0, front, _ = index.camera_frames(case)
    concat = write_concat(index.root, t0, video_records(t0, front), Path(work) / f"{case.case_id}_front.ffconcat")
    try:
        return hold_encode(concat, target)
    finally:
        concat.unlink(missing_ok=True)


def calibration(case: Case, index: NuScenesIndex) -> dict:
    from .calibration import calibration_document, pinhole_intrinsics, quaternion_matrix

    _, frames, cal = index.camera_frames(case)
    camera = pinhole_intrinsics(cal["camera_intrinsic"], frames[0]["width"], frames[0]["height"])
    return calibration_document(camera, quaternion_matrix(cal["translation"], cal["rotation"]).round(10), "nuscenes", case.task)


def ego_trajectory(case: Case, index: NuScenesIndex, calibration_doc: dict) -> dict:
    from .ego import camera_pose_trajectory, camera_trajectory_24hz, endpoint_bracket, initial_world

    t0, frames, _ = index.camera_frames(case)
    seconds = [(f["timestamp"] - t0) / 1e6 for f in frames]
    camera24 = camera_trajectory_24hz(seconds, [f["camera_to_global_cv"] for f in frames], frames[0]["ego_to_global"])
    indices = endpoint_bracket([f["timestamp"] for f in frames], t0)
    return camera_pose_trajectory(case.case_id, "nuscenes", camera24, calibration_doc["camera_to_ego"],
                                  initial_world(np.asarray(frames[0]["ego_to_global"])), [seconds[i] for i in indices],
                                  [frames[i]["camera_to_global_cv"] for i in indices], calibration_doc["ego_frame"])
