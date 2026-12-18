"""Recorded front-left / front-right reference videos and side-camera calibration for FID/FVD.

``prepare_case(case, roots, case_dir)`` writes::

    <case_dir>/eval/sides/front_left.mp4     1280x720, 24 fps, 192 frames (8 s)
    <case_dir>/eval/sides/front_right.mp4
    <case_dir>/eval/sides/side_cameras.json  native side lenses, camera mounts, exposure times

from the public dataset downloads. It reproduces the side references used for the reported results:

* PhysicalAI-AV: ``camera_cross_left_120fov`` / ``camera_cross_right_120fov`` MP4s, trimmed exactly
  like the front clip (output-side seek, ``fps=24``, ``scale=1280:-2``); native f-theta lens kept.
  Exposure times come from each camera's ``timestamps.parquet``.
* NAVSIM (nuPlan images): ``CAM_L0`` / ``CAM_R0`` image chains from the nuPlan log database, starting
  at the side image of the first NAVSIM sample (relabelled to the clip start), held on
  microsecond timestamps onto 24 fps.
* nuScenes: ``CAM_FRONT_LEFT`` / ``CAM_FRONT_RIGHT`` samples + sweeps of the same scene; the image
  nearest the front start (within 120 ms) is relabelled to the start, then the same hold encode.

The front reference itself (``eval/reference.mp4``, the raw front clip that the agents saw or that
IT2C hides) is written by ``drivemirror data prepare``.
"""

from __future__ import annotations

import io
import json
import math
import pickle
import re
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path

import numpy as np

from drivemirror.common.cases import Case
from drivemirror.common.io import write_json, write_text
from drivemirror.common.layout import RawRoots, find_nuplan_db
from drivemirror.common.video import FPS, FRAMES, HEIGHT, WIDTH, ffmpeg_bin, probe

from .sides import SIDE_SCHEMA

CHANNELS = {
    "physicalai": {"front": "camera_front_wide_120fov", "front_left": "camera_cross_left_120fov",
                   "front_right": "camera_cross_right_120fov"},
    "navsim": {"front": "CAM_F0", "front_left": "CAM_L0", "front_right": "CAM_R0"},
    "nuscenes": {"front": "CAM_FRONT", "front_left": "CAM_FRONT_LEFT", "front_right": "CAM_FRONT_RIGHT"},
}
SIDE_VIEWS = ("front_left", "front_right")
CLIP_US = 8_000_000
PHYSICALAI_RAW_FPS = 30.0
HOLD_FILTER = "scale=1280:-2,fps=24:start_time=0:round=up,tpad=stop_mode=clone:stop_duration=1"


# ---------------------------------------------------------------- small helpers


def _field(case: Case, *names: str) -> str:
    for name in names:
        value = case.get(name)
        if value not in ("", None):
            return str(value)
    raise KeyError(f"{case.case_id}: scene list has no {' / '.join(names)} column")


def matrix(translation, rotation) -> np.ndarray:
    """4x4 from a translation and a 3x3 rotation or a [w, x, y, z] quaternion."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    rotation = np.asarray(rotation, float)
    result[:3, :3] = rotation if rotation.shape == (3, 3) else Rotation.from_quat(rotation[[1, 2, 3, 0]]).as_matrix()
    result[:3, 3] = translation
    return result


def sensor_transform(row) -> np.ndarray:
    """PhysicalAI sensor-to-rig matrix from a sensor_extrinsics row (qx, qy, qz, qw, x, y, z)."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    result[:3, :3] = Rotation.from_quat([row[k] for k in ("qx", "qy", "qz", "qw")]).as_matrix()
    result[:3, 3] = [row[k] for k in ("x", "y", "z")]
    return result


def _first_existing(candidates) -> Path | None:
    for path in candidates:
        if path is not None and Path(path).is_file():
            return Path(path)
    return None


def check_video(path: Path) -> dict:
    info = probe(path)
    if (info["width"], info["height"], info["frames"]) != (WIDTH, HEIGHT, FRAMES) or abs(info["fps"] - FPS) > 1e-6 \
            or abs(info["duration"] - 8) > 1e-3:
        raise ValueError(f"{path}: expected {WIDTH}x{HEIGHT}, {FPS} fps, {FRAMES} frames, 8 s; got {info}")
    return info


