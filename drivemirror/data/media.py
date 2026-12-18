"""ffmpeg recipes that produced the DriveMirror task videos and first frames.

Two encoders are used, exactly as in the benchmark build:

* :func:`trim_video` (PhysicalAI-AV): output-side seek on the decoded 30 fps MP4, ``fps=24`` nearest-frame
  resampling, proportional resize to 1280 px width (1280x720), H.264 CRF 20.
* :func:`hold_encode` (NAVSIM/nuPlan and nuScenes): an ``ffconcat`` list with exact microsecond display
  durations (zero-order hold of the native images on the 24 fps grid), proportional resize, 192 frames.

Bit-exact output depends on the ffmpeg/x264 build; :mod:`drivemirror.data.verify` therefore compares
decoded frames rather than file hashes.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Sequence

import numpy as np

from drivemirror.common.video import FPS, FRAMES, HEIGHT, WIDTH, ffmpeg_bin, probe

CLIP_SECONDS = 8


def _run(cmd: Sequence[str], timeout: int = 600) -> None:
    proc = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed ({proc.returncode}): {' '.join(map(str, cmd))}\n{proc.stderr[-2000:]}")


def ffmpeg_version() -> str:
    try:
        out = subprocess.run([ffmpeg_bin(), "-version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    first = out.splitlines()[0] if out else ""
    parts = first.split()
    return parts[2] if len(parts) > 2 and parts[0] == "ffmpeg" else first


def trim_video(source: Path, target: Path, start_seconds: float, duration: float = CLIP_SECONDS,
               fps: int = FPS, width: int = WIDTH) -> dict:
    """PhysicalAI-AV recipe: decode, seek on the output side, reset PTS, resample to ``fps`` and resize."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.stem + ".encoding.mp4")
    _run([
        ffmpeg_bin(), "-v", "error", "-y", "-i", str(source), "-ss", f"{start_seconds:.6f}", "-t", str(duration), "-an",
        "-vf", f"setpts=PTS-STARTPTS,fps={fps},scale={width}:-2", "-c:v", "libx264", "-threads", "2",
        "-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", str(tmp),
    ])
    os.replace(tmp, target)
    return probe(target)


def write_ffconcat(path: Path, files: Sequence[Path], durations: Sequence[float]) -> Path:
    """Write an ffconcat list. ``durations[i]`` is the display time of ``files[i]`` in seconds.

    ``option framerate 1000000`` keeps microsecond timing (the image demuxer default of 1/25 s would round
    every interval and drop frames). The last file is repeated without a duration, as in the benchmark build.
    """
    if len(files) != len(durations) or not files:
        raise ValueError("need one duration per image")
    lines = ["ffconcat version 1.0"]
    name = ""
    for file, duration in zip(files, durations):
        name = str(Path(file).resolve()).replace("'", "'\\''")
        lines.extend([f"file '{name}'", "option framerate 1000000", f"duration {duration:.8f}"])
    lines.extend([f"file '{name}'", "option framerate 1000000"])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def hold_encode(concat: Path, target: Path, *, input_threads_1: bool = False) -> dict:
    """NAVSIM / nuScenes recipe: zero-order hold of timestamped images onto exactly 192 frames at 24 fps."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.stem + ".encoding.mp4")
    # -xerror: an unreadable image otherwise ends the concat input early with exit code 0 (truncated clip)
    cmd = [ffmpeg_bin(), "-v", "error", "-xerror", "-nostdin", "-y"]
    if input_threads_1:
        cmd += ["-threads", "1"]
    cmd += [
        "-f", "concat", "-safe", "0", "-i", str(concat),
        "-vf", "scale=1280:-2,fps=24:start_time=0:round=up,tpad=stop_mode=clone:stop_duration=1",
        "-frames:v", str(FRAMES), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-threads", "2", "-movflags", "+faststart", str(tmp),
    ]
    _run(cmd)
    info = probe(tmp)
    if (info["width"], info["height"], info["frames"]) != (WIDTH, HEIGHT, FRAMES) or abs(info["fps"] - FPS) > 1e-6 \
            or abs(info["duration"] - CLIP_SECONDS) > 1e-4:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"hold encode produced {info}, expected {WIDTH}x{HEIGHT}, {FPS} fps, {FRAMES} frames, 8 s")
    os.replace(tmp, target)
    return info


def first_frame(video: Path, target: Path) -> Path:
    """Lossless RGB PNG of the first decoded frame (the IT2C ``first_frame.png``)."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _run([ffmpeg_bin(), "-v", "error", "-nostdin", "-y", "-i", str(video), "-map", "0:v:0", "-frames:v", "1",
          "-pix_fmt", "rgb24", "-flags", "+bitexact", "-fflags", "+bitexact", str(target)])
    return target


def decode_frames(video: Path, width: int = WIDTH, height: int = HEIGHT, max_frames: int | None = None) -> np.ndarray:
    """Decode a video to an ``(N, H, W, 3)`` uint8 RGB array."""
    cmd = [ffmpeg_bin(), "-v", "error", "-nostdin", "-i", str(video), "-map", "0:v:0"]
    if max_frames is not None:
        cmd += ["-frames:v", str(max_frames)]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    frame = width * height * 3
    count = len(proc.stdout) // frame
    return np.frombuffer(proc.stdout[: count * frame], dtype=np.uint8).reshape(count, height, width, 3)


def iter_frames(video: Path, width: int = WIDTH, height: int = HEIGHT):
    """Yield decoded RGB24 frames one at a time."""
    size = width * height * 3
    proc = subprocess.Popen([ffmpeg_bin(), "-v", "error", "-nostdin", "-i", str(video), "-map", "0:v:0",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    try:
        assert proc.stdout is not None
        while True:
            data = proc.stdout.read(size)
            if len(data) < size:
                break
            yield np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait()


def frame_pts(video: Path) -> list[float]:
    """Presentation timestamps (seconds) of every decoded frame."""
    from drivemirror.common.video import ffprobe_bin

    out = subprocess.run([ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, check=True).stdout
    return [float(x.strip().strip(",")) for x in out.splitlines() if x.strip()]
