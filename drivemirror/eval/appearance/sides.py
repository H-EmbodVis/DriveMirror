"""Native front-left / front-right renders of a submitted ``scene.blend`` (FID/FVD side views).

For every case the recorded side cameras (``DATA/<task>/<case>/eval/sides/side_cameras.json``)
are mounted on the agent's own front camera, so only the submitted camera motion enters the
render; the same rig is used for every agent. Settings used for the reported results:

* Cycles, 16 samples, the submission's own denoiser / colour management / materials;
* same width and frame rate as the delivered front ``render.mp4`` (1280x720, 24 fps);
* output frame ``k`` is rendered at ``t_k + (side exposure - front exposure)`` on the scene's
  own timeline (sub-frame accurate, held at the animation boundary);
* PNG frames are encoded with libx264 CRF 18, yuv420p.

Cycles is not bit-reproducible across GPUs, drivers and Blender versions; expect small
FID/FVD differences when re-rendering (use Blender 5.2.x).
"""

from __future__ import annotations

import hashlib
import math
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np

from drivemirror.common.io import portable_text, read_json, sha256_file, write_json
from drivemirror.common.video import ffmpeg_bin

from .fd import front_video_format, inspect_video
from .side_camera import blender_native_lens, rigid_matrix, scaled_camera

VERSION = "drivemirror-native-side-fd-v1"
SIDE_SCHEMA = "drivemirror-side-cameras/1"
PROBE = Path(__file__).with_name("side_probe.py")
CAMERA_MODULE = Path(__file__).with_name("side_camera.py")
VIEWS = ("front_left", "front_right")


@dataclass(frozen=True)
class SideConfig:
    width: int | None = None  # None: width of the delivered front render
    fps: float | None = None  # None: frame rate of the delivered front render
    device: str = "GPU"
    engine: str = "CYCLES"
    samples: int | None = 16
    duration_tolerance_seconds: float = 0.25
    compositor_device: str | None = None  # "CPU": run the scene's compositor on the CPU (headless EGL failures)

    def __post_init__(self) -> None:
        if ((self.width is not None and (self.width < 16 or self.width % 2))
                or (self.fps is not None and (not math.isfinite(self.fps) or self.fps <= 0))):
            raise ValueError("side width must be even and >= 16; fps must be positive")
        if self.device not in ("CPU", "GPU") or self.engine not in ("auto", "submission", "CYCLES"):
            raise ValueError("invalid side rendering device or engine")
        if self.samples is not None and self.samples < 1:
            raise ValueError("samples must be positive")
        if self.compositor_device not in (None, "CPU"):
            raise ValueError("compositor_device must be None or 'CPU'")


def blender_bin(value: str | None = None) -> str:
    return value or os.environ.get("BLENDER") or shutil.which("blender") or "blender"


def side_dir(data_case_dir: Path) -> Path:
    return Path(data_case_dir) / "eval" / "sides"


def load_side_cameras(data_case_dir: Path) -> dict:
    path = side_dir(data_case_dir) / "side_cameras.json"
    document = read_json(path)
    if document.get("schema") != SIDE_SCHEMA:
        raise ValueError(f"{path}: unexpected schema {document.get('schema')!r}")
    return document


def native_calibration(document: dict, view: str, width: int) -> dict:
    """Side camera scaled to ``width`` and its metre-valued mount relative to the front camera."""
    spec = document["views"][view]
    front = rigid_matrix(document["front"]["T_ego_from_camera_cv"], "front camera mount")
    side = rigid_matrix(spec["T_ego_from_camera_cv"], "side camera mount")
    camera = scaled_camera(spec["source_camera"], width)
    blender_native_lens(camera)  # fail before Blender starts if this lens cannot be represented
    return {"channel": spec["channel"], "camera": camera, "source_camera": spec["source_camera"],
            "front_from_side_cv": (np.linalg.inv(front) @ side).tolist()}


def capture_offsets(document: dict, view: str, times: np.ndarray, front_info, side_info) -> tuple[list[float], dict]:
    """Side exposure minus front exposure for the frames displayed at ``times``."""
    front_capture = np.asarray(document["front"]["capture_times_us"], dtype=np.int64)
    side_capture = np.asarray(document["views"][view]["capture_times_us"], dtype=np.int64)
    if len(front_capture) != len(front_info.timestamps) or len(side_capture) != len(side_info.timestamps):
        raise ValueError(f"{view}: capture-time tables do not match the reference videos' frame counts")
    front_indices = np.abs(front_info.timestamps[:, None] - times[None]).argmin(0)
    side_indices = np.abs(side_info.timestamps[:, None] - times[None]).argmin(0)
    deltas = (side_capture[side_indices] - front_capture[front_indices]) / 1e6
    maximum, spread = float(np.max(np.abs(deltas))), float(np.ptp(deltas))
    native = bool(document.get("native_timestamps", True))
    # Some recordings start the side camera on another clock phase (e.g. one PhysicalAI
    # case has a stable +280.6 ms left-camera offset). Keep verified, stable offsets.
    stable_recording_offset = native and maximum <= 0.5 and spread <= 0.05
    if not np.isfinite(deltas).all() or (maximum > 0.2 and not stable_recording_offset):
        raise ValueError(f"{view}: source cameras have an invalid or excessive exposure offset")
    timing = {"method": document.get("timing_method", ""), "max_abs_offset_ms": maximum * 1000,
              "front_video_frame_indices": front_indices.tolist(), "side_video_frame_indices": side_indices.tolist()}
    if maximum > 0.2:
        timing["verified_recording_start_offset"] = {"median_ms": float(np.median(deltas) * 1000),
                                                     "spread_ms": spread * 1000}
    return deltas.tolist(), timing