def trim(source: Path, target: Path, start: float) -> None:
    """Front/side clip of a PhysicalAI camera MP4 (decode-accurate output-side seek, CFR 24 fps)."""
    subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-i", str(source), "-ss", f"{start:.6f}", "-t", "8", "-an",
                    "-vf", f"setpts=PTS-STARTPTS,fps={FPS},scale={WIDTH}:-2", "-c:v", "libx264", "-threads", "2",
                    "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", str(target)],
                   check=True, capture_output=True)


def hold_encode(files: list[Path], display_us: list[int], start_us: int, target: Path, workdir: Path,
                *, input_threads: bool) -> None:
    """Zero-order hold of timestamped images onto exactly 192 frames at 24 fps."""
    lines = ["ffconcat version 1.0"]
    name = ""
    for i, path in enumerate(files):
        end = display_us[i + 1] if i + 1 < len(files) else start_us + CLIP_US
        name = str(Path(path).resolve()).replace("'", "'\\''")
        # option framerate: the image demuxer's default 1/25 s time base would drop frames.
        lines.extend([f"file '{name}'", "option framerate 1000000", f"duration {(end - display_us[i]) / 1e6:.8f}"])
    lines.extend([f"file '{name}'", "option framerate 1000000"])
    concat = workdir / f"{target.stem}.ffconcat"
    write_text(concat, "\n".join(lines) + "\n")
    # -xerror: an unreadable image otherwise ends the concat input early with exit code 0 (truncated clip)
    command = [ffmpeg_bin(), "-v", "error", "-xerror", "-nostdin", "-y"] + (["-threads", "1"] if input_threads else []) + [
        "-f", "concat", "-safe", "0", "-i", str(concat), "-vf", HOLD_FILTER, "-frames:v", str(FRAMES),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "2",
        "-movflags", "+faststart", str(target)]
    subprocess.run(command, check=True, capture_output=True)


def _hold_indices(display_us: list[int], start_us: int, *, rounded: bool) -> np.ndarray:
    """Index of the source image displayed at each of the 192 output frames."""
    stamps = np.asarray(display_us, dtype=np.int64) - start_us
    if rounded:  # nuScenes convention
        query = np.round(np.arange(FRAMES) * 1e6 / FPS).astype(np.int64)
    else:  # NAVSIM / nuPlan convention
        query = np.arange(FRAMES) / FPS * 1e6
    indices = np.searchsorted(stamps, query, side="right") - 1
    if (indices < 0).any():
        raise ValueError("a video frame precedes the first source image")
    return indices


# ---------------------------------------------------------------- PhysicalAI-AV


def _physicalai_chunk(case: Case, root: Path, clip: str) -> int:
    value = case.get("chunk")
    if value not in ("", None):
        return int(float(value))
    import pandas as pd

    index = pd.read_parquet(root / "clip_index.parquet")
    if "clip_id" in index.columns:
        index = index.set_index("clip_id")
    return int(index.loc[clip, "chunk"])


def _physicalai_camera_file(root: Path, channel: str, clip: str, suffix: str, chunk: int, workdir: Path) -> Path:
    member = f"{clip}.{channel}{suffix}"
    # extracted in place, or in one sub-folder (e.g. .../chunk_XXXX/), as in drivemirror.data.physicalai
    found = _first_existing([root / "camera" / channel / member, *sorted((root / "camera" / channel).glob(f"*/{member}"))])
    if found:
        return found
    archive = root / "camera" / channel / f"{channel}.chunk_{chunk:04d}.zip"
    if not archive.is_file():
        raise FileNotFoundError(f"neither {member} nor {archive} found under the PhysicalAI root")
    with zipfile.ZipFile(archive) as handle:
        names = [n for n in handle.namelist() if n.rsplit("/", 1)[-1] == member]
        if not names:
            raise FileNotFoundError(f"{member} is not in {archive.name}")
        target = workdir / member
        with handle.open(names[0]) as src, open(target, "wb") as dst:
            while block := src.read(1 << 20):
                dst.write(block)
    return target


