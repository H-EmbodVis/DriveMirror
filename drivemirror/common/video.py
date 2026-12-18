"""ffprobe / ffmpeg helpers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

WIDTH, HEIGHT, FPS, FRAMES = 1280, 720, 24, 192  # benchmark video contract (8 s)


def ffmpeg_bin() -> str:
    return os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"


def ffprobe_bin() -> str:
    return os.environ.get("FFPROBE") or shutil.which("ffprobe") or "ffprobe"


def probe(path: str | os.PathLike, count_frames: bool = True) -> dict:
    """Return width, height, fps, frames, pix_fmt, codec and duration of the first video stream."""
    cmd = [ffprobe_bin(), "-v", "error", "-select_streams", "v:0"]
    if count_frames:
        cmd.append("-count_frames")
    cmd += [
        "-show_entries",
        "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames,nb_read_frames,pix_fmt,codec_name:format=duration",
        "-of",
        "json",
        str(path),
    ]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    stream = (data.get("streams") or [{}])[0]
    rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1"
    fps = float(Fraction(rate)) if rate not in ("0/0", "") else 0.0
    frames = stream.get("nb_read_frames") or stream.get("nb_frames")
    return {
        "width": int(stream.get("width", 0)),
        "height": int(stream.get("height", 0)),
        "fps": fps,
        "frames": int(frames) if frames not in (None, "N/A") else None,
        "pix_fmt": stream.get("pix_fmt"),
        "codec": stream.get("codec_name"),
        "duration": float(data.get("format", {}).get("duration") or 0.0),
    }


def check_contract(path: str | os.PathLike) -> list[str]:
    """Return problems against the 1280x720 / 24 fps / 192-frame contract (empty list = OK)."""
    if not Path(path).is_file():
        return [f"missing video: {path}"]
    info = probe(path)
    problems = []
    if (info["width"], info["height"]) != (WIDTH, HEIGHT):
        problems.append(f"size {info['width']}x{info['height']} != {WIDTH}x{HEIGHT}")
    if abs(info["fps"] - FPS) > 1e-3:
        problems.append(f"fps {info['fps']:.3f} != {FPS}")
    if info["frames"] != FRAMES:
        problems.append(f"frames {info['frames']} != {FRAMES}")
    return problems