def implementation_hash() -> str:
    return hashlib.sha256(PROBE.read_bytes() + CAMERA_MODULE.read_bytes()).hexdigest()


def make_plan(data_case_dir: Path, sub_case_dir: Path, config: SideConfig = SideConfig(),
              views: tuple[str, ...] = VIEWS) -> dict:
    """Times, offsets and calibration for every side view of one submission."""
    data_case_dir, sub_case_dir = Path(data_case_dir), Path(sub_case_dir)
    scene, video = sub_case_dir / "scene.blend", sub_case_dir / "render.mp4"
    front_reference = data_case_dir / "eval" / "reference.mp4"
    for path in (scene, video, front_reference):
        if not path.is_file():
            raise FileNotFoundError(f"missing {path}")
    document = load_side_cameras(data_case_dir)
    front_info, candidate_info = inspect_video(front_reference), inspect_video(video)
    requested = config
    front_format = front_video_format(candidate_info)
    config = replace(config, width=config.width or front_format["width"], fps=config.fps or front_format["fps"])
    if abs(front_info.duration - candidate_info.duration) > config.duration_tolerance_seconds + 1e-6:
        raise ValueError("front reference/render durations differ; refusing to render side views over a truncated interval")
    common = {"version": VERSION, "case_id": document["case_id"], "scene_sha256": sha256_file(scene),
              "render_sha256": sha256_file(video), "config": asdict(config), "implementation": implementation_hash()}
    planned = {}
    for view in dict.fromkeys(views):
        calibration = native_calibration(document, view, config.width)
        if requested.width is None and calibration["camera"]["height"] != candidate_info.height:
            raise ValueError(f"{view}: native aspect ratio differs from the delivered front video; refusing to crop or stretch")
        reference = side_dir(data_case_dir) / f"{view}.mp4"
        info = inspect_video(reference)
        source = calibration["source_camera"]
        if abs(info.height / info.width - source["height"] / source["width"]) > 1 / info.width:
            raise ValueError(f"{view}: side reference has a crop or non-proportional resize")
        if abs(info.duration - front_info.duration) > config.duration_tolerance_seconds + 1e-6:
            raise ValueError(f"{view}: reference window duration differs from the front")
        end = min(front_info.duration, candidate_info.duration, info.duration)
        last = min(front_info.timestamps[-1], candidate_info.timestamps[-1], info.timestamps[-1], end)
        # ffprobe rounds PTS to microseconds (7.958333 for 191/24); keep that real final frame.
        times = np.arange(math.floor((last + 2e-6) * config.fps) + 1) / config.fps
        times = times[times < end]
        if len(times) < 2:
            raise ValueError(f"{view}: insufficient source video time coverage")
        offsets, timing = capture_offsets(document, view, times, front_info, info)
        spec = {**calibration, "capture_offsets_seconds": offsets, "timing": timing}
        key = {**common, "view": view, "reference_side_sha256": sha256_file(reference), "spec": spec,
               "times_seconds": times.tolist(), "evaluation_end_seconds": float(end)}
        planned[view] = {"key": key, "spec": spec, "times_seconds": times.tolist()}
    return {"version": VERSION, "case_id": document["case_id"], "config": asdict(config),
            "front_video_format": front_format, "views": planned}


def _cached(out_dir: Path, view: str, key: dict) -> dict | None:
    path = out_dir / f"{view}.json"
    if not path.is_file() or not (out_dir / f"{view}.mp4").is_file():
        return None
    try:
        record = read_json(path)
    except (ValueError, OSError):
        return None
    if record.get("key") != key or record.get("rgb") != "ok" or record.get("video_sha256") != sha256_file(out_dir / f"{view}.mp4"):
        return None
    return record


def run_probe(scene: Path, request: dict, workdir: Path, *, blender: str | None = None, threads: int = 8,
              timeout: float = 6 * 3600) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    request_path, output_path = workdir / "request.json", workdir / "probe.json"
    write_json(request_path, request)
    command = [blender_bin(blender), "--factory-startup", "-b", str(Path(scene).resolve()), "-t", str(int(threads)),
               "--python-exit-code", "2", "--python", str(PROBE), "--", str(request_path.resolve()),
               str(output_path.resolve())]
    with (workdir / "blender.log").open("w") as log:
        result = subprocess.run(command, cwd=workdir, stdout=log, stderr=subprocess.STDOUT, timeout=timeout,
                                check=False)
    if result.returncode or not output_path.is_file():
        raise RuntimeError(f"Blender side probe failed ({result.returncode})")
    return read_json(output_path)