def _physicalai_row(root: Path, kind: str, chunk: int, clip: str, sensor: str):
    import pandas as pd

    path = root / "calibration" / kind / f"{kind}.chunk_{chunk:04d}.parquet"
    table = pd.read_parquet(path)
    try:
        return table.loc[(clip, sensor)]
    except KeyError:
        column = "camera_name" if "camera_name" in table.columns else "sensor_name"
        rows = table[(table.clip_id == clip) & (table[column] == sensor)]
        if rows.empty:
            raise KeyError(f"{path.name}: no row for ({clip}, {sensor})") from None
        return rows.iloc[0]


def _timestamps(path: Path):
    import pandas as pd

    table = pd.read_parquet(path)
    if "frame_index" not in table.columns:
        table = table.reset_index()
    return table.set_index("frame_index")["timestamp"].sort_index()


def raw_frame(k: int, start_seconds: float) -> int:
    """30 Hz source frame shown by 24 fps output frame k (output-side -ss, then fps=24)."""
    return math.ceil(start_seconds * PHYSICALAI_RAW_FPS - 1e-9) + math.floor(k * PHYSICALAI_RAW_FPS / FPS + 1e-9)


def _prepare_physicalai(case: Case, roots: RawRoots, out: Path, workdir: Path) -> dict:
    root = roots.require("physicalai")
    clip = _field(case, "clip_uuid", "clip_id")
    start = float(_field(case, "start_s", "start_seconds"))
    chunk = _physicalai_chunk(case, root, clip)
    channels = CHANNELS["physicalai"]
    start_us = int(round(start * 1e6))
    frames = [raw_frame(k, start) for k in range(FRAMES)]

    def capture(channel: str) -> list[int]:
        table = _timestamps(_physicalai_camera_file(root, channel, clip, ".timestamps.parquet", chunk, workdir))
        return [int(v) - start_us for v in table.loc[frames].to_numpy(np.int64)]

    front = {"channel": channels["front"],
             "T_ego_from_camera_cv": sensor_transform(_physicalai_row(root, "sensor_extrinsics", chunk, clip,
                                                                      channels["front"])).tolist(),
             "capture_times_us": capture(channels["front"])}
    views = {}
    for view in SIDE_VIEWS:
        channel = channels[view]
        trim(_physicalai_camera_file(root, channel, clip, ".mp4", chunk, workdir), out / f"{view}.mp4", start)
        row = _physicalai_row(root, "camera_intrinsics", chunk, clip, channel)
        source = {"model": "ftheta", "width": int(row["width"]), "height": int(row["height"]),
                  "cx": float(row["cx"]), "cy": float(row["cy"]),
                  "fw_polynomial_ascending": [float(row[f"fw_poly_{i}"]) for i in range(5)],
                  "bw_polynomial_ascending": [float(row[f"bw_poly_{i}"]) for i in range(5)],
                  "camera_axes": "+X right, +Y down, +Z forward", "forward_input": "radians",
                  "forward_output": "native image pixels"}
        views[view] = {"channel": channel, "video": f"{view}.mp4", "source_camera": source,
                       "T_ego_from_camera_cv": sensor_transform(_physicalai_row(root, "sensor_extrinsics", chunk, clip,
                                                                                channel)).tolist(),
                       "capture_times_us": capture(channel)}
    return {"timing_method": "native sensor timestamps of the 30 Hz frames shown at each 24 fps output frame",
            "front": front, "views": views}


# ---------------------------------------------------------------- NAVSIM / nuPlan


def _camera_intrinsic(blob: bytes) -> np.ndarray:
    class IntrinsicLoader(pickle.Unpickler):
        def find_class(self, module, name):
            # nuPlan's CameraIntrinsic is a list subclass, serialised as three rows.
            if (module, name) == ("nuplan.database.common.data_types", "CameraIntrinsic"):
                return list
            raise pickle.UnpicklingError(f"unexpected intrinsic type: {module}.{name}")

    value = np.asarray(IntrinsicLoader(io.BytesIO(blob)).load(), dtype=float)
    if value.shape != (3, 3) or not np.isfinite(value).all():
        raise ValueError("invalid nuPlan camera intrinsic matrix")
    return value


def _image_row(db: sqlite3.Connection, token: str) -> dict:
    row = db.execute("SELECT token,next_token,prev_token,timestamp,filename_jpg,camera_token FROM image WHERE token=?",
                     (bytes.fromhex(token),)).fetchone()
    if row is None:
        raise ValueError(f"image token {token} not found in the nuPlan database")
    return {"image_token": row[0].hex(), "next_token": row[1].hex() if row[1] else None,
            "prev_token": row[2].hex() if row[2] else None, "timestamp_us": int(row[3]), "filename": row[4],
            "camera_token": row[5].hex()}


