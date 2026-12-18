"""``drivemirror data verify``: check prepared task inputs against the benchmark contract.

Per case: every input exists; videos are 1280x720, 24 fps, exactly 192 frames with PTS i/24; the calibration and
(IT2C) ego trajectory pass their schema checks and agree on the ego frame; the IT2C first frame equals frame 0 of the
recorded clip; the IT2C description equals the shipped text. With ``--compare OTHER`` the decoded frames and JSON
numbers are also compared with another DATA root (for example one prepared with a different ffmpeg build).
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from drivemirror.common.cases import Case
from drivemirror.common.io import read_json
from drivemirror.common.layout import data_case_dir
from drivemirror.common.video import FPS, FRAMES, check_contract

from .calibration import validate_calibration
from .ego import validate_trajectory
from .prepare import EVAL_FILES, INPUT_FILES, description_path


def _png(path: Path) -> np.ndarray:
    from PIL import Image

    with Image.open(path) as image:
        if image.mode != "RGB":
            raise ValueError(f"{path.name} mode {image.mode} != RGB")
        return np.asarray(image)


def check_video(path: Path) -> list[str]:
    from .media import frame_pts

    problems = check_contract(path)
    if problems:
        return [f"{path.name}: {p}" for p in problems]
    pts = frame_pts(path)
    expected = np.arange(FRAMES) / FPS
    if len(pts) != FRAMES or np.abs(np.asarray(pts) - expected).max() > 1e-6:
        problems.append(f"{path.name}: frame timestamps are not i/24 s")
    return problems


def verify_case(case: Case, case_dir: Path, check_videos: bool = True) -> list[str]:
    """Return the list of problems of one prepared case (empty = OK)."""
    from .media import decode_frames

    inp, ev = case_dir / "input", case_dir / "eval"
    missing = [f"input/{n}" for n in INPUT_FILES[case.task] if not (inp / n).is_file()]
    missing += [f"eval/{n}" for n in EVAL_FILES if not (ev / n).is_file()]
    if missing:
        return [f"missing {', '.join(missing)}"]
    problems: list[str] = []
    if check_videos:
        problems += check_video(ev / "reference.mp4")
        if case.task == "v2c":
            problems += check_video(inp / "reference.mp4")
    calibration = read_json(inp / "camera_calibration.json")
    problems += [f"calibration: {p}" for p in validate_calibration(calibration, case.task)]
    if read_json(ev / "camera_calibration.json") != calibration:
        problems.append("eval/camera_calibration.json differs from input/camera_calibration.json")
    if case.task == "it2c":
        image = _png(inp / "first_frame.png")
        if image.shape != (720, 1280, 3):
            problems.append(f"first_frame.png shape {image.shape} != (720, 1280, 3)")
        else:
            frame0 = decode_frames(ev / "reference.mp4", max_frames=1)
            if len(frame0) != 1 or not np.array_equal(frame0[0], image):
                diff = int(np.abs(frame0[0].astype(int) - image.astype(int)).max()) if len(frame0) else -1
                problems.append(f"first_frame.png differs from frame 0 of eval/reference.mp4 (max abs diff {diff})")
        shipped = description_path(case.case_id)
        if shipped.is_file() and (inp / "description.md").read_bytes() != shipped.read_bytes():
            problems.append("description.md differs from the shipped description")
        trajectory = read_json(inp / "ego_trajectory.json")
        problems += [f"ego_trajectory: {p}" for p in validate_trajectory(trajectory, calibration, case.case_id)]
    return problems


# ---------------------------------------------------------------------------------------------------------------
# Comparison with another DATA root


def _strip_version(document: dict) -> dict:
    return {k: v for k, v in document.items() if k != "version"}


def compare_videos(a: Path, b: Path) -> dict:
    """Stream-decode two videos and compare them frame by frame (RGB24)."""
    from .media import iter_frames

    from itertools import zip_longest

    counts = [0, 0]
    identical = 0
    max_diff, abs_sum, sq_sum, pixels = 0, 0.0, 0.0, 0
    for x, y in zip_longest(iter_frames(a), iter_frames(b)):
        counts[0] += x is not None
        counts[1] += y is not None
        if x is None or y is None:
            continue
        if x.shape != y.shape:
            return {"equal": False, "shape": [list(x.shape), list(y.shape)]}
        diff = np.abs(x.astype(np.int16) - y.astype(np.int16))
        frame_max = int(diff.max())
        identical += frame_max == 0
        max_diff = max(max_diff, frame_max)
        abs_sum += float(diff.sum())
        sq_sum += float(np.square(diff, dtype=np.float64).sum())
        pixels += diff.size
    mse = sq_sum / pixels if pixels else math.inf
    return {"equal": bool(mse == 0.0 and counts[0] == counts[1]), "max_abs_diff": max_diff,
            "mean_abs_diff": abs_sum / pixels if pixels else math.inf,
            "psnr_db": math.inf if mse == 0 else 10 * math.log10(255.0**2 / mse),
            "frames_identical": identical, "frames": counts}


def _max_numeric_diff(a, b) -> float:
    try:
        return float(np.max(np.abs(np.asarray(a, dtype=float) - np.asarray(b, dtype=float))))
    except (TypeError, ValueError):
        return math.inf


def compare_case(case: Case, case_dir: Path, other_dir: Path) -> dict:
    """Frame / JSON comparison of one case between two DATA roots."""
    result: dict = {"case_id": case.case_id, "task": case.task, "dataset": case.dataset}
    videos = [("eval/reference.mp4", case_dir / "eval/reference.mp4", other_dir / "eval/reference.mp4")]
    if case.task == "v2c":
        videos.append(("input/reference.mp4", case_dir / "input/reference.mp4", other_dir / "input/reference.mp4"))
    for name, a, b in videos:
        if a.is_file() and b.is_file():
            result[name] = compare_videos(a, b)
    a_cal, b_cal = case_dir / "input/camera_calibration.json", other_dir / "input/camera_calibration.json"
    if a_cal.is_file() and b_cal.is_file():
        x, y = (_strip_version(read_json(p)) for p in (a_cal, b_cal))
        result["camera_calibration"] = {"identical_except_version": x == y,
                                        "camera_to_ego_max_abs_diff": _max_numeric_diff(x.get("camera_to_ego"), y.get("camera_to_ego"))}
    if case.task == "it2c":
        a_png, b_png = case_dir / "input/first_frame.png", other_dir / "input/first_frame.png"
        if a_png.is_file() and b_png.is_file():
            x, y = _png(a_png).astype(int), _png(b_png).astype(int)
            result["first_frame"] = {"bytes_equal": a_png.read_bytes() == b_png.read_bytes(),
                                     "max_abs_diff": int(np.abs(x - y).max()) if x.shape == y.shape else None}
        a_desc, b_desc = case_dir / "input/description.md", other_dir / "input/description.md"
        if a_desc.is_file() and b_desc.is_file():
            result["description_bytes_equal"] = a_desc.read_bytes() == b_desc.read_bytes()
        a_ego, b_ego = case_dir / "input/ego_trajectory.json", other_dir / "input/ego_trajectory.json"
        if a_ego.is_file() and b_ego.is_file():
            x, y = (_strip_version(read_json(p)) for p in (a_ego, b_ego))
            meta_x = {k: v for k, v in x.items() if k != "ego_matrix_world"}
            meta_y = {k: v for k, v in y.items() if k != "ego_matrix_world"}
            result["ego_trajectory"] = {"identical_except_version": x == y, "metadata_equal": meta_x == meta_y,
                                        "ego_matrix_max_abs_diff": _max_numeric_diff(x.get("ego_matrix_world"), y.get("ego_matrix_world"))}
    return result


def verify_cases(cases: list[Case], data_root: Path, compare: Path | None = None, check_videos: bool = True,
                 log=lambda m: print(m, flush=True)) -> dict:
    report: dict = {"ok": [], "failed": {}, "missing": [], "comparisons": []}
    for case in cases:
        case_dir = data_case_dir(data_root, case.task, case.case_id)
        key = f"{case.task}/{case.case_id}"
        if not case_dir.is_dir():
            report["missing"].append(key)
            log(f"[missing] {key}")
            continue
        problems = verify_case(case, case_dir, check_videos)
        if problems:
            report["failed"][key] = problems
            log(f"[FAIL] {key}: " + "; ".join(problems))
        else:
            report["ok"].append(key)
            log(f"[ok]   {key}")
        if compare is not None:
            other = data_case_dir(compare, case.task, case.case_id)
            if other.is_dir():
                result = compare_case(case, case_dir, other)
                report["comparisons"].append(result)
                log("       compare: " + _summarize(result))
    return report


def _summarize(result: dict) -> str:
    parts = []
    for key in ("eval/reference.mp4", "input/reference.mp4"):
        if key in result:
            r = result[key]
            parts.append(f"{key} " + ("identical" if r.get("equal") else
                                      f"max|d|={r.get('max_abs_diff')} PSNR={r.get('psnr_db', 0):.2f} dB"))
    if "camera_calibration" in result:
        parts.append("calibration " + ("identical" if result["camera_calibration"]["identical_except_version"] else
                                       f"differs (camera_to_ego max|d|={result['camera_calibration']['camera_to_ego_max_abs_diff']:.3g})"))
    if "first_frame" in result:
        parts.append(f"first_frame max|d|={result['first_frame']['max_abs_diff']}")
    if "ego_trajectory" in result:
        e = result["ego_trajectory"]
        parts.append(f"ego max|d|={e['ego_matrix_max_abs_diff']:.3g}" + ("" if e["metadata_equal"] else " (metadata differs)"))
    if "description_bytes_equal" in result:
        parts.append("description " + ("identical" if result["description_bytes_equal"] else "DIFFERS"))
    return "; ".join(parts)
