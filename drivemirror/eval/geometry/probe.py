"""Blender and ffprobe helpers shared by the geometry and ego evaluations.

* ``blender_binary``: ``--blender`` > ``$BLENDER`` > ``blender`` on ``PATH``.
* ``run_blender``: run one probe script in background mode on a submitted ``scene.blend``
  (``--factory-startup``, ``-t`` threads, ``--python-exit-code 2``). The request JSON and every file
  it names live in a work directory, which is the probe's working directory, so requests only hold
  relative file names. The scene is opened read-only and never saved.
* ``video_timestamps``: presentation timestamps of a video (ffprobe ``best_effort_timestamp_time``,
  shifted to start at zero), exactly as used to place the reported checkpoints.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np

from drivemirror.common.io import read_json, write_json
from drivemirror.common.video import ffprobe_bin

# The reported evaluation ran every probe with 2 Blender threads (results do not depend on it).
DEFAULT_THREADS = 2
PACKAGE_DIR = Path(__file__).resolve().parents[1]
SCAN_PROBE = PACKAGE_DIR / "geometry" / "blender" / "scan_probe.py"
EGO_PROBE = PACKAGE_DIR / "ego" / "blender" / "ego_probe.py"


def blender_binary(explicit: str | os.PathLike | None = None) -> str:
    if explicit:
        return str(explicit)
    found = os.environ.get("BLENDER") or shutil.which("blender")
    if not found:
        raise SystemExit("error: Blender not found; pass --blender PATH or set $BLENDER")
    return found


def blender_threads(explicit: int | None = None) -> int:
    if explicit:
        return int(explicit)
    return int(os.environ.get("DRIVEMIRROR_BLENDER_THREADS", DEFAULT_THREADS))


def run_blender(
    scene: Path,
    script: Path,
    request: dict,
    workdir: Path,
    *,
    name: str,
    blender: str | None = None,
    threads: int | None = None,
    timeout: float = 3600.0,
) -> dict:
    """Run ``script`` on ``scene`` with ``request``; returns the probe's JSON output."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    request_name, output_name, log_name = f"{name}_request.json", f"{name}_probe.json", f"{name}_blender.log"
    write_json(workdir / request_name, request)
    (workdir / output_name).unlink(missing_ok=True)
    command = [
        blender_binary(blender),
        "--factory-startup",
        "-b",
        str(Path(scene).resolve()),
        "-t",
        str(blender_threads(threads)),
        "--python-exit-code",
        "2",
        "--python",
        str(script),
        "--",
        request_name,
        output_name,
    ]
    env = {**os.environ, "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS", "1")}
    with (workdir / log_name).open("w") as log:
        result = subprocess.run(
            command, cwd=workdir, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False, env=env
        )
    if result.returncode or not (workdir / output_name).is_file():
        raise RuntimeError(f"Blender probe {name} failed (exit {result.returncode}); see {log_name} in the {workdir.name}/ folder")
    return read_json(workdir / output_name)


def video_timestamps(path: str | os.PathLike) -> tuple[np.ndarray, dict]:
    """(PTS in seconds starting at 0, {width, height, frames, last_frame_seconds}) of the first video stream."""
    command = [
        ffprobe_bin(),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:frame=best_effort_timestamp_time",
        "-of",
        "json",
        str(path),
    ]
    info = json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)
    streams, entries = info.get("streams", []), info.get("frames", [])
    if not streams or len(entries) < 2 or any("best_effort_timestamp_time" not in e for e in entries):
        raise ValueError(f"{Path(path).name}: need at least two decoded frames with presentation timestamps")
    times = np.asarray([float(e["best_effort_timestamp_time"]) for e in entries], dtype=np.float64)
    times -= times[0]
    if not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
        raise ValueError(f"{Path(path).name}: presentation timestamps must increase")
    record = {
        "width": int(streams[0]["width"]),
        "height": int(streams[0]["height"]),
        "frames": len(times),
        "last_frame_seconds": float(times[-1]),
    }
    return times, record