def _camera_window(db: sqlite3.Connection, anchor: str, camera_token: str, start: int, end: int) -> list[dict]:
    row = _image_row(db, anchor)
    for _ in range(10):
        if row["timestamp_us"] <= start - 150000 or not row["prev_token"]:
            break
        row = _image_row(db, row["prev_token"])
    rows, seen = [], set()
    while row["timestamp_us"] <= end + 200000:
        if row["image_token"] in seen or row["camera_token"] != camera_token:
            raise ValueError("invalid nuPlan image camera / linked-list identity")
        seen.add(row["image_token"])
        if rows and row["timestamp_us"] <= rows[-1]["timestamp_us"]:
            raise ValueError("nuPlan camera timestamps are not strictly increasing")
        rows.append(row)
        if not row["next_token"]:
            break
        row = _image_row(db, row["next_token"])
        if len(rows) > 500:
            raise ValueError("unexpectedly long camera frame chain for an eight-second clip")
    return rows


def _navsim_log(case: Case, roots: RawRoots, log: str) -> list[dict]:
    from drivemirror.data.navsim import find_log_pkl

    path = find_log_pkl(roots.require("navsim"), log, case.get("openscene_split") or "trainval")
    with open(path, "rb") as handle:
        return pickle.load(handle)  # trusted public dataset file (NAVSIM logs are pickles)


def _nuplan_images(case: Case, roots: RawRoots, log: str):
    """``filename -> path`` for nuPlan images ``<log>/<channel>/<token>.jpg`` (log folder located once)."""
    from drivemirror.data.navsim import NuPlanImages

    log_dir = NuPlanImages(roots.require("nuplan_sensor")).log_dir(case)

    def locate(filename: str) -> Path:
        relative = Path(filename)
        path = log_dir.joinpath(*relative.parts[1:]) if relative.parts[0] == log else log_dir / relative
        if not path.is_file():
            raise FileNotFoundError(f"nuPlan image {filename} not found under the sensor_blobs root")
        return path

    return locate


def _navsim_chain(db, cameras, frame0: dict, channel: str, start: int) -> list[dict]:
    camera = cameras[channel]
    np.testing.assert_allclose(camera["intrinsic"], frame0["cams"][channel]["cam_intrinsic"], atol=1e-6)
    anchor = Path(frame0["cams"][channel]["data_path"]).stem
    rows = _camera_window(db, anchor, camera["token"], start, start + CLIP_US)
    first = next(i for i, row in enumerate(rows) if row["image_token"] == anchor)
    chosen = [dict(row) for row in rows[first:] if row["timestamp_us"] < start + CLIP_US]
    if len(chosen) < 60 or abs(chosen[0]["timestamp_us"] - start) > 150000:
        raise ValueError(f"{channel}: insufficient high-rate images or initial anchor mismatch")
    if max(np.diff([row["timestamp_us"] for row in chosen]) / 1e6) > 0.3:
        raise ValueError(f"{channel}: nuPlan image stream has a gap above 0.3 s")
    for j, row in enumerate(chosen):  # the first image is shown from the clip start
        row["display_us"] = start if j == 0 else row["timestamp_us"]
    return chosen


