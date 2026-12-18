"""Stage a generation workspace exactly as the agents of the reported runs received it.

    workspace/
      prompt.md             the complete prompt (drivemirror.generation.prompt)
      task.json             track, input condition, render settings, Blender command
      check_submission.py   the format-only checker (drivemirror.generation.checker)
      input/                V2C: reference.mp4, camera_calibration.json
                            IT2C: first_frame.png, description.md, camera_calibration.json, ego_trajectory.json
      output/               empty; the agent writes its six deliverables here

The inputs are copied byte for byte from a prepared data root (``drivemirror data prepare``). This is a port of the
task builder of the reported runs for the unified prompt protocol, without run bookkeeping.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.io import write_json, write_text
from drivemirror.generation.prompt import (
    CONTAINER_BLENDER,
    RENDER,
    build_prompt,
    check_task,
    input_dir_for,
    prompt_case,
)

CHECKER = Path(__file__).with_name("checker.py")
INPUT_FILES = {
    "v2c": ("reference.mp4", "camera_calibration.json"),
    "it2c": ("first_frame.png", "description.md", "camera_calibration.json", "ego_trajectory.json"),
}
# task.json names the track after the public task id: "v2c" or "it2c".
TRACK = {"v2c": "v2c", "it2c": "it2c"}
INPUT_CONDITIONS = {
    ("v2c", True): "raw_fisheye_video_plus_camera_calibration",
    ("v2c", False): "native_perspective_video_plus_camera_calibration",
    ("it2c", True): "first_frame_text_plus_camera_calibration_and_ego_trajectory",
    ("it2c", False): "first_frame_text_plus_camera_calibration_and_ego_trajectory",
}
CALIBRATION_VERSIONS = ("drivemirror-camera-calibration/1",)
EGO_TRAJECTORY_VERSIONS = ("drivemirror-ego-trajectory/1",)
EGO_INPUT_RATE_HZ = 2
WORKSPACE_ENTRIES = {"input", "output", "prompt.md", "task.json", "check_submission.py"}
BUDGET_WORDS = re.compile(r"\bbudget|\bdeadline|wall-clock|\bminutes? of\b|\btime is left\b", re.IGNORECASE)
CLOCK_KEYS = ("budget_seconds", "started", "deadline")


def task_json(task: str, fisheye: bool, render: dict | None = None) -> dict[str, Any]:
    """The ``task.json`` of a staged workspace (key order as in the reported runs)."""
    data: dict[str, Any] = {
        "track": TRACK[task],
        "input_condition": INPUT_CONDITIONS[(task, fisheye)],
        "render": dict(render or RENDER),
        "blender": CONTAINER_BLENDER,
    }
    if task == "it2c":
        data["first_frame"] = "input/first_frame.png"
        data["ego_trajectory"] = "input/ego_trajectory.json"
    return data


def validate_calibration(calibration: dict, render: dict, where: str) -> None:
    if calibration.get("version") not in CALIBRATION_VERSIONS:
        raise ValueError(f"{where}: version must be one of {CALIBRATION_VERSIONS}")
    camera = calibration.get("camera") or {}
    if camera.get("model") not in ("ftheta", "pinhole"):
        raise ValueError(f"{where}: camera.model must be ftheta or pinhole")
    if (camera.get("width"), camera.get("height")) != (render["width"], render["height"]):
        raise ValueError(f"{where}: intrinsics are for {camera.get('width')}x{camera.get('height')}, "
                         f"the render is {render['width']}x{render['height']}")
    matrix = np.asarray(calibration.get("camera_to_ego"), dtype=float)
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all() or not np.allclose(matrix[3], [0, 0, 0, 1]):
        raise ValueError(f"{where}: camera_to_ego must be a homogeneous 4x4 matrix")


def validate_ego_trajectory(document: dict, case_id: str, calibration: dict, render: dict, where: str) -> None:
    """Identity, ego frame, rigid poses and coverage of the 2 Hz IT2C ego input (no sample is changed)."""
    if document.get("version") not in EGO_TRAJECTORY_VERSIONS:
        raise ValueError(f"{where}: version must be one of {EGO_TRAJECTORY_VERSIONS}")
    if document.get("case_id") != case_id:
        raise ValueError(f"{where}: belongs to case {document.get('case_id')!r}, not {case_id!r}")
    if document.get("units") != "metres" or document.get("time_units") != "seconds":
        raise ValueError(f"{where}: must use metres and seconds")
    if document.get("ego_frame") != calibration.get("ego_frame"):
        raise ValueError(f"{where}: ego axes/origin must match camera_calibration.json")
    times = np.asarray(document.get("times_seconds"), dtype=float)
    poses = np.asarray(document.get("ego_matrix_world"), dtype=float)
    if times.ndim != 1 or len(times) < 2 or poses.shape != (len(times), 4, 4):
        raise ValueError(f"{where}: needs one 4x4 ego_matrix_world per timestamp")
    if not np.isfinite(times).all() or not np.isfinite(poses).all() or not (np.diff(times) > 0).all():
        raise ValueError(f"{where}: needs finite poses and strictly increasing timestamps")
    rotation = poses[:, :3, :3]
    if (not np.allclose(poses[:, 3, :], [0, 0, 0, 1], atol=1e-9, rtol=0)
            or not np.allclose(rotation.transpose(0, 2, 1) @ rotation, np.eye(3), atol=1e-6, rtol=0)
            or not np.allclose(np.linalg.det(rotation), 1, atol=1e-6, rtol=0)):
        raise ValueError(f"{where}: must contain rigid, unscaled ego-to-world transforms")
    last_time = (render["frames"] - 1) / render["fps"]
    if abs(times[0]) > 1e-9 or times[-1] < last_time - 1e-9:
        raise ValueError(f"{where}: must start at zero and cover every output frame")
    fps = float(document.get("fps", 0))
    if fps != EGO_INPUT_RATE_HZ or not np.allclose(np.diff(times), 1 / fps, atol=1e-8, rtol=0):
        raise ValueError(f"{where}: must be sampled at {EGO_INPUT_RATE_HZ} Hz")
    if document.get("frame_count") != len(times) or document.get("sample_count", len(times)) != len(times):
        raise ValueError(f"{where}: sample counts do not match the trajectory")


def check_public(workspace: Path) -> None:
    """Only the public workspace enters the container; no host path, budget or clock is stated anywhere."""
    workspace = Path(workspace)
    extra = {p.name for p in workspace.iterdir()} - WORKSPACE_ENTRIES
    if extra:
        raise ValueError(f"unexpected workspace entries: {sorted(extra)}")
    task = json.loads((workspace / "task.json").read_text(encoding="utf-8"))
    allowed = set(INPUT_FILES["v2c" if task.get("track") == "v2c" else "it2c"])
    inputs = {p.relative_to(workspace / "input").as_posix() for p in (workspace / "input").rglob("*")}
    if inputs != allowed:
        raise ValueError(f"input/ must hold exactly {sorted(allowed)}, found {sorted(inputs)}")
    if any((workspace / "output").iterdir()):
        raise ValueError("output/ must start empty")
    prompt = (workspace / "prompt.md").read_text(encoding="utf-8")
    if BUDGET_WORDS.search(prompt):
        raise ValueError("prompt.md states a budget, a deadline or the time left")
    if set(CLOCK_KEYS) & set(task):
        raise ValueError("task.json states a budget or clock")
    for name in ("prompt.md", "task.json"):
        text = (workspace / name).read_text(encoding="utf-8")
        if re.search(r"(?<![\w`])/(?:home|root|mnt|data|cpfs\w*|Users|tmp)/", text):
            raise ValueError(f"{name} names a host path")


def stage_workspace(
    data_root: Path,
    task: str,
    case_id: str,
    out: Path,
    *,
    mcp: bool = True,
    overwrite: bool = False,
) -> Path:
    """Create ``out`` = the workspace directory for one case and return it."""
    task = check_task(task)
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        if not overwrite:
            raise FileExistsError(f"{out} exists and is not empty (pass --overwrite to replace it)")
        shutil.rmtree(out)
    source = input_dir_for(data_root, task, case_id)
    missing = [name for name in INPUT_FILES[task] if not (source / name).is_file()]
    if missing:
        raise FileNotFoundError(f"{source} lacks {', '.join(missing)}; run drivemirror data prepare for {case_id}")
    calibration = json.loads((source / "camera_calibration.json").read_text(encoding="utf-8"))
    render = dict(RENDER)
    validate_calibration(calibration, render, f"{case_id}: camera_calibration.json")
    if task == "it2c":
        trajectory = json.loads((source / "ego_trajectory.json").read_text(encoding="utf-8"))
        validate_ego_trajectory(trajectory, case_id, calibration, render, f"{case_id}: ego_trajectory.json")
    case = prompt_case(task, calibration, render)
    (out / "input").mkdir(parents=True, exist_ok=True)
    (out / "output").mkdir(exist_ok=True)
    for name in INPUT_FILES[task]:
        shutil.copyfile(source / name, out / "input" / name)  # follows symlinks: the workspace holds real files
    write_text(out / "prompt.md", build_prompt(case, mcp=mcp))
    write_json(out / "task.json", task_json(task, case.fisheye, render))
    shutil.copyfile(CHECKER, out / "check_submission.py")
    check_public(out)
    return out