def encode_frames(folder: Path, target: Path, fps: float) -> None:
    subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-framerate", str(fps), "-i", str(Path(folder) / "rgb_%04d.png"),
                    "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-threads", "2", str(target)],
                   check=True, capture_output=True, timeout=600)


def render_sides(plan: dict, sub_case_dir: Path, out_dir: Path, *, blender: str | None = None, threads: int = 8,
                 overwrite: bool = False, timeout: float = 6 * 3600, keep_frames: bool = False) -> dict:
    """Render the planned views into ``out_dir/{view}.mp4`` with ``out_dir/{view}.json`` metadata."""
    scene = Path(sub_case_dir) / "scene.blend"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "plan.json", plan)
    results, pending = {}, {}
    for view, value in plan["views"].items():
        cached = None if overwrite else _cached(out_dir, view, value["key"])
        if cached is None:
            pending[view] = value
        else:
            results[view] = {**cached, "cache": "hit"}
    groups: dict[tuple, dict] = {}
    for view, value in pending.items():  # views with different final frames render separately
        groups.setdefault(tuple(value["times_seconds"]), {})[view] = value
    for times, group in groups.items():
        work = out_dir / ".probe"
        if work.exists():
            shutil.rmtree(work)
        if any(value["key"]["scene_sha256"] != sha256_file(scene) for value in group.values()):
            raise RuntimeError("submitted scene changed after the side plan was prepared")
        request = {"version": VERSION, "times_seconds": list(times), "views": {v: p["spec"] for v, p in group.items()},
                   "out_dir": "frames", **plan["config"]}  # relative to the probe's working directory
        try:
            probe = run_probe(scene, request, work, blender=blender, threads=threads, timeout=timeout)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            message = portable_text(str(exc), OUTPUT=out_dir, SUBMISSION=sub_case_dir)
            if (work / "blender.log").is_file():  # the probe folder is removed below; keep its log
                shutil.copyfile(work / "blender.log", out_dir / "side_probe_blender.log")
                message += "; see side_probe_blender.log"
            probe = {"views": {v: {"rgb": "error", "rgb_error": message} for v in group}}
        for view, value in group.items():
            record = {"key": value["key"], "probe": {k: v for k, v in probe.items() if k != "views"},
                      **probe["views"][view]}
            if record["rgb"] == "ok":
                temporary = out_dir / f".{view}.part.mp4"
                try:
                    encode_frames(work / "frames" / view, temporary, plan["config"]["fps"])
                    if len(inspect_video(temporary).timestamps) != len(times):
                        raise RuntimeError("encoded side video lost rendered frames")
                    os.replace(temporary, out_dir / f"{view}.mp4")
                    record["video_sha256"] = sha256_file(out_dir / f"{view}.mp4")
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    record.update(rgb="error", rgb_error=portable_text(str(exc), OUTPUT=out_dir, SUBMISSION=sub_case_dir))
            write_json(out_dir / f"{view}.json", record)
            results[view] = {**record, "cache": "created"}
        if not keep_frames and work.exists():
            shutil.rmtree(work)
    status = "ok" if all(v.get("rgb") == "ok" for v in results.values()) else "partial"
    summary = {"version": VERSION, "case_id": plan["case_id"], "status": status,
               "views": {v: {"rgb": r.get("rgb"), "cache": r.get("cache"), "error": r.get("rgb_error"),
                             "seconds": r.get("seconds"), "render_device": r.get("render_device")}
                         for v, r in results.items()}}
    write_json(out_dir / "render.json", summary)
    return summary


def side_pair(data_case_dir: Path, render_dir: Path, view: str) -> dict:
    """Reference/candidate side videos for FD, read-only; a missing or failed render never falls back."""
    record_path = Path(render_dir) / f"{view}.json"
    if not record_path.is_file():
        raise ValueError(f"{view} side render missing; run `drivemirror eval appearance render-sides`")
    record = read_json(record_path)
    video = Path(render_dir) / f"{view}.mp4"
    if record.get("rgb") != "ok" or not video.is_file() or record.get("video_sha256") != sha256_file(video):
        raise ValueError(f"{view} side render failed or changed; rerun render-sides")
    key = record["key"]
    reference = side_dir(data_case_dir) / f"{view}.mp4"
    if sha256_file(reference) != key["reference_side_sha256"]:
        raise ValueError(f"{view}: side reference changed after rendering; rerun render-sides")
    camera = key["spec"]["camera"]
    return {"reference_video": reference, "render_video": video, "width": camera["width"], "height": camera["height"],
            "fps": key["config"]["fps"], "evaluation_end_seconds": key["evaluation_end_seconds"]}