def _prepare_navsim(case: Case, roots: RawRoots, out: Path, workdir: Path) -> dict:
    log = _field(case, "log_name", "clip_id")
    token = _field(case, "first_sample_token")
    start = int(_field(case, "start_timestamp_us"))
    frames = _navsim_log(case, roots, log)
    index = next((i for i, f in enumerate(frames) if f["token"] == token), None)
    if index is None:
        raise ValueError(f"{case.case_id}: sample {token} not found in {log}.pkl")
    frame0 = frames[index]
    if int(frame0["timestamp"]) != start:
        raise ValueError(f"{case.case_id}: first sample timestamp differs from the scene list")
    db = sqlite3.connect(f"file:{find_nuplan_db(roots, log)}?mode=ro", uri=True)
    try:
        cameras = {row[1]: {"token": row[0], "width": row[2], "height": row[3], "intrinsic": _camera_intrinsic(row[4])}
                   for row in db.execute("SELECT lower(hex(token)),channel,width,height,intrinsic FROM camera")}
        chains = {view: _navsim_chain(db, cameras, frame0, channel, start)
                  for view, channel in CHANNELS["navsim"].items()}
    finally:
        db.close()

    def mount(channel: str) -> list:
        cam = frame0["cams"][channel]
        value = np.asarray(frame0["lidar2ego"]) @ matrix(cam["sensor2lidar_translation"], cam["sensor2lidar_rotation"])
        return value.round(10).tolist()

    def capture(chain: list[dict]) -> list[int]:
        indices = _hold_indices([row["display_us"] for row in chain], start, rounded=False)
        return [chain[i]["timestamp_us"] - start for i in indices]

    channels = CHANNELS["navsim"]
    image = _nuplan_images(case, roots, log)
    front = {"channel": channels["front"], "T_ego_from_camera_cv": mount(channels["front"]),
             "capture_times_us": capture(chains["front"])}
    views = {}
    for view in SIDE_VIEWS:
        channel, chain = channels[view], chains[view]
        files = [image(row["filename"]) for row in chain]
        hold_encode(files, [row["display_us"] for row in chain], start, out / f"{view}.mp4", workdir, input_threads=True)
        camera = cameras[channel]
        k = np.diag([WIDTH / 1920, HEIGHT / 1080, 1.0]) @ np.asarray(frame0["cams"][channel]["cam_intrinsic"], float)
        source = {"model": "pinhole", "width": WIDTH, "height": HEIGHT, "fx": float(k[0, 0]), "fy": float(k[1, 1]),
                  "cx": float(k[0, 2]), "cy": float(k[1, 2]), "camera_axes": "+X right, +Y down, +Z forward"}
        if (camera["width"], camera["height"]) != (1920, 1080):
            raise ValueError(f"{channel}: unexpected nuPlan image size {camera['width']}x{camera['height']}")
        views[view] = {"channel": channel, "video": f"{view}.mp4", "source_camera": source,
                       "T_ego_from_camera_cv": mount(channel), "capture_times_us": capture(chain),
                       "source_images": len(chain)}
    return {"timing_method": "nuPlan image timestamps (exposure of the image held at each output frame)",
            "front": front, "views": views}


# ---------------------------------------------------------------- nuScenes

_OBJECT = re.compile(rb"\{[^{}]*\}")


def iter_json_rows(path: Path, key: str, values: set[str], chunk: int = 64 << 20):
    """Stream a flat JSON array of objects, yielding rows whose string field ``key`` is in ``values``.

    nuScenes' sample_data.json is >1 GB; this avoids loading it whole (rows have no nested objects).
    """
    field = re.compile(rb'"' + re.escape(key.encode()) + rb'"\s*:\s*"([^"]*)"')
    wanted = {v.encode() for v in values}
    with open(path, "rb") as handle:
        buffer = b""
        while True:
            block = handle.read(chunk)
            buffer += block
            last = 0
            for match in _OBJECT.finditer(buffer):
                last = match.end()
                found = field.search(match.group(0))
                if found and found.group(1) in wanted:
                    yield json.loads(match.group(0))
            buffer = buffer[last:]
            if not block:
                break


def _nuscenes_tables(root: Path) -> Path:
    for name in ("v1.0-trainval", "v1.0-mini"):
        if (root / name / "sample_data.json").is_file():
            return root / name
    raise FileNotFoundError("nuScenes metadata (v1.0-trainval/*.json) not found under the nuScenes root")


def _prepare_nuscenes(case: Case, roots: RawRoots, out: Path, workdir: Path) -> dict:
    root = roots.require("nuscenes")
    tables = _nuscenes_tables(root)
    scene = _field(case, "scene_token", "clip_id")
    t0 = int(_field(case, "start_timestamp_us"))
    load = lambda name: json.loads((tables / f"{name}.json").read_text())  # noqa: E731
    channel_of = {row["token"]: row["channel"] for row in load("sensor")}
    channels = CHANNELS["nuscenes"]
    calibration = {row["token"]: row for row in load("calibrated_sensor")
                   if channel_of[row["sensor_token"]] in channels.values()}
    sample_scene = {row["token"]: row["scene_token"] for row in load("sample")}
    rows: dict[str, list[dict]] = {channel: [] for channel in channels.values()}
    for row in iter_json_rows(tables / "sample_data.json", "calibrated_sensor_token", set(calibration)):
        cal = calibration.get(row["calibrated_sensor_token"])
        if cal is None or sample_scene.get(row["sample_token"]) != scene:
            continue
        if not t0 - 150000 <= row["timestamp"] <= t0 + 8200000:
            continue
        rows[channel_of[cal["sensor_token"]]].append(row)
    for values in rows.values():
        values.sort(key=lambda r: r["timestamp"])

    def mount(cal: dict) -> list:
        return matrix(cal["translation"], cal["rotation"]).round(10).tolist()

    front_rows = [r for r in rows[channels["front"]] if 0 <= r["timestamp"] - t0 < CLIP_US]
    if not front_rows or front_rows[0]["timestamp"] != t0:
        raise ValueError(f"{case.case_id}: CAM_FRONT image at the clip start not found")
    front_display = [r["timestamp"] for r in front_rows]
    front = {"channel": channels["front"],
             "T_ego_from_camera_cv": mount(calibration[front_rows[0]["calibrated_sensor_token"]]),
             "capture_times_us": [front_display[i] - t0 for i in _hold_indices(front_display, t0, rounded=True)]}
    views = {}
    for view in SIDE_VIEWS:
        channel = channels[view]
        window = rows[channel]
        if not window:
            raise ValueError(f"{case.case_id}: no {channel} images around the clip")
        nearest = min(range(len(window)), key=lambda i: abs(window[i]["timestamp"] - t0))
        if abs(window[nearest]["timestamp"] - t0) > 120000:
            raise ValueError(f"{case.case_id}: {channel} does not cover the front-view start")
        records = [r for r in window[nearest:] if r["timestamp"] < t0 + CLIP_US]
        display = [t0] + [r["timestamp"] for r in records[1:]]
        files = [root / r["filename"] for r in records]
        missing = [str(f) for f in files if not f.is_file()]
        if missing:
            raise FileNotFoundError(f"{len(missing)} nuScenes images missing, e.g. {missing[0]}")
        hold_encode(files, display, t0, out / f"{view}.mp4", workdir, input_threads=False)
        cal = calibration[window[0]["calibrated_sensor_token"]]
        width, height = window[0]["width"], window[0]["height"]
        k = np.diag([WIDTH / width, HEIGHT / height, 1.0]) @ np.asarray(cal["camera_intrinsic"], float)
        source = {"model": "pinhole", "width": WIDTH, "height": HEIGHT, "fx": float(k[0, 0]), "fy": float(k[1, 1]),
                  "cx": float(k[0, 2]), "cy": float(k[1, 2]), "camera_axes": "+X right, +Y down, +Z forward"}
        indices = _hold_indices(display, t0, rounded=True)
        views[view] = {"channel": channel, "video": f"{view}.mp4", "source_camera": source,
                       "T_ego_from_camera_cv": mount(cal),
                       "capture_times_us": [records[i]["timestamp"] - t0 for i in indices],
                       "source_images": len(records)}
    return {"timing_method": "nuScenes sample_data timestamps (exposure of the image held at each output frame)",
            "front": front, "views": views}


# ---------------------------------------------------------------- entry point

PREPARERS = {"physicalai": _prepare_physicalai, "navsim": _prepare_navsim, "nuscenes": _prepare_nuscenes}


def prepare_case(case: Case, roots: RawRoots, case_dir: Path) -> None:
    """Write ``<case_dir>/eval/sides/{front_left,front_right}.mp4`` and ``side_cameras.json``."""
    out = Path(case_dir) / "eval" / "sides"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sides.", dir=out) as tmp:
        result = PREPARERS[case.dataset](case, roots, out, Path(tmp))
    for view in SIDE_VIEWS:
        check_video(out / f"{view}.mp4")
        if len(result["views"][view]["capture_times_us"]) != FRAMES:
            raise ValueError(f"{case.case_id}/{view}: expected {FRAMES} capture times")
    write_json(out / "side_cameras.json", {
        "schema": SIDE_SCHEMA, "case_id": case.case_id, "task": case.task, "dataset": case.dataset,
        "units": "metres; capture times in microseconds relative to the clip start",
        "camera_axes": "+X right, +Y down, +Z forward (OpenCV); T_ego_from_camera_cv maps camera to ego",
        "native_timestamps": True, **result})
